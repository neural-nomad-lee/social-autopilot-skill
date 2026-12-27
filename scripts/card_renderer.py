from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright
from sqlmodel import Session

from scripts.config import TEMPLATES_DIR, AccountProfile, Settings, load_account_profile
from scripts.state_store import (
    CardItem,
    CardSpec,
    ContentPoint,
    PostBatchPayload,
    PostDraft,
    PostSlot,
    utc_now,
)

CARD_THEMES: dict[str, tuple[str, str]] = {
    "obsidian_glass": ("obsidian_cover.html", "obsidian_content.html"),
    "swiss_editorial": ("swiss_cover.html", "swiss_content.html"),
}
THEME_SEQUENCE: tuple[str, str] = ("obsidian_glass", "swiss_editorial")
ALTERNATE_THEME_MODE = "daily_alternate"
VALID_CARD_THEME_SETTINGS: tuple[str, ...] = (ALTERNATE_THEME_MODE, *THEME_SEQUENCE)
DEFAULT_CARD_THEME = ALTERNATE_THEME_MODE
ALTERNATE_ANCHOR_ORDINAL = date(2026, 12, 25).toordinal()

SLOT_LABELS: dict[str, tuple[str, str]] = {
    "morning_digest": ("MORNING BRIEF", "BRIEF"),
    "top_story": ("TOP STORY", "FOCUS"),
    "opensource_spot": ("OPEN SOURCE", "OPEN"),
    "paper_spot": ("RESEARCH SPOT", "NOTES"),
    "evening_radar": ("ACTION RADAR", "RADAR"),
    "custom_note": ("CREATOR NOTE", "NOTES"),
}


