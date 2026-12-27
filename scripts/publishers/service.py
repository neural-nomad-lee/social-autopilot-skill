from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlmodel import Session, select

from scripts.adapters import extract_xhs_topics, format_xhs_note_copy, format_xhs_title
from scripts.config import AccountProfile, Settings, load_account_profile
from scripts.publishers.base import BasePublisher, PublishResult
from scripts.publishers.xiaohongshu_pub import XiaohongshuPublisher
from scripts.publishers.zhihu_pub import ZhihuArticlePublisher
from scripts.state_store import PostBatch, PostSlot, PublishAudit, utc_now


def check_platform_daily_guard(
    session: Session,
    issue_date: str,
    platform: str,
    settings: Settings,
    profile: Optional[AccountProfile] = None,
    force: bool = False,
) -> tuple[bool, str, str]:
    """Enforce per-platform daily quota and minimum cooldown interval."""
    prof = profile or load_account_profile(settings)
    if platform == "zhihu_article":
        max_posts = settings.zhihu_article_max_per_day
        min_interval = 0
    elif platform == "xiaohongshu":
        max_posts = prof.xhs_daily_max_posts
        min_interval = prof.xhs_min_publish_interval_minutes
    else:
        max_posts = prof.daily_max_posts
        min_interval = prof.min_publish_interval_minutes

    todays_success = list(
        session.exec(
            select(PublishAudit)
            .where(PublishAudit.issue_date == issue_date)
            .where(PublishAudit.platform == platform)
            .where(PublishAudit.mode == "publish")
            .where(PublishAudit.status == "success")
            .order_by(PublishAudit.created_at.desc())
        ).all()
    )

    if len(todays_success) >= max_posts:
        return (
            False,
            "quota_exceeded",
            f"今日（{issue_date}）{platform} 已发布 {len(todays_success)} 条，达到每日上限 {max_posts} 条。",
        )

    if not force and min_interval > 0 and todays_success:
        latest = todays_success[0].created_at
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        elapsed = datetime.now(timezone.utc) - latest
        if elapsed < timedelta(minutes=min_interval):
            wait_mins = int((timedelta(minutes=min_interval) - elapsed).total_seconds() // 60) + 1
            return (
                False,
                "cooldown_blocked",
                f"{platform} 距离上一条发布不足 {min_interval} 分钟防风控冷却期，请约 {wait_mins} 分钟后再发。",
            )

    return True, "ok", "ok"


def _audit_from_result(
    result: PublishResult,
    issue_date: str,
    slot_id: Optional[int],
) -> PublishAudit:
    return PublishAudit(
        slot_id=slot_id,
        issue_date=issue_date,
        platform=result.platform,
        mode=result.mode,
        status=result.status,
        message=result.message,
        post_url=result.post_url,
        screenshot_path=result.screenshot_path,
        steps_log_json=json.dumps(result.steps_log, ensure_ascii=False),
    )


async def execute_slot_publish(
    session: Session,
    slot: PostSlot,
    publisher: BasePublisher,
    settings: Settings,
    profile: Optional[AccountProfile] = None,
    mode: str = "publish",
    force: bool = False,
) -> PublishAudit:
    """Publish or dry-run a PostSlot on Weibo, Zhihu Pins, or Xiaohongshu."""
    prof = profile or load_account_profile(settings)
    if mode == "publish":
        allowed, guard_status, guard_msg = check_platform_daily_guard(
            session, slot.issue_date, publisher.platform, settings=settings, profile=prof, force=force
        )
        if not allowed:
            audit = PublishAudit(
                slot_id=slot.id,
                issue_date=slot.issue_date,
                platform=publisher.platform,
                mode=mode,
                status=guard_status,
                message=guard_msg,
            )
            session.add(audit)
            session.commit()
            session.refresh(audit)
            return audit

    image_paths = json.loads(slot.card_paths_json or "[]")
    if publisher.platform == "xiaohongshu":
        xhs_paths = json.loads(slot.xhs_card_paths_json or "[]")
        target_images = xhs_paths or image_paths
        title = format_xhs_title(slot.xhs_title or slot.headline)
        body = slot.xhs_text or format_xhs_note_copy(slot.weibo_text)
        topics = extract_xhs_topics(slot.weibo_text, fallback_topics=prof.default_xhs_topics)
        if isinstance(publisher, XiaohongshuPublisher) or hasattr(publisher, "publish_note"):
            result = await publisher.publish_note(
                title=title,
                text=body,
                topics=topics,
                image_paths=target_images,
                mode=mode,
            )
        else:
            result = await publisher.publish(text=f"{title}\n{body}", image_paths=target_images, mode=mode)
    else:
        text = slot.zhihu_pin_text or slot.weibo_text if publisher.platform == "zhihu_pin" else slot.weibo_text
        result = await publisher.publish(text=text, image_paths=image_paths, mode=mode)

    audit = _audit_from_result(result, slot.issue_date, slot.id)
    session.add(audit)

    if publisher.platform == "xiaohongshu":
        if result.status == "success":
            slot.xhs_status = "published"
            slot.xhs_url = result.post_url
            slot.xhs_published_at = utc_now()
        elif result.status == "dry_run_ok":
            slot.xhs_status = "dry_run_ok"
        elif result.status in ("failed", "captcha_blocked"):
            slot.xhs_status = "failed"
    elif publisher.platform == "zhihu_pin":
        if result.status == "success":
            slot.zhihu_pin_status = "published"
            slot.zhihu_pin_url = result.post_url
            slot.zhihu_pin_published_at = utc_now()
        elif result.status == "dry_run_ok":
            slot.zhihu_pin_status = "dry_run_ok"
        elif result.status in ("failed", "captcha_blocked"):
            slot.zhihu_pin_status = "failed"
    else:
        if result.status == "success":
            slot.status = "published"
            slot.published_url = result.post_url
            slot.published_at = utc_now()
        elif result.status == "dry_run_ok":
            slot.status = "dry_run_ok"
        elif result.status in ("failed", "captcha_blocked"):
            slot.status = "failed"

    slot.updated_at = utc_now()
    session.add(slot)
    session.commit()
    session.refresh(audit)

    batch = session.get(PostBatch, slot.batch_id)
    if batch is not None:
        siblings = list(session.exec(select(PostSlot).where(PostSlot.batch_id == batch.id)).all())
        if siblings and all(s.status == "published" for s in siblings):
            batch.status = "completed"
        elif any(s.status == "published" for s in siblings):
            batch.status = "partial"
        batch.updated_at = utc_now()
        session.add(batch)
        session.commit()

    return audit


async def execute_zhihu_article_publish(
    session: Session,
    batch: PostBatch,
    publisher: ZhihuArticlePublisher,
    settings: Settings,
    profile: Optional[AccountProfile] = None,
    mode: str = "publish",
    force: bool = False,
) -> PublishAudit:
    """Publish or dry-run the Zhihu Zhuanlan Article belonging to a PostBatch."""
    prof = profile or load_account_profile(settings)
    if mode == "publish":
        allowed, guard_status, guard_msg = check_platform_daily_guard(
            session, batch.issue_date, "zhihu_article", settings=settings, profile=prof, force=force
        )
        if not allowed:
            audit = PublishAudit(
                slot_id=None,
                issue_date=batch.issue_date,
                platform="zhihu_article",
                mode=mode,
                status=guard_status,
                message=guard_msg,
            )
            session.add(audit)
            session.commit()
            session.refresh(audit)
            return audit

    slots = list(
        session.exec(
            select(PostSlot).where(PostSlot.batch_id == batch.id).order_by(PostSlot.slot_index)
        ).all()
    )
    cover_path: Optional[str] = None
    for slot in slots:
        paths = json.loads(slot.card_paths_json or "[]")
        if paths:
            cover_path = paths[0]
            break

    result = await publisher.publish_article(
        title=batch.zhihu_article_title or batch.title,
        markdown_body=batch.zhihu_article_markdown,
        cover_image_path=cover_path,
        mode=mode,
    )
    audit = _audit_from_result(result, batch.issue_date, None)
    session.add(audit)

    if result.status == "success":
        batch.zhihu_article_status = "published"
        batch.zhihu_article_url = result.post_url
        batch.zhihu_article_published_at = utc_now()
    elif result.status == "dry_run_ok":
        batch.zhihu_article_status = "dry_run_ok"
    elif result.status in ("failed", "captcha_blocked"):
        batch.zhihu_article_status = "failed"
    batch.updated_at = utc_now()
    session.add(batch)
    session.commit()
    session.refresh(audit)
    return audit
