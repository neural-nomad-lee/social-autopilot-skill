from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table
from sqlmodel import select

from scripts.card_renderer import build_sample_batch, render_slot_cards
from scripts.collectors import collect_from_sources
from scripts.config import (
    SKILL_ROOT,
    AccountProfile,
    Settings,
    load_account_profile,
    resolve_runtime_settings,
    save_account_profile,
)
from scripts.publishers.service import (
    check_platform_daily_guard,
    execute_slot_publish,
    execute_zhihu_article_publish,
)
from scripts.publishers.weibo_pub import WeiboPublisher
from scripts.publishers.xiaohongshu_pub import XiaohongshuPublisher
from scripts.publishers.zhihu_pub import ZhihuArticlePublisher, ZhihuPinPublisher
from scripts.state_store import (
    PostBatch,
    PostBatchPayload,
    PostSlot,
    PublishedHistory,
    get_recent_history,
    init_db,
    save_post_batch,
    session_scope,
)

app = typer.Typer(
    help="Social Autopilot CLI — Xiaohongshu, Weibo, and Zhihu automated account publishing & maintenance"
)
console = Console()


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _setup_runtime(
    auth_dir: Optional[Path] = None,
    data_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    profile_path: Optional[Path] = None,
    include_auth: bool = True,
) -> tuple[Settings, AccountProfile]:
    settings = resolve_runtime_settings(
        auth_dir=auth_dir,
        data_dir=data_dir,
        output_dir=output_dir,
        profile_path=profile_path,
        include_auth=include_auth,
    )
    init_db(settings.db_path)
    profile = load_account_profile(settings)
    return settings, profile


@app.command("init-profile")
def init_profile(
    brand_name: str = typer.Option("Creator Studio", help="Display brand name for cards & articles"),
    brand_handle: str = typer.Option("", help="Optional social handle shown on cards"),
    niche: str = typer.Option("Technology, Creator Workflows & Open Source Tools", help="Account domain focus"),
    profile_path: Optional[Path] = typer.Option(None, help="Target profile.json path"),
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
) -> None:
    """Initialize runtime directories and write a starter profile.json."""
    settings, _ = _setup_runtime(auth_dir, data_dir, output_dir, profile_path, include_auth=False)
    prof = AccountProfile(brand_name=brand_name, brand_handle=brand_handle, niche=niche)
    written = save_account_profile(prof, settings.resolved_profile_path)
    console.print(f"[bold green]Initialized profile:[/bold green] {written}")


@app.command()
def doctor(
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
    profile_path: Optional[Path] = typer.Option(None, help="Override profile.json path"),
) -> None:
    """Verify runtime environment, profile, quotas, and Weibo/Zhihu/Xiaohongshu sessions."""
    settings, profile = _setup_runtime(auth_dir, data_dir, output_dir, profile_path)

    async def _check():
        wb = WeiboPublisher(settings=settings)
        zh = ZhihuPinPublisher(settings=settings)
        xhs = XiaohongshuPublisher(settings=settings)
        return await asyncio.gather(wb.check_session(), zh.check_session(), xhs.check_session())

    wb_status, zh_status, xhs_status = asyncio.run(_check())
    table = Table(title="Social Autopilot Diagnostics")
    table.add_column("Check", style="cyan")
    table.add_column("Status", style="green")
    table.add_row("Database", str(settings.db_path))
    table.add_row("Auth Dir", str(settings.resolved_auth_dir))
    table.add_row("Profile", f"{profile.brand_name} (theme={profile.card_theme})")
    table.add_row("Weibo Session", f"{wb_status['status']} — {wb_status['detail']}")
    table.add_row("Zhihu Session", f"{zh_status['status']} — {zh_status['detail']}")
    table.add_row("Xiaohongshu Session", f"{xhs_status['status']} — {xhs_status['detail']}")
    console.print(table)