def resolve_card_theme(theme: Optional[str], issue_date: Optional[str] = None) -> str:
    """Resolve concrete card theme ('obsidian_glass' or 'swiss_editorial'), alternating by calendar day."""
    if theme and theme in CARD_THEMES:
        return theme
    target_day = date.today()
    if issue_date:
        try:
            target_day = date.fromisoformat(issue_date[:10])
        except ValueError:
            pass
    idx = (target_day.toordinal() - ALTERNATE_ANCHOR_ORDINAL) % len(THEME_SEQUENCE)
    return THEME_SEQUENCE[idx]


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def _domain_of(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    return (parsed.netloc or "").removeprefix("www.")


def _derive_cover_meta(headline: str, issue_date: str, cards: list[CardSpec]) -> tuple[str, list[str]]:
    """Extract clean lead subtitle and up to 4 unique tags for the Cover Card."""
    subtitle = ""
    tags: list[str] = []
    seen_tags: set[str] = set()

    for card in cards:
        if not subtitle:
            candidate_sub = (card.subtitle or "").strip()
            candidate_head = (card.heading or "").strip()
            if candidate_sub and issue_date not in candidate_sub:
                subtitle = candidate_sub
            elif candidate_head and candidate_head != headline.strip():
                subtitle = candidate_head
        for item in card.items:
            for raw_tag in item.tags:
                tag = raw_tag.strip().lstrip("#")
                if tag and tag not in seen_tags:
                    seen_tags.add(tag)
                    tags.append(tag)
                    if len(tags) >= 4:
                        break
            if len(tags) >= 4:
                break

    if not subtitle and cards and cards[0].items:
        titles = [item.title.strip() for item in cards[0].items[:2] if item.title.strip()]
        subtitle = " / ".join(titles)
    return subtitle[:78], tags[:4]


def _split_oversized_cards(cards: list[CardSpec], max_items: int = 2) -> list[CardSpec]:
    """Split cards with >max_items items so every Content Card preserves clean typography."""
    result: list[CardSpec] = []
    for card in cards:
        if not card.items:
            continue
        if len(card.items) <= max_items:
            result.append(card)
            continue
        total_chunks = (len(card.items) + max_items - 1) // max_items
        for chunk_idx in range(total_chunks):
            start = chunk_idx * max_items
            chunk_items = card.items[start : start + max_items]
            suffix = "" if chunk_idx == 0 else f" ({chunk_idx + 1}/{total_chunks})"
            result.append(
                CardSpec(
                    card_type=card.card_type,
                    kicker=card.kicker,
                    heading=f"{card.heading}{suffix}",
                    subtitle=card.subtitle if chunk_idx == 0 else "",
                    items=chunk_items,
                    takeaway=card.takeaway if chunk_idx == total_chunks - 1 else "",
                )
            )
    return result


def render_cover_html(
    post_headline: str,
    slot_type: str,
    issue_date: str,
    slot_index: int,
    card_total: int,
    cover_subtitle: str = "",
    cover_tags: Optional[list[str]] = None,
    profile: Optional[AccountProfile] = None,
    theme: Optional[str] = None,
) -> str:
    """Compile the Cover Card HTML in the selected design system."""
    prof = profile or AccountProfile()
    resolved_theme = resolve_card_theme(theme or prof.card_theme, issue_date=issue_date)
    cover_template_name, _ = CARD_THEMES[resolved_theme]
    template = _jinja_env().get_template(cover_template_name)

    slot_eyebrow, _ = SLOT_LABELS.get(slot_type, ("CREATOR BRIEF", "BRIEF"))
    brand_spaced = (prof.brand_name or "CREATOR STUDIO").strip().upper()
    cover_title = (post_headline or "精选内容卡片").strip()
    cover_title_compact = len(cover_title) > 26

    return template.render(
        brand_name=prof.brand_name,
        brand_handle=prof.brand_handle.strip(),
        brand_tagline=prof.brand_tagline,
        brand_spaced=brand_spaced,
        eyebrow_label=prof.eyebrow_label,
        cover_quote=prof.cover_quote,
        issue_date=issue_date,
        issue_date_compact=issue_date.replace("-", ""),
        slot_index=slot_index,
        slot_eyebrow=slot_eyebrow,
        cover_title=cover_title,
        cover_title_compact=cover_title_compact,
        cover_subtitle=cover_subtitle,
        cover_tags=cover_tags or [],
        card_total=max(1, card_total),
    )


def _short_item_kicker(tags: list[str], category: str) -> str:
    cat_fallback = {
        "opensource_and_tools": "OPEN",
        "design_and_frontend": "DESIGN",
        "industry_and_buzz": "TREND",
        "workflow": "FLOW",
    }.get(category, "NOTE")
    for raw in tags:
        clean = raw.strip().lstrip("#")
        weight = sum(2 if ord(ch) > 127 else 1 for ch in clean)
        if clean and weight <= 8:
            return clean
    return cat_fallback


def render_card_html(
    card: CardSpec,
    issue_date: str,
    slot_index: int,
    card_index: int,
    card_total: int,
    profile: Optional[AccountProfile] = None,
    theme: Optional[str] = None,
    slot_type: str = "morning_digest",
    xhs_mode: bool = False,
) -> str:
    """Compile a CardSpec Content Card into themed HTML matching the Cover Card."""
    prof = profile or AccountProfile()
    resolved_theme = resolve_card_theme(theme or prof.card_theme, issue_date=issue_date)
    _, content_template_name = CARD_THEMES[resolved_theme]
    template = _jinja_env().get_template(content_template_name)

    enriched_items = []
    for item in card.items:
        data = item.model_dump()
        data["source_domain"] = _domain_of(item.source_url)
        data["idx_kicker"] = _short_item_kicker(item.tags, item.category)
        data["resolved_points"] = [pt.model_dump() for pt in item.resolved_points()]
        enriched_items.append(data)

    card_dict = card.model_dump()
    card_dict["items"] = enriched_items
    _, watermark_word = SLOT_LABELS.get(slot_type, ("CREATOR BRIEF", "NOTES"))

    return template.render(
        card=card_dict,
        card_items=enriched_items,
        issue_date=issue_date,
        slot_index=slot_index,
        card_index=card_index,
        card_total=card_total,
        watermark_word=watermark_word,
        brand_name=prof.brand_name,
        brand_monogram=(prof.brand_monogram or prof.brand_name[:2] or "SA").upper()[:3],
        brand_handle=prof.brand_handle.strip(),
        brand_tagline=prof.brand_tagline,
        xhs_mode=xhs_mode,
    )


async def render_slot_cards(
    session: Session,
    slot: PostSlot,
    settings: Settings,
    profile: Optional[AccountProfile] = None,
    theme: Optional[str] = None,
    out_dir: Optional[Path] = None,
) -> tuple[list[str], list[str]]:
    """Render standard Weibo/Zhihu cards plus strict 3:4 (1080x1440) Xiaohongshu cards."""
    prof = profile or load_account_profile(settings)
    raw_cards = json.loads(slot.cards_payload_json or "[]")
    cards = [CardSpec.model_validate(item) for item in raw_cards]
    content_cards = _split_oversized_cards(cards, max_items=2)
    if not content_cards and not slot.headline:
        return [], []

    active_theme = resolve_card_theme(theme or prof.card_theme, issue_date=slot.issue_date)
    cover_subtitle, cover_tags = _derive_cover_meta(slot.headline, slot.issue_date, content_cards or cards)

    target_dir = out_dir or (settings.cards_dir / slot.issue_date / f"slot_{slot.slot_index}")
    target_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("card_*.png", "xhs_*.png"):
        for stale in target_dir.glob(pattern):
            stale.unlink(missing_ok=True)

    rendered_paths: list[str] = []
    xhs_paths: list[str] = []
    card_total = 1 + len(content_cards)
    xhs_content_cards = _split_oversized_cards(cards, max_items=1)
    xhs_card_total = 1 + len(xhs_content_cards)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 540, "height": 720},
            device_scale_factor=2,
        )
        page = await context.new_page()
        try:
            cover_html = render_cover_html(
                post_headline=slot.headline,
                slot_type=slot.slot_type,
                issue_date=slot.issue_date,
                slot_index=slot.slot_index,
                card_total=card_total,
                cover_subtitle=cover_subtitle,
                cover_tags=cover_tags,
                profile=prof,
                theme=active_theme,
            )
            await page.set_content(cover_html, wait_until="load")
            cover_file = target_dir / "card_01_cover.png"
            await page.screenshot(path=str(cover_file), full_page=False)
            rendered_paths.append(str(cover_file))

            for idx, card in enumerate(content_cards, start=2):
                html = render_card_html(
                    card=card,
                    issue_date=slot.issue_date,
                    slot_index=slot.slot_index,
                    card_index=idx,
                    card_total=card_total,
                    profile=prof,
                    theme=active_theme,
                    slot_type=slot.slot_type,
                )
                await page.set_content(html, wait_until="load")
                out_file = target_dir / f"card_{idx:02d}_content.png"
                await page.screenshot(path=str(out_file), full_page=True)
                rendered_paths.append(str(out_file))

            xhs_cover_html = render_cover_html(
                post_headline=slot.headline,
                slot_type=slot.slot_type,
                issue_date=slot.issue_date,
                slot_index=slot.slot_index,
                card_total=xhs_card_total,
                cover_subtitle=cover_subtitle,
                cover_tags=cover_tags,
                profile=prof,
                theme=active_theme,
            )
            await page.set_content(xhs_cover_html, wait_until="load")
            xhs_cover_file = target_dir / "xhs_01_cover.png"
            await page.screenshot(path=str(xhs_cover_file), full_page=False)
            xhs_paths.append(str(xhs_cover_file))

            for idx, card in enumerate(xhs_content_cards, start=2):
                html = render_card_html(
                    card=card,
                    issue_date=slot.issue_date,
                    slot_index=slot.slot_index,
                    card_index=idx,
                    card_total=xhs_card_total,
                    profile=prof,
                    theme=active_theme,
                    slot_type=slot.slot_type,
                    xhs_mode=True,
                )
                await page.set_content(html, wait_until="load")
                xhs_file = target_dir / f"xhs_{idx:02d}_content.png"
                await page.screenshot(path=str(xhs_file), full_page=False)
                xhs_paths.append(str(xhs_file))
        finally:
            await context.close()
            await browser.close()

    slot.card_paths_json = json.dumps(rendered_paths, ensure_ascii=False)
    slot.xhs_card_paths_json = json.dumps(xhs_paths, ensure_ascii=False)
    if slot.status == "pending":
        slot.status = "rendered"
    slot.updated_at = utc_now()
    session.add(slot)
    session.commit()
    session.refresh(slot)
    return rendered_paths, xhs_paths


