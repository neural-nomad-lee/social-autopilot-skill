from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from scripts.card_renderer import build_sample_batch
from scripts.collectors import canonicalize_url, collect_from_sources
from scripts.config import AccountProfile, resolve_runtime_settings
from scripts.publishers.base import BasePublisher, PublishResult
from scripts.publishers.service import (
    check_platform_daily_guard,
    execute_slot_publish,
    execute_zhihu_article_publish,
)
from scripts.publishers.zhihu_pub import ZhihuArticlePublisher
from scripts.state_store import get_recent_history, init_db, save_post_batch, session_scope


class FakeSlotPublisher(BasePublisher):
    def __init__(self, platform: str, status: str = "success"):
        self.platform = platform
        self._status = status

    async def check_session(self):
        return {"platform": self.platform, "status": "valid", "logged_in": True, "detail": "ok"}

    async def open_login_window(self, timeout_seconds: int = 180):
        return {"ok": True}

    async def publish(self, text: str, image_paths: list[str], mode: str = "publish") -> PublishResult:
        return PublishResult(
            platform=self.platform,
            mode=mode,
            status="dry_run_ok" if mode == "dry_run" else self._status,
            message="ok",
            post_url="https://example.com/post" if self._status == "success" else None,
        )

    async def publish_note(
        self, title: str, text: str, topics: list[str], image_paths: list[str], mode: str = "dry_run"
    ) -> PublishResult:
        return await self.publish(f"{title}\n{text}", image_paths, mode=mode)


class FakeZhihuArticlePublisher(ZhihuArticlePublisher):
    async def publish_article(self, title: str, markdown_body: str, cover_image_path=None, mode: str = "publish"):
        return PublishResult(
            platform=self.platform,
            mode=mode,
            status="dry_run_ok" if mode == "dry_run" else "success",
            message="article ok",
            post_url="https://zhuanlan.zhihu.com/p/123" if mode == "publish" else None,
        )


@pytest.mark.asyncio
async def test_quota_cooldown_and_history_memory(tmp_path: Path):
    settings = resolve_runtime_settings(
        auth_dir=tmp_path / ".auth",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "outputs",
        profile_path=tmp_path / "profile.json",
    )
    init_db(settings.db_path)
    profile = AccountProfile(
        daily_max_posts=2,
        min_publish_interval_minutes=60,
        xhs_daily_max_posts=1,
        xhs_min_publish_interval_minutes=360,
    )

    payload = build_sample_batch("2026-12-27")
    slot2 = payload.posts[0].model_copy(update={"slot_index": 2, "headline": "第二条测试排期"})
    payload.posts.append(slot2)

    with session_scope(settings.db_path) as session:
        batch, slots = save_post_batch(session, payload, settings=settings, profile=profile)
        assert len(slots) == 2

        wb = FakeSlotPublisher("weibo")
        dry = await execute_slot_publish(session, slots[0], wb, settings=settings, profile=profile, mode="dry_run")
        assert dry.status == "dry_run_ok"

        a1 = await execute_slot_publish(session, slots[0], wb, settings=settings, profile=profile, mode="publish")
        assert a1.status == "success"

        # Immediate second publish hits cooldown
        cool = await execute_slot_publish(session, slots[1], wb, settings=settings, profile=profile, mode="publish")
        assert cool.status == "cooldown_blocked"

        # Force bypasses cooldown, then 3rd attempt hits daily max=2
        a2 = await execute_slot_publish(
            session, slots[1], wb, settings=settings, profile=profile, mode="publish", force=True
        )
        assert a2.status == "success"
        ok, status, _ = check_platform_daily_guard(session, "2026-12-27", "weibo", settings, profile, force=True)
        assert not ok and status == "quota_exceeded"

        # XHS max=1
        xhs = FakeSlotPublisher("xiaohongshu")
        x1 = await execute_slot_publish(session, slots[0], xhs, settings=settings, profile=profile, mode="publish")
        assert x1.status == "success"
        x2 = await execute_slot_publish(
            session, slots[1], xhs, settings=settings, profile=profile, mode="publish", force=True
        )
        assert x2.status == "quota_exceeded"

        # Zhihu article daily max=1
        zh_art = FakeZhihuArticlePublisher(settings=settings)
        art1 = await execute_zhihu_article_publish(
            session, batch, zh_art, settings=settings, profile=profile, mode="publish"
        )
        assert art1.status == "success"
        art2 = await execute_zhihu_article_publish(
            session, batch, zh_art, settings=settings, profile=profile, mode="publish", force=True
        )
        assert art2.status == "quota_exceeded"

        # Re-saving batch preserves already-published slot 1
        _, reloaded = save_post_batch(session, payload, settings=settings, profile=profile)
        assert any(s.slot_index == 1 and s.status == "published" for s in reloaded)

        hist = get_recent_history(session, days=7)
        assert len(hist["slots"]) >= 2
        assert len(hist["urls"]) >= 1

    # Verify audit records remain safely readable after session_scope exits
    assert dry.platform == "weibo" and dry.status == "dry_run_ok"
    assert a1.status == "success"
    assert art1.platform == "zhihu_article" and art1.status == "success"


@pytest.mark.asyncio
async def test_collector_deduplication_with_mock_transport(tmp_path: Path, monkeypatch):
    assert canonicalize_url("http://www.example.com/post/?utm_source=x&id=2") == "https://example.com/post?id=2"

    sources_file = tmp_path / "sources.json"
    sources_file.write_text(
        json.dumps(
            [
                {
                    "name": "Demo RSS",
                    "source_type": "rss",
                    "url_or_query": "https://example.com/feed.xml",
                    "category_hint": "workflow",
                    "weight": 1.2,
                }
            ]
        ),
        encoding="utf-8",
    )

    rss_xml = """<?xml version="1.0" encoding="UTF-8" ?>
    <rss version="2.0"><channel><title>Demo</title>
    <item><title>Local Automation Toolkit 1.0</title><link>https://example.com/a?utm_source=rss</link><description>Tooling guide</description></item>
    <item><title>Already Seen Item</title><link>https://example.com/seen</link><description>Old</description></item>
    </channel></rss>"""

    transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=rss_xml))
    orig_async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda *args, **kwargs: orig_async_client(transport=transport, follow_redirects=True),
    )

    settings = resolve_runtime_settings(
        auth_dir=tmp_path / ".auth",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "outputs",
    )
    report = await collect_from_sources(
        sources_path=sources_file,
        settings=settings,
        target_date="2026-12-27",
        seen_urls={"https://example.com/seen"},
        recent_titles=[],
    )
    assert report.sources_succeeded == 1
    assert report.saved_new == 1
    exported = json.loads(Path(report.candidate_file).read_text(encoding="utf-8"))
    assert exported["candidates"][0]["canonical_url"] == "https://example.com/a"