@app.command()
def status(
    days: int = typer.Option(7, min=1, max=90, help="Lookback window for content memory"),
    date: Optional[str] = typer.Option(None, help="Quota inspection date (YYYY-MM-DD)"),
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
    profile_path: Optional[Path] = typer.Option(None, help="Override profile.json path"),
) -> None:
    """Inspect recent published history (anti-repetition) and today's per-platform guardrails."""
    settings, profile = _setup_runtime(auth_dir, data_dir, output_dir, profile_path, include_auth=False)
    target_date = date or _today_str()

    with session_scope(settings.db_path) as session:
        history = get_recent_history(session, days=days)
        quota_table = Table(title=f"Quota & Cooldown Status ({target_date})")
        quota_table.add_column("Platform", style="cyan")
        quota_table.add_column("Guard Status", style="green")
        for plat in ("weibo", "zhihu_pin", "zhihu_article", "xiaohongshu"):
            ok, st, msg = check_platform_daily_guard(session, target_date, plat, settings, profile)
            quota_table.add_row(plat, "READY" if ok else f"{st} — {msg}")
        console.print(quota_table)

        recent_slots = history["slots"]
        console.print(f"\nRecent queued/published slots (last {days} days): {len(recent_slots)}")
        for s in recent_slots[:15]:
            console.print(
                f"  [{s.issue_date} #{s.slot_index}] {s.headline} | wb={s.status} zh={s.zhihu_pin_status} xhs={s.xhs_status}"
            )


@app.command()
def login(
    platform: str = typer.Argument(..., help="weibo | zhihu | xiaohongshu"),
    timeout: int = typer.Option(180, help="Seconds to wait for QR scan login"),
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
) -> None:
    """Open a visible Chromium window to scan QR code and persist login state."""
    if platform not in ("weibo", "zhihu", "xiaohongshu"):
        console.print("[red]Platform must be 'weibo', 'zhihu', or 'xiaohongshu'.[/red]")
        raise typer.Exit(code=1)
    settings, _ = _setup_runtime(auth_dir, data_dir, output_dir)
    if platform == "weibo":
        pub = WeiboPublisher(settings=settings)
    elif platform == "zhihu":
        pub = ZhihuPinPublisher(settings=settings)
    else:
        pub = XiaohongshuPublisher(settings=settings)

    console.print(f"正在打开 {platform} 扫码登录窗口，请在浏览器中完成登录...")
    res = asyncio.run(pub.open_login_window(timeout_seconds=timeout))
    if res.get("ok"):
        console.print(f"[bold green]{res['detail']}[/bold green]")
    else:
        console.print(f"[red]{res['detail']}[/red]")
        raise typer.Exit(code=1)


