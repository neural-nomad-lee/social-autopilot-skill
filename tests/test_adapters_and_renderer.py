from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from scripts.adapters import (
    compile_zhihu_article,
    extract_xhs_topics,
    format_weibo_copy,
    format_xhs_note_copy,
    format_xhs_title,
    format_zhihu_pin_copy,
    markdown_to_zhihu_html,
    sanitize_external_urls,
)
from scripts.card_renderer import (
    _split_oversized_cards,
    build_sample_batch,
    render_card_html,
    render_cover_html,
    render_slot_cards,
    resolve_card_theme,
)
from scripts.config import AccountProfile, resolve_runtime_settings
from scripts.state_store import (
    CardItem,
    CardSpec,
    ContentPoint,
    init_db,
    save_post_batch,
    session_scope,
)


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    data = png_path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_cross_platform_adapters():
    title = format_xhs_title("早报头条：为什么跨平台运营更适合构建本地化工作流系统", max_chars=20)
    assert len(title) <= 20
    assert "早报头条" not in title

    raw = (
        "【效率专栏】推荐开源工具 https://github.com/example/workflow-kit "
        "以及论文 https://arxiv.org/abs/2501.00001 和外链 https://example.com/post 。\n"
        "详细「事实—影响—判断」拆解见配图👇\n"
        "#Efficiency# #CodingAgent# #AI#"
    )
    sanitized = sanitize_external_urls(raw)
    assert "https://" not in sanitized
    assert "GitHub 搜 example/workflow-kit" in sanitized
    assert "arXiv:2501.00001" in sanitized

    xhs_copy = format_xhs_note_copy(raw)
    assert "https://" not in xhs_copy
    assert "右滑看卡片图" in xhs_copy
    assert "#Efficiency#" not in xhs_copy

    topics = extract_xhs_topics(raw, max_topics=5)
    assert 1 <= len(topics) <= 5
    assert "编程Agent" in topics
    assert "人工智能" in topics

    zhihu_pin = format_zhihu_pin_copy("测试内容见配图👇\n#开源项目# #自动化#")
    assert "见下方卡片图👇" in zhihu_pin
    assert "#开源项目" in zhihu_pin and "#开源项目#" not in zhihu_pin

    long_wb = "测试内容" * 600
    assert len(format_weibo_copy(long_wb, max_chars=100)) <= 100


def test_zhihu_article_compilation_and_html():
    prof = AccountProfile(brand_name="Test Studio", brand_monogram="TS")
    payload = build_sample_batch("2026-12-27")
    from scripts.state_store import PostBatch, PostSlot

    batch = PostBatch(issue_date="2026-12-27", title=payload.title, tldr=payload.tldr)
    slot = PostSlot(
        batch_id=1,
        issue_date="2026-12-27",
        slot_index=1,
        headline=payload.posts[0].headline,
        weibo_text=payload.posts[0].weibo_text,
        cards_payload_json=json.dumps([c.model_dump() for c in payload.posts[0].cards], ensure_ascii=False),
    )
    art_title, md = compile_zhihu_article(batch, [slot], prof, payload=payload)
    assert "Test Studio" in md
    assert "背景" in md and "做法" in md and "建议" in md
    assert art_title

    html = markdown_to_zhihu_html(md)
    assert "<h2>" in html
    assert "<blockquote>" in html
    assert "<ul>" in html and "<li>" in html


def test_theme_alternation_and_html_templates():
    assert resolve_card_theme("daily_alternate", "2026-12-25") == "obsidian_glass"
    assert resolve_card_theme("daily_alternate", "2026-12-26") == "swiss_editorial"
    assert resolve_card_theme("daily_alternate", "2026-12-27") == "obsidian_glass"
    assert resolve_card_theme("swiss_editorial", "2026-12-25") == "swiss_editorial"

    prof = AccountProfile(brand_name="Custom Lab", brand_monogram="CL", brand_handle="@custom")
    card = CardSpec(
        card_type="digest",
        kicker="FLOW",
        heading="测试标题",
        items=[
            CardItem(
                title="兼容旧字段与通用字段",
                fact="这是一个可验证事实描述，用来确认兼容映射正常。",
                impact="这是对工作流的影响描述，验证渲染输出正常。",
                judgment="这是克制的实践建议，验证第三行正确显示。",
                tags=["Workflow"],
            )
        ],
    )
    for theme in ("obsidian_glass", "swiss_editorial"):
        cover = render_cover_html(
            post_headline="通用卡片测试封面",
            slot_type="morning_digest",
            issue_date="2026-12-27",
            slot_index=1,
            card_total=2,
            profile=prof,
            theme=theme,
        )
        assert "Custom Lab" in cover
        body = render_card_html(
            card=card,
            issue_date="2026-12-27",
            slot_index=1,
            card_index=2,
            card_total=2,
            profile=prof,
            theme=theme,
        )
        assert "事实" in body and "影响" in body and "判断" in body
        assert "@custom" in body

    multi = CardSpec(
        heading="Split Check",
        items=[
            CardItem(title="A", points=[ContentPoint(label="P", text="1")]),
            CardItem(title="B", points=[ContentPoint(label="P", text="2")]),
            CardItem(title="C", points=[ContentPoint(label="P", text="3")]),
        ],
        takeaway="End",
    )
    split = _split_oversized_cards([multi], max_items=1)
    assert len(split) == 3
    assert split[0].takeaway == ""
    assert split[-1].takeaway == "End"


@pytest.mark.asyncio
async def test_chromium_34_card_rendering(tmp_path: Path):
    settings = resolve_runtime_settings(
        auth_dir=tmp_path / ".auth",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "outputs",
        profile_path=tmp_path / "profile.json",
    )
    init_db(settings.db_path)
    payload = build_sample_batch("2026-12-27")
    with session_scope(settings.db_path) as session:
        _, slots = save_post_batch(session, payload, settings=settings)
        std_paths, xhs_paths = await render_slot_cards(
            session, slots[0], settings=settings, theme="obsidian_glass"
        )
        assert len(std_paths) >= 2
        assert len(xhs_paths) >= 2
        for xhs_img in xhs_paths:
            w, h = _read_png_dimensions(Path(xhs_img))
            assert (w, h) == (1080, 1440)
