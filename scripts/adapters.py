from __future__ import annotations

import html as html_lib
import json
import re
from typing import Iterable, Optional

from scripts.config import AccountProfile
from scripts.state_store import CardSpec, PostBatch, PostBatchPayload, PostSlot

_PREFIX_RE = re.compile(
    r"^(?:早报头条|开源掘金|前沿论文速评|论文速递|工程雷达|晚间雷达|重磅深挖|今日焦点|效率笔记)[：:]\s*"
)
_WEIBO_COLUMN_RE = re.compile(r"^【[^】]{1,28}】\s*")
_WEIBO_HASH_RE = re.compile(r"#([^#\n]{1,24})#")
_INLINE_TAG_RE = re.compile(r"(?:^|\s)#([^\s#]{1,20})")
_GITHUB_URL_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:\S*)?")
_ARXIV_URL_RE = re.compile(r"https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/([0-9]+\.[0-9]+)(?:\S*)?")
_GENERIC_URL_RE = re.compile(r"https?://\S+")


def format_weibo_copy(weibo_text: str, max_chars: int = 1800) -> str:
    """Normalize line spacing and enforce safe Weibo character limits."""
    lines = [line.rstrip() for line in weibo_text.strip().splitlines()]
    cleaned = "\n".join(lines).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def format_zhihu_pin_copy(weibo_text: str, max_chars: int = 1000) -> str:
    """Adapt Weibo copy cleanly for Zhihu Pins (single-# tags and inline image cue)."""
    text = weibo_text.strip()
    text = re.sub(r"#([^#\n]{1,24})#", r"#\1", text)
    text = text.replace("见配图👇", "见下方卡片图👇")
    lines = [line.rstrip() for line in text.splitlines()]
    cleaned = "\n".join(lines).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def format_xhs_title(headline: str, max_chars: int = 20) -> str:
    """Compress a post headline into a crisp Xiaohongshu title (hard limit <= 20 chars)."""
    text = (headline or "今日干货笔记").strip()
    if len(text) > max_chars:
        stripped = _PREFIX_RE.sub("", text).strip()
        if stripped:
            text = stripped
    if len(text) <= max_chars:
        return text

    for sep in ("：", ":", "，", "；", "｜", "|", "、"):
        head = text.split(sep)[0].strip()
        if 6 <= len(head) <= max_chars:
            return head

    return text[: max_chars - 1].rstrip("，、：: ") + "…"


def extract_xhs_topics(
    text: str,
    cards: Optional[Iterable[CardSpec]] = None,
    max_topics: int = 5,
    fallback_topics: Optional[list[str]] = None,
) -> list[str]:
    """Extract clean topic tags (without '#') suitable for XHS interactive #topic selection."""
    topics: list[str] = []
    seen: set[str] = set()

    topic_aliases = {
        "aiagent": "人工智能",
        "agent": "人工智能",
        "codingagent": "编程Agent",
        "llm": "大模型",
        "ai": "人工智能",
        "github": "开源项目",
        "automation": "自动化",
    }

    def _add(raw: str) -> None:
        clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "", raw.strip().lstrip("#"))
        if not clean or len(clean) > 14:
            return
        clean = topic_aliases.get(clean.lower(), clean)
        low = clean.lower()
        if low in seen:
            return
        seen.add(low)
        topics.append(clean)

    for match in _WEIBO_HASH_RE.findall(text or ""):
        _add(match)
    for match in _INLINE_TAG_RE.findall(text or ""):
        _add(match)
    if cards:
        for card in cards:
            for item in card.items:
                for tag in item.tags:
                    _add(tag)

    defaults = fallback_topics or ["效率工具", "干货分享", "内容创作", "自动化", "工作流"]
    for fallback in defaults:
        if len(topics) >= max_topics:
            break
        _add(fallback)
    return topics[:max_topics]


def sanitize_external_urls(text: str) -> str:
    """Replace full external URLs with XHS-safe searchable mentions to avoid off-site throttling."""
    text = _GITHUB_URL_RE.sub(r"（GitHub 搜 \1）", text)
    text = _ARXIV_URL_RE.sub(r"（arXiv:\1）", text)
    text = _GENERIC_URL_RE.sub("", text)
    return text


