<div align="center">

# Social Autopilot Skill

**One Agent Skill to maintain & auto-publish native posts across Xiaohongshu (小红书), Weibo (微博), and Zhihu (知乎)**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Playwright](https://img.shields.io/badge/Browser-Playwright-2EAD33.svg?logo=playwright&logoColor=white)](https://playwright.dev/)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-SKILL.md-111827.svg)](SKILL.md)
[![CI](https://github.com/neural-nomad-lee/social-autopilot-skill/actions/workflows/ci.yml/badge.svg)](https://github.com/neural-nomad-lee/social-autopilot-skill/actions/workflows/ci.yml)

English | [简体中文](README_CN.md)

</div>

---

## Why This Skill Exists

Most social-media automation scripts break on day one because they rely on fragile unofficial HTTP APIs or naive DOM clicks that silently publish broken posts (blank images, truncated hashtags, or unformatted markdown).

**`social-autopilot-skill`** packages a battle-tested **Playwright + Jinja2 + SQLite** publishing & account-maintenance engine into a portable [SKILL.md](SKILL.md) workflow that works with **Antigravity, Claude Code, Codex, Cursor**, or standalone CLI schedules:

- **No brittle API tokens required** — Persists your own browser sessions (`storage_state` + user profile) after a one-time QR login.
- **Platform-native adaptation from a single JSON** — One structured draft automatically outputs:
  - **Xiaohongshu (小红书图文)**: `<=20`-char compressed title, external URLs sanitized into searchable hints (`GitHub 搜 owner/repo`, `arXiv:...`), interactive `#topic` suggestion matching, and strict **`1080×1440` (`3:4`)** Retina PNG cards.
  - **Sina Weibo (新浪微博)**: Hook-first copy (`240–500` chars), `#Topic#` formatting, multi-card upload (`1–9` PNGs), and post-submit composer-cleared verification.
  - **Zhihu Pins & Zhuanlan (知乎想法 & 专栏长文)**: Async image-upload confirmation on Pins, plus Markdown-to-HTML `ClipboardEvent` rich-text pasting into Draft.js on Zhuanlan.
- **Built-in Account Maintenance & Anti-Risk Guards** — Content history memory (`7–14` day anti-repetition), per-platform daily quotas, cooldown intervals (`180m` Weibo/Zhihu, `360m` XHS), `dry_run` preview screenshots, and instant CAPTCHA circuit breaking.

---

## Visual Card Showcase (`1080×1440` · `3:4`)

Two customizable editorial themes (`obsidian_glass` and `swiss_editorial`) with automatic `daily_alternate` calendar rotation:

| Obsidian Glass (Cover) | Obsidian Glass (Content) | Swiss Editorial (Cover) | Swiss Editorial (Content) |
| :---: | :---: | :---: | :---: |
| ![Obsidian Cover](assets/demo_obsidian_cover.png) | ![Obsidian Content](assets/demo_obsidian_content.png) | ![Swiss Cover](assets/demo_swiss_cover.png) | ![Swiss Content](assets/demo_swiss_content.png) |

---

## Architecture

```mermaid
flowchart LR
    U["Scheduled Agent / User"] --> SK["SKILL.md Runbook"]
    SK --> CLI["scripts/cli.py"]
    P["profile.json (Persona & Limits)"] --> CLI
    CLI --> COL["collectors.py (Optional RSS/GitHub/HN/Reddit)"]
    CLI --> ADP["adapters.py (Weibo / Zhihu / XHS Formatting)"]
    ADP --> REN["card_renderer.py (1080x1440 3:4 PNGs)"]
    REN --> PUB["publishers/ (Weibo / Zhihu / Xiaohongshu)"]
    DB["state_store.py (SQLite History, Quotas & Cooldowns)"] <--> CLI
```

---

## Engineering Highlights (Real-World Edge Cases Solved)

| Platform | Real-World Failure Mode | How `social-autopilot-skill` Handles It |
| :--- | :--- | :--- |
| **Xiaohongshu** | Closed Shadow DOM `<xhs-publish-btn>` hides button from normal selectors | Probes standard buttons first, then targets the `<xhs-publish-btn>` host bounding box via mouse coordinates |
| **Xiaohongshu** | Typing `#topic` after trailing emojis corrupts the first tag at column 0 | Explicitly collapses ProseMirror `Selection` to end, inserts a leading space warmup, and matches dropdown suggestions |
| **Xiaohongshu** | Publishing while thumbnail spinner is still active drops images | Waits until `.img-container .mask.hover-mask` count equals uploaded count and `.spinner-red` drops to `0` |
| **Weibo** | Clicking Send before image upload finishes leaves text unsent (false positive) | Polls `[class*="picbed"] img` (`complete && naturalWidth > 0`) + zero `.woo-spinner-main`, and checks textarea clearance |
| **Zhihu Pin** | Async CDN processing fails silently (`加载失败`) | Listens to `api.zhihu.com/images/` responses, waits for `插入图片`, and aborts if `加载失败` appears |
| **Zhihu Zhuanlan** | Plain text paste strips headings, blockquotes, and links | Converts Markdown to clean HTML and dispatches `ClipboardEvent('paste')` directly into Draft.js |

---

## Quick Start (3 Minutes)

### 1. Install as an Agent Skill

Clone into your workspace `.agents/skills/` or global agent skills directory (e.g., `~/.gemini/config/skills/` or `~/.agents/skills/`):

```bash
git clone https://github.com/neural-nomad-lee/social-autopilot-skill.git ~/.agents/skills/social-autopilot-skill
cd ~/.agents/skills/social-autopilot-skill
```

### 2. Set Up Python Environment & Playwright

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
```

### 3. Initialize Your Account Profile & Log In

```bash
# Create ~/.social-autopilot/profile.json (customize brand_name, niche, tone, quotas)
python -m scripts.cli init-profile --brand-name "Your Studio" --brand-handle "@your_handle"

# One-time QR login per platform (persists cookies locally in ~/.social-autopilot/.auth)
python -m scripts.cli login weibo
python -m scripts.cli login zhihu
python -m scripts.cli login xiaohongshu

# Verify environment and session health
python -m scripts.cli doctor
```

### 4. Render, Dry-Run, and Publish

```bash
# Render sample cards to preview both themes
python -m scripts.cli render --sample

# Or save your own structured batch JSON and render cards
python -m scripts.cli save-batch --file examples/post_payload.example.json

# Preview across all platforms without clicking final Publish (saves screenshots!)
python -m scripts.cli publish --next --target all --mode dry_run

# Publish live when ready (protected by daily quotas & cooldown intervals)
python -m scripts.cli publish --next --target all --mode publish
```

---

## Project Layout

```text
social-autopilot-skill/
├── SKILL.md                    # Agent instructions (progressive disclosure)
├── references/
│   ├── platform-rules.md       # Platform limits, DOM quirks & troubleshooting
│   └── account-maintenance.md  # Niche persona, cadence & cron automation SOP
├── examples/
│   ├── profile.example.json    # Account persona & quota template
│   ├── post_payload.example.json
│   └── sources.example.json    # Optional RSS/GitHub/HN/Reddit sources
├── templates/                  # Obsidian Glass & Swiss Editorial HTML templates
├── scripts/
│   ├── cli.py                  # Unified CLI (init-profile, doctor, status, login, collect, save-batch, render, publish)
│   ├── config.py               # Portable settings & AccountProfile loader
│   ├── state_store.py          # SQLite batch, slot, audit & anti-repetition history
│   ├── adapters.py             # Weibo / Zhihu / XHS text & Markdown->HTML adapters
│   ├── card_renderer.py        # 1080x1440 Retina Playwright PNG renderer
│   ├── collectors.py           # Optional signal aggregator
│   ├── browser_manager.py      # Persistent Chromium & stealth helpers
│   └── publishers/             # Weibo, Zhihu Pin/Article, Xiaohongshu & quota service
└── tests/                      # Unit, Chromium rendering, mock Playwright & hygiene tests
```

---

## Safety, Anti-Risk & Compliance

- **Your own accounts only**: This tool automates your own logged-in creator sessions. Never use it for spam, scraping private data, or operating unauthorized/fake accounts.
- **No CAPTCHA bypassing**: Whenever a platform triggers a slider or security check, execution halts immediately with `captcha_blocked` and saves a screenshot for manual review.
- **Conservative defaults**: Built-in daily caps (`5/day` Weibo & Zhihu Pins, `1/day` Zhuanlan, `2/day` Xiaohongshu) and cooldown intervals (`180m` / `360m`).
- **Privacy first**: `.gitignore` blocks `.auth/`, `*.db`, `*_state.json`, and `screenshots/` from ever entering version control.

---

## License

[MIT](LICENSE)
