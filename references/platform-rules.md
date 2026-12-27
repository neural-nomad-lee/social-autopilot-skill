# Platform Adaptation & Playwright Troubleshooting Guide

This reference documents platform-native formatting rules and the concrete DOM/editor quirks handled by `scripts/adapters.py` and `scripts/publishers/`.

---

## 1. Platform Formatting Matrix

| Dimension | Sina Weibo (`weibo`) | Zhihu Pin (`zhihu_pin`) | Zhihu Zhuanlan (`zhihu_article`) | Xiaohongshu (`xiaohongshu`) |
| :--- | :--- | :--- | :--- | :--- |
| **Title Limit** | None (headline rendered on Cover Card) | None | Up to 100 chars | **Hard cap <= 20 chars** (`format_xhs_title`) |
| **Body Length** | Recommended 240–500 chars (cap 1800) | Recommended 200–800 chars (cap 1000) | Long-form structured Markdown | Recommended 300–800 chars (cap 900) |
| **External URLs** | Allowed | Allowed | Allowed (rendered as `<a href>`) | **Sanitized out** (`GitHub 搜 owner/repo`, `arXiv:id`) to avoid off-site throttling |
| **Hashtag Syntax** | `#Topic#` | `#Topic` | Inline code tags or section metadata | Interactive `#topic` selection (1–5 tags) |
| **Images** | 1 Cover + N Content Cards (up to 9) | 1 Cover + N Content Cards (up to 9) | Optional cover image | **Strict `1080×1440` (`3:4`)** PNGs (up to 18; 1 item/card + bottom safe zone) |
| **Default Daily Cap** | 5/day (`min_interval = 180m`) | 5/day (`min_interval = 180m`) | 1/day | 2/day (`min_interval = 360m`) |

---

## 2. Browser Automation Quirks & Built-in Safeguards

### Weibo (`scripts/publishers/weibo_pub.py`)
- **Visitor redirect guard**: Waits past `visitor.weibo.com` redirects before inspecting login state.
- **Upload completion check**: Polls `[class*="picbed"] img` for `complete && naturalWidth > 0` and zero `.woo-spinner-main` spinners before allowing `dry_run` screenshot or clicking `发送`.
- **Anti-false-positive post check**: After clicking `发送`, verifies the main `textarea` no longer retains the draft text (>25 chars) before recording `success`.

### Zhihu Pins & Zhuanlan (`scripts/publishers/zhihu_pub.py`)
- **Pin image async verification**: Listens for `api.zhihu.com/images/` JSON responses (`status == "success"`), waits for `插入图片` button enablement, and scans the draft container for `加载失败` text before publishing.
- **Trailing hashtag popup protection**: Appends a trailing space after inserting text into DraftEditor so trailing `#tag` popups dismiss cleanly without losing editor focus.
- **Zhuanlan rich-text paste**: Converts structured Markdown into clean HTML via `markdown_to_zhihu_html()` and dispatches a `ClipboardEvent('paste')` with `DataTransfer` into Draft.js (`div.public-DraftEditor-content[role='textbox']`), preserving headings, blockquotes, lists, bold text, and links.

### Xiaohongshu (`scripts/publishers/xiaohongshu_pub.py`)
- **Headed stealth mode**: Defaults to `xhs_headless=False` with Chrome channel fallback and `STEALTH_INIT_SCRIPT` to minimize anti-bot friction.
- **Image upload state machine**: Waits for `.img-container .mask.hover-mask` count to match uploaded image count while `.mask.uploading` and `.spinner-red` drop to `0`.
- **ProseMirror caret & `#topic` warmup**:
  - Multi-byte trailing emojis in Tiptap/ProseMirror can misplace the caret on `Enter`. We explicitly collapse `Selection` to the end of the editor, press `Enter`, and insert a leading space before typing the first `#` so column-0 editor collisions never truncate the first topic tag.
  - Matches visible suggestion items in `[data-tippy-root]`, `.tippy-box`, `[class*='topic-list']`, or `.d-popover` before clicking; falls back cleanly with `Escape`/`Enter` if mismatched.
- **Closed Shadow DOM publish button**: Supports both standard `.publishBtn` selectors and coordinate-based clicking on `<xhs-publish-btn>` host bounding boxes when the inner button lives inside a closed shadow root.

---

## 3. Troubleshooting Checklist

1. **`needs_login` during scheduled run**: Cookies expired. Re-run `.venv/bin/python -m scripts.cli login <platform>` and scan QR code in the visible window.
2. **`captcha_blocked`**: Inspect the saved screenshot in `<output-dir>/screenshots/`. Complete verification manually in the `login` window or wait for cooldown before retrying.
3. **DOM selector breaks after platform UI update**: Run with `--no-headless` and `--mode dry_run`, inspect the captured screenshot and page DOM, and update the selector tuple at the top of the corresponding `*_pub.py` file.