def build_sample_batch(issue_date: str) -> PostBatchPayload:
    """Create a generic, domain-neutral sample payload for card rendering and preview."""
    return PostBatchPayload(
        issue_date=issue_date,
        title=f"效率工程手记 · {issue_date}：把重复创作流程固化为本地工作流",
        tldr="跨平台账号运营的核心瓶颈不在写作本身，而在于格式转换、防风控节奏与持续一致的视觉输出。",
        action_takeaway="先用结构化 JSON 管理内容源，再分别面向微博、知乎和小红书做原生渲染与干跑预演。",
        posts=[
            PostDraft(
                slot_index=1,
                slot_type="morning_digest",
                headline="为什么多平台运营更适合本地工作流",
                xhs_title="3平台运营告别手动搬运",
                weibo_text=(
                    f"【创作者工作流 {issue_date}】很多账号断更，不是没有内容灵感，而是每次发布都要重复改标题、裁图片、贴标签。\n\n"
                    "1）同一份结构化要点同时生成微博短评、知乎长文与小红书 3:4 卡片；\n"
                    "2）针对平台特性自动适配：小红书自动去外链并压缩 20 字短标题；\n"
                    "3）每次实发前保留 Dry-Run 预览图与冷却保护，账号更稳。\n\n"
                    "详细「背景—做法—建议」拆解见配图👇\n"
                    "你目前平时会同时维护几个内容平台？\n"
                    "#效率工具# #内容创作# #自动化#"
                ),
                cards=[
                    CardSpec(
                        card_type="digest",
                        kicker="WORKFLOW",
                        heading="一次整理，三端原生分发",
                        subtitle="结构化内容与视觉排版解耦",
                        items=[
                            CardItem(
                                title="单源多端适配降低 80% 机械操作",
                                source_name="Creator Playbook",
                                source_url="https://github.com/neural-nomad-lee/social-autopilot-skill",
                                category="workflow",
                                points=[
                                    ContentPoint(
                                        label="背景",
                                        text="微博、知乎与小红书对标题长度、外链策略与图片比例要求截然不同。",
                                    ),
                                    ContentPoint(
                                        label="做法",
                                        text="统一 JSON 描述内容结构，按平台规则自动生成正文与 1080×1440 卡片。",
                                    ),
                                    ContentPoint(
                                        label="建议",
                                        text="先配置好冷却间隔与每日上限，再通过 Dry-Run 预览核对样式。",
                                    ),
                                ],
                                tags=["效率工具", "工作流"],
                            ),
                        ],
                        takeaway="把重复排版交给脚本，把时间留给观点和实测。",
                    )
                ],
            )
        ],
    )