@app.command()
def collect(
    sources: Path = typer.Option(SKILL_ROOT / "examples" / "sources.example.json", exists=True),
    date: Optional[str] = typer.Option(None, help="Collection date (YYYY-MM-DD)"),
    limit_sources: Optional[int] = typer.Option(None, help="Limit number of sources"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
) -> None:
    """Fetch external RSS/GitHub/HN/Reddit signals and deduplicate against history."""
    settings, _ = _setup_runtime(data_dir=data_dir, include_auth=False)
    target_date = date or _today_str()
    with session_scope(settings.db_path) as session:
        seen_urls = set(session.exec(select(PublishedHistory.canonical_url)).all())
        recent_titles = list(session.exec(select(PublishedHistory.title)).all())

    report = asyncio.run(
        collect_from_sources(
            sources_path=sources,
            settings=settings,
            target_date=target_date,
            seen_urls=seen_urls,
            recent_titles=recent_titles,
            limit_sources=limit_sources,
        )
    )
    console.print(
        f"[bold green]Collected[/bold green] {report.fetched_raw} items from "
        f"{report.sources_succeeded}/{report.sources_attempted} sources; saved {report.saved_new} new candidates."
    )
    console.print(f"Exported: [cyan]{report.candidate_file}[/cyan]")


@app.command("save-batch")
def save_batch(
    file: Path = typer.Option(..., exists=True, help="Path to PostBatchPayload JSON"),
    append: bool = typer.Option(False, help="Append new slots instead of replacing unpublished slots"),
    render_cards: bool = typer.Option(True, help="Render PNG cards immediately"),
    theme: Optional[str] = typer.Option(None, help="Card theme override"),
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
    profile_path: Optional[Path] = typer.Option(None, help="Override profile.json path"),
) -> None:
    """Validate and save a PostBatchPayload JSON to SQLite and render cards."""
    settings, profile = _setup_runtime(auth_dir, data_dir, output_dir, profile_path, include_auth=False)
    payload = PostBatchPayload.model_validate_json(file.read_text(encoding="utf-8"))

    with session_scope(settings.db_path) as session:
        batch, slots = save_post_batch(session, payload, settings=settings, profile=profile, append_mode=append)
        if render_cards:
            for slot in slots:
                if slot.status != "published":
                    asyncio.run(render_slot_cards(session, slot, settings=settings, profile=profile, theme=theme))
        saved_date = batch.issue_date
        saved_count = len(slots)

    console.print(f"[bold green]Saved batch[/bold green] {saved_date} with {saved_count} post slots.")


@app.command()
def render(
    date: Optional[str] = typer.Option(None, help="Batch date (YYYY-MM-DD)"),
    slot_id: Optional[int] = typer.Option(None, help="Specific PostSlot ID"),
    sample: bool = typer.Option(False, help="Render a sample batch for visual verification"),
    theme: Optional[str] = typer.Option(None, help="daily_alternate | obsidian_glass | swiss_editorial"),
    out_dir: Optional[Path] = typer.Option(None, help="Override card output directory"),
    force: bool = typer.Option(False, help="Re-render even if already published"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
    profile_path: Optional[Path] = typer.Option(None, help="Override profile.json path"),
) -> None:
    """Render standard and strict 3:4 (1080x1440) PNG cards via headless Chromium."""
    settings, profile = _setup_runtime(None, data_dir, output_dir, profile_path, include_auth=False)
    issue_date = date or _today_str()

    with session_scope(settings.db_path) as session:
        if sample:
            payload = build_sample_batch(issue_date)
            _, slots = save_post_batch(session, payload, settings=settings, profile=profile)
        elif slot_id is not None:
            slot = session.get(PostSlot, slot_id)
            if slot is None:
                console.print(f"[red]Slot {slot_id} not found.[/red]")
                raise typer.Exit(code=1)
            slots = [slot]
        else:
            slots = list(
                session.exec(
                    select(PostSlot)
                    .where(PostSlot.issue_date == issue_date)
                    .order_by(PostSlot.slot_index)
                ).all()
            )

        if not slots:
            console.print(f"[yellow]No slots found for {issue_date}.[/yellow]")
            raise typer.Exit(code=1)

        for slot in slots:
            if slot_id is None and not force and slot.status == "published":
                continue
            std_paths, xhs_paths = asyncio.run(
                render_slot_cards(
                    session, slot, settings=settings, profile=profile, theme=theme, out_dir=out_dir
                )
            )
            console.print(f"Slot #{slot.slot_index} ({slot.headline}) -> {len(std_paths)} std, {len(xhs_paths)} xhs 3:4")
            for p in std_paths + xhs_paths:
                console.print(f"  - {p}")


@app.command()
def publish(
    date: Optional[str] = typer.Option(None, help="Batch date (YYYY-MM-DD)"),
    slot_id: Optional[int] = typer.Option(None, help="Specific PostSlot ID"),
    target: str = typer.Option("all", help="all | weibo | zhihu_pin | zhihu_article | xiaohongshu"),
    next_pending: bool = typer.Option(True, "--next/--no-next", help="Select next pending slot for date"),
    mode: str = typer.Option("dry_run", help="dry_run or publish"),
    force: bool = typer.Option(False, help="Bypass publish cooldown check"),
    headless: Optional[bool] = typer.Option(None, "--headless/--no-headless"),
    auth_dir: Optional[Path] = typer.Option(None, help="Override auth directory"),
    data_dir: Optional[Path] = typer.Option(None, help="Override data directory"),
    output_dir: Optional[Path] = typer.Option(None, help="Override output directory"),
    profile_path: Optional[Path] = typer.Option(None, help="Override profile.json path"),
) -> None:
    """Dry-run or live publish queued posts across Weibo, Zhihu, and Xiaohongshu."""
    if target not in ("all", "weibo", "zhihu_pin", "zhihu_article", "xiaohongshu"):
        console.print("[red]Invalid target. Use: all | weibo | zhihu_pin | zhihu_article | xiaohongshu[/red]")
        raise typer.Exit(code=1)
    if mode not in ("dry_run", "publish"):
        console.print("[red]Invalid mode. Use: dry_run | publish[/red]")
        raise typer.Exit(code=1)

    settings, profile = _setup_runtime(auth_dir, data_dir, output_dir, profile_path)
    issue_date = date or _today_str()
    wb_zh_headless = True if headless is None else headless
    audits = []

    def _ensure_cards(session, slot: PostSlot) -> None:
        card_paths = json.loads(slot.card_paths_json or "[]")
        xhs_paths = json.loads(slot.xhs_card_paths_json or "[]")
        if (
            not card_paths
            or any(not Path(p).is_file() for p in card_paths)
            or not xhs_paths
            or any(not Path(p).is_file() for p in xhs_paths)
        ):
            asyncio.run(render_slot_cards(session, slot, settings=settings, profile=profile))

    def _pick_slot(session, status_col) -> Optional[PostSlot]:
        if slot_id is not None:
            return session.get(PostSlot, slot_id)
        if not next_pending:
            return None
        return session.exec(
            select(PostSlot)
            .where(PostSlot.issue_date == issue_date)
            .where(status_col.in_(["pending", "rendered", "dry_run_ok"]))
            .order_by(PostSlot.slot_index)
        ).first()

    with session_scope(settings.db_path) as session:
        if target == "weibo" or (target == "all" and profile.enable_weibo):
            wb_slot = _pick_slot(session, PostSlot.status)
            if wb_slot is not None:
                _ensure_cards(session, wb_slot)
                audits.append(
                    asyncio.run(
                        execute_slot_publish(
                            session=session,
                            slot=wb_slot,
                            publisher=WeiboPublisher(settings=settings, headless=wb_zh_headless),
                            settings=settings,
                            profile=profile,
                            mode=mode,
                            force=force,
                        )
                    )
                )

        if target == "zhihu_pin" or (target == "all" and profile.enable_zhihu_pin):
            zh_slot = _pick_slot(session, PostSlot.zhihu_pin_status)
            if zh_slot is not None:
                _ensure_cards(session, zh_slot)
                audits.append(
                    asyncio.run(
                        execute_slot_publish(
                            session=session,
                            slot=zh_slot,
                            publisher=ZhihuPinPublisher(settings=settings, headless=wb_zh_headless),
                            settings=settings,
                            profile=profile,
                            mode=mode,
                            force=force,
                        )
                    )
                )

        if target == "zhihu_article" or (target == "all" and profile.enable_zhihu_article):
            batch = session.exec(select(PostBatch).where(PostBatch.issue_date == issue_date)).first()
            if batch is not None and batch.zhihu_article_status in ("pending", "dry_run_ok"):
                audits.append(
                    asyncio.run(
                        execute_zhihu_article_publish(
                            session=session,
                            batch=batch,
                            publisher=ZhihuArticlePublisher(settings=settings, headless=wb_zh_headless),
                            settings=settings,
                            profile=profile,
                            mode=mode,
                            force=force,
                        )
                    )
                )

        xhs_pub = XiaohongshuPublisher(settings=settings, headless=headless)
        if target == "xiaohongshu" or (target == "all" and profile.enable_xiaohongshu and xhs_pub._has_profile_data()):
            xhs_slot = _pick_slot(session, PostSlot.xhs_status)
            if xhs_slot is not None:
                _ensure_cards(session, xhs_slot)
                audits.append(
                    asyncio.run(
                        execute_slot_publish(
                            session=session,
                            slot=xhs_slot,
                            publisher=xhs_pub,
                            settings=settings,
                            profile=profile,
                            mode=mode,
                            force=force,
                        )
                    )
                )
        audit_summaries = [
            (rec.platform, rec.status, rec.message, rec.screenshot_path)
            for rec in audits
        ]

    if not audit_summaries:
        console.print(f"[yellow]No pending posts/articles found for {issue_date} ({target}).[/yellow]")
        raise typer.Exit(code=0)

    has_fatal = False
    for plat, st, msg, shot in audit_summaries:
        console.print(f"[{plat}] status=[bold]{st}[/bold] — {msg}")
        if shot:
            console.print(f"  Screenshot: [cyan]{shot}[/cyan]")
        if st in ("failed", "needs_login", "captcha_blocked"):
            has_fatal = True
    if has_fatal:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
