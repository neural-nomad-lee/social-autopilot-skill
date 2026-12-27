from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from playwright.async_api import BrowserContext, Page, Playwright

DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

STEALTH_INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
if (!window.chrome) { window.chrome = { runtime: {} }; }
"""


def has_profile_data(state_file: Path, profile_dir: Path) -> bool:
    """Return True if either a storage_state JSON or persistent profile directory is populated."""
    if state_file.is_file():
        return True
    return profile_dir.exists() and any(profile_dir.iterdir())


async def has_text_marker(page: Page, markers: tuple[str, ...]) -> bool:
    """Check whether visible page text contains any risk/captcha marker."""
    try:
        body_text = await page.locator("body").inner_text(timeout=1500)
        return any(marker in body_text for marker in markers)
    except Exception:
        return False


async def launch_persistent_context(
    playwright: Playwright,
    profile_dir: Path,
    headless: bool = True,
    slow_mo: int = 60,
    stealth: bool = False,
    channel: Optional[str] = None,
) -> BrowserContext:
    """Launch Chromium with persistent cookies/storage and consistent desktop fingerprints."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, object] = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "slow_mo": slow_mo,
        "viewport": {"width": 1280, "height": 860},
        "locale": "zh-CN",
        "timezone_id": "Asia/Shanghai",
        "user_agent": DESKTOP_USER_AGENT,
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-infobars",
            "--use-mock-keychain",
        ],
    }
    if channel:
        kwargs["channel"] = channel
    try:
        context = await playwright.chromium.launch_persistent_context(**kwargs)
    except Exception:
        if channel:
            kwargs.pop("channel", None)
            context = await playwright.chromium.launch_persistent_context(**kwargs)
        else:
            raise
    if stealth:
        await context.add_init_script(STEALTH_INIT_SCRIPT)
    return context


async def restore_storage_state(context: BrowserContext, state_file: Path) -> bool:
    """Restore persisted cookies into a browser context before navigating."""
    if not state_file.is_file():
        return False
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        cookies = data.get("cookies") or []
        if cookies:
            await context.add_cookies(cookies)
            return True
    except Exception:
        return False
    return False


async def persist_storage_state(context: BrowserContext, state_file: Path) -> None:
    """Persist cookies and localStorage as portable JSON independent of OS keychain."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    await context.storage_state(path=str(state_file))


async def dismiss_common_modals(page: Page) -> None:
    """Best-effort dismissal of promotional popups or tooltips."""
    try:
        await page.keyboard.press("Escape")
    except Exception:
        pass
    for selector in (
        "button[aria-label='Close']",
        "button[aria-label='关闭']",
        ".woo-modal-close",
        ".woo-dialog-close",
    ):
        try:
            loc = page.locator(selector).first
            if await loc.is_visible(timeout=400):
                await loc.click()
        except Exception:
            continue


async def save_step_screenshot(page: Page, screenshots_dir: Path, prefix: str) -> str:
    """Save a diagnostic or verification PNG screenshot and return its path."""
    screenshots_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_path = screenshots_dir / f"{prefix}_{ts}.png"
    await page.screenshot(path=str(out_path), full_page=False)
    return str(out_path)
