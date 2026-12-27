---
name: social-autopilot
description: >-
  Autonomous multi-platform social account maintenance, editorial card rendering,
  and browser-automated publishing across Xiaohongshu (小红书图文), Weibo (新浪微博),
  and Zhihu (知乎想法 & 专栏文章). Use when the user asks to maintain social media
  accounts, draft or adapt cross-platform posts, render 3:4 editorial cards,
  check login sessions/quotas, or schedule automated posting across these three
  Chinese platforms.
---

# Social Autopilot (小红书 · 微博 · 知乎 自动发文与账号维护)

An end-to-end Agent Skill for operating personal or brand accounts across **Xiaohongshu**, **Weibo**, and **Zhihu** using persisted Playwright browser sessions, platform-native copy adaptation, `1080×1440` (`3:4`) card rendering, and anti-risk quota/cooldown guards.

## Layout & Defaults

- **Runtime state & sessions**: Defaults to `~/.social-autopilot/` (override via `SOCIAL_AUTOPILOT_HOME` or `--data-dir` / `--auth-dir` / `--output-dir`). Never commit `.auth/` cookies or `.db` files to Git.
- **Account profile**: `profile.json` defines `brand_name`, `niche`, `tone_guidelines`, `card_theme`, and per-platform limits. Initialize with `init-profile` if missing.
- **Detailed guides**:
  - Platform formatting, DOM mechanics & troubleshooting: [references/platform-rules.md](./references/platform-rules.md)
  - Account cadence, anti-repetition & scheduled automation: [references/account-maintenance.md](./references/account-maintenance.md)
  - Config & payload schemas: [examples/profile.example.json](./examples/profile.example.json), [examples/post_payload.example.json](./examples/post_payload.example.json), [examples/sources.example.json](./examples/sources.example.json)

## Standard Execution Workflow

Run commands from the skill root directory using `.venv/bin/python -m scripts.cli` (or `social-autopilot` once installed).

1. **Preflight & Session Health (`doctor`)**
   ```bash
   .venv/bin/python -m scripts.cli doctor
   ```
   - Checks Playwright Chromium availability, `profile.json`, today's quota/cooldowns, and login validity for `weibo`, `zhihu`, and `xiaohongshu`.
   - If a platform reports `uninitialized` or `expired`, guide the user to run:
     ```bash
     .venv/bin/python -m scripts.cli login <weibo|zhihu|xiaohongshu>
     ```

2. **Check Content Memory & Quotas (`status`)**
   ```bash
   .venv/bin/python -m scripts.cli status --days 7
   ```
   - Reviews recently published headlines and URLs to avoid topic duplication within the configured dedup window.
   - Confirms remaining daily slots and cooldown timers before drafting.

3. **Optional Signal Collection (`collect`)**
   ```bash
   .venv/bin/python -m scripts.cli collect --sources examples/sources.example.json
   ```
   - Fetches configured RSS feeds, GitHub Trending/Search, Hacker News, or Reddit sources, deduplicates against recent history, and exports candidates to `<data-dir>/candidates/<YYYY-MM-DD>.json`.
   - Skip this step when the user provides custom notes, product updates, or topics directly.

4. **Draft & Render Cards (`save-batch` / `render`)**
   - Prepare a `PostBatchPayload` JSON matching [examples/post_payload.example.json](./examples/post_payload.example.json), aligned with `profile.json` tone guidelines and platform rules:
     - **Weibo**: Hook-first copy (`240–500` chars) + `#Topic#` tags + concrete comment prompt.
     - **Zhihu Pin**: `#Topic` tags + crisp summary + cards.
     - **Zhihu Zhuanlan Article**: Structured Markdown compiled into rich HTML (max `1` article/day).
     - **Xiaohongshu Note**: Title `<= 20` chars, external URLs stripped/converted to searchable mentions, `3:4` (`1080×1440`) cards (1 item per content card), interactive `#topic` binding.
   - Save and render cards into `outputs/cards/<YYYY-MM-DD>/slot_<N>/`:
     ```bash
     .venv/bin/python -m scripts.cli save-batch --file <payload.json>
     ```

5. **Dry-Run Verification or Live Publish (`publish`)**
   - Always preview with `--mode dry_run` first on new setups or important posts:
     ```bash
     .venv/bin/python -m scripts.cli publish --next --target all --mode dry_run
     ```
   - Inspect the generated screenshots under `<output-dir>/screenshots/` before running live publishing:
     ```bash
     .venv/bin/python -m scripts.cli publish --next --target all --mode publish
     ```

## Guardrails & Error Handling

- **`needs_login`**: Cookie expired or uninitialized. Stop that channel and prompt the user to scan QR code via `login <platform>`.
- **`captcha_blocked`**: Security slider/verification triggered. Never bypass or brute-force CAPTCHAs; stop immediately, preserve the screenshot path, and ask the user to resolve manually.
- **`quota_exceeded` / `cooldown_blocked`**: Anti-risk limit reached. Do not pass `--force` during unattended automation; skip cleanly so other eligible platforms can still proceed.
- **False-positive prevention**: Publishers wait for upload spinners to clear (`hover-mask` on XHS, `zhimg` attachment check on Zhihu, `.woo-spinner-main` & empty textarea check on Weibo) and fail loudly if submission is unconfirmed.