def format_xhs_note_copy(
    source_text: str,
    cards: Optional[Iterable[CardSpec]] = None,
    max_chars: int = 900,
) -> str:
    """Adapt copy cleanly for Xiaohongshu Notes (no external URLs, clean pacing, <=1000 chars)."""
    text = (source_text or "").strip()
    text = _WEIBO_COLUMN_RE.sub("", text)
    text = _WEIBO_HASH_RE.sub("", text)
    text = re.sub(r"(?:^|\s)#[^\s#]{1,24}", "", text)
    text = sanitize_external_urls(text)
    text = text.replace("详细「事实—影响—判断」拆解与源码线索见配图👇", "详细图文拆解请右滑看卡片图 👉")
    text = text.replace("详细「背景—做法—建议」拆解见配图👇", "详细图文拆解请右滑看卡片图 👉")
    text = text.replace("见下方卡片图👇", "请右滑看卡片图 👉")
    text = text.replace("见配图👇", "请右滑看卡片图 👉")

    lines = [re.sub(r"[ \t]{2,}", " ", line).strip() for line in text.splitlines()]
    cleaned_lines: list[str] = []
    for line in lines:
        if line or (cleaned_lines and cleaned_lines[-1]):
            cleaned_lines.append(line)
    body = "\n".join(cleaned_lines).strip()

    if len(body) > max_chars:
        body = body[: max_chars - 3].rstrip() + "..."
    return body


def compile_zhihu_article(
    batch: PostBatch,
    slots: Iterable[PostSlot],
    profile: Optional[AccountProfile] = None,
    payload: Optional[PostBatchPayload] = None,
) -> tuple[str, str]:
    """Compile the batch's structured posts into a cohesive Zhihu Zhuanlan Markdown article."""
    prof = profile or AccountProfile()
    ordered_slots = sorted(slots, key=lambda s: s.slot_index)
    article_title = (batch.title or f"{prof.brand_name} · {batch.issue_date}").strip()
    if len(article_title) > 95:
        article_title = article_title[:92].rstrip() + "..."

    sections: list[str] = []
    if batch.tldr:
        sections.append(f"> **核心导读**：{batch.tldr.strip()}")

    section_idx = 1
    for slot in ordered_slots:
        raw_cards = json.loads(slot.cards_payload_json or "[]")
        cards = [CardSpec.model_validate(c) for c in raw_cards]
        if not cards:
            continue

        sections.append(f"## 0{section_idx}. {slot.headline}")
        section_idx += 1

        for card in cards:
            if card.heading and card.heading != slot.headline:
                sections.append(f"### {card.heading}")
            for item in card.items:
                sections.append(f"#### {item.title}")
                for point in item.resolved_points():
                    sections.append(f"- **{point.label}**：{point.text}")
                tags_str = " ".join(f"`#{t}`" for t in item.tags[:4])
                if item.source_url and item.source_name:
                    sections.append(
                        f"- **参考来源**：[{item.source_name}]({item.source_url})"
                        + (f" ｜ {tags_str}" if tags_str else "")
                    )
                elif item.source_name or tags_str:
                    meta = " ｜ ".join(x for x in (item.source_name, tags_str) if x)
                    sections.append(f"- **延伸标注**：{meta}")
            if card.takeaway:
                sections.append(f"> **小结**：{card.takeaway}")

    action = payload.action_takeaway if payload and payload.action_takeaway else ""
    if action:
        sections.append("## 实践建议")
        sections.append(action.strip())

    sections.append("---")
    sections.append(f"*本文由 **{prof.brand_name}** 多平台内容工作流整理输出，欢迎在评论区交流实践反馈。*")
    return article_title, "\n\n".join(sections).strip()


def _inline_md_to_html(text: str) -> str:
    """Convert inline Markdown bold, code, italic, and links to clean HTML."""
    escaped = html_lib.escape(text)
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^)]+)\)",
        r'<a href="\2">\1</a>',
        escaped,
    )
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


def markdown_to_zhihu_html(markdown_text: str) -> str:
    """Convert structured Zhihu article Markdown into rich HTML suitable for Draft.js paste."""
    blocks: list[str] = []
    list_buffer: list[str] = []

    def _flush_list() -> None:
        if list_buffer:
            blocks.append("<ul>" + "".join(list_buffer) + "</ul>")
            list_buffer.clear()

    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            _flush_list()
            continue
        if line == "---":
            _flush_list()
            blocks.append("<hr />")
        elif line.startswith("#### "):
            _flush_list()
            blocks.append(f"<h3>{_inline_md_to_html(line[5:])}</h3>")
        elif line.startswith("### "):
            _flush_list()
            blocks.append(f"<h3>{_inline_md_to_html(line[4:])}</h3>")
        elif line.startswith("## "):
            _flush_list()
            blocks.append(f"<h2>{_inline_md_to_html(line[3:])}</h2>")
        elif line.startswith("# "):
            _flush_list()
            blocks.append(f"<h2>{_inline_md_to_html(line[2:])}</h2>")
        elif line.startswith("> "):
            _flush_list()
            blocks.append(f"<blockquote><p>{_inline_md_to_html(line[2:])}</p></blockquote>")
        elif line.startswith("- "):
            list_buffer.append(f"<li>{_inline_md_to_html(line[2:])}</li>")
        else:
            _flush_list()
            blocks.append(f"<p>{_inline_md_to_html(line)}</p>")

    _flush_list()
    return "".join(blocks)
