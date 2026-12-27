# Account Content Maintenance & Scheduling Guide

This guide describes how to run `social-autopilot` as a sustainable, high-signal multi-platform account operator rather than a spam bot.

---

## 1. Account Persona & Content Strategy (`profile.json`)

Define your positioning once in `profile.json`:
- **Niche & Audience**: Specify who reads your account (e.g., indie hackers, product designers, backend engineers, creators) and what concrete value each post delivers.
- **Voice & Anti-Clickbait Rules**: Avoid empty hype words; favor verifiable facts, concrete workflows, firsthand takeaways, and specific questions that invite real comments.
- **Visual Theme Cadence**:
  - `daily_alternate` (recommended): Alternates cleanly between `obsidian_glass` (dark glassmorphic) and `swiss_editorial` (warm Swiss print) by calendar date so your feed looks curated without manual design work.
  - Fixed theme: Lock `obsidian_glass` or `swiss_editorial`.

---

## 2. Recommended Daily Cadence & Anti-Risk Limits

| Platform | Recommended Frequency | Default Hard Cap | Cooldown Guard |
| :--- | :--- | :--- | :--- |
| **Weibo** | 2–4 posts/day | 5/day | `180` minutes between posts |
| **Zhihu Pin** | 2–4 pins/day | 5/day | `180` minutes between pins |
| **Zhihu Zhuanlan** | 1 daily digest / deep note | 1/day | N/A |
| **Xiaohongshu** | 1–2 visual notes/day | 2/day | `360` minutes between notes |

> **Golden Rule**: Never bypass cooldowns with `--force` in automated cron jobs. If a morning run slips to noon, later slots naturally skip via `cooldown_blocked` and resume on the next window.

---

## 3. Anti-Repetition & Memory Loop

Before drafting new posts, run:
```bash
.venv/bin/python -m scripts.cli status --days 14
```
The SQLite store (`<data-dir>/autopilot.db`) records:
- Canonical URLs and headlines of already-published slots.
- Per-platform publication status (`pending`, `rendered`, `dry_run_ok`, `published`, `failed`) so re-running `save-batch` preserves already-published slots and never double-posts.
- Full audit trail (`PublishAudit`) with timestamps and verification screenshot paths.

---

## 4. Scheduled Automation Template

For Antigravity Scheduled Automation or system `cron` / `launchd` (example: 4 daily windows in `Asia/Shanghai`):

- **Cron expression**: `30 8,13,18,21 * * *` (`CRON_TZ=Asia/Shanghai`)
- **Agent instruction**:
  > Activate `SKILL.md` in `<path-to-social-autopilot-skill>`. Run `doctor` and `status --days 7`. If today has no queued posts yet, optionally run `collect` (if `sources.json` is configured), synthesize 2–5 high-signal posts tailored to `profile.json`, save via `save-batch`, and execute `publish --next --target all --mode publish`. Never bypass `needs_login` or `captcha_blocked`; report any blocked channel with its screenshot path.
