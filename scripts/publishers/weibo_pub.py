from __future__ import annotations

import asyncio
from typing import Any, Optional

from playwright.async_api import Page, async_playwright

from scripts.browser_manager import (
    dismiss_common_modals,
    has_profile_data,
    has_text_marker,
    launch_persistent_context,
    persist_storage_state,
    restore_storage_state,
    save_step_screenshot,
)
from scripts.config import Settings, resolve_runtime_settings
from scripts.publishers.base import BasePublisher, PublishResult, validate_publish_inputs

COMPOSER_SELECTORS = [
    "textarea[placeholder*='有什么新鲜事']",
    "textarea[placeholder*='分享']",
    "div[class*='Form_input'] textarea",
    "div[contenteditable='true'][role='textbox']",
    "textarea",
]

PUBLISH_BTN_SELECTORS = [
    "button:has-text('发送')",
    "button:has-text('发布')",
    "a[title='发布']",
    "div[class*='Tool_btn'] button",
]

CAPTCHA_MARKERS = ("安全验证", "请完成安全验证", "拖动滑块", "滑动验证", "异常访问")
LOGIN_MARKERS = ("passport.weibo.com", "login.php", "weibo.com/newlogin")


async def _wait_for_weibo_ready(page: Page) -> None:
    """Wait past Sina Visitor redirects and SPA hydration."""
    try:
        await page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    for _ in range(10):
        if "visitor" not in page.url.lower():
            break
        await asyncio.sleep(0.8)
    await asyncio.sleep(1.5)


async def _wait_for_images_uploaded(
    page: Page, expected_count: int, timeout_seconds: float = 45.0
) -> bool:
    """Wait until all uploaded thumbnails render and upload spinners disappear."""
    if not hasattr(page, "evaluate"):
        await asyncio.sleep(0.5)
        return True
    deadline = asyncio.get_event_loop().time() + timeout_seconds
    while asyncio.get_event_loop().time() < deadline:
        try:
            state = await page.evaluate(
                """() => {
                    const imgs = Array.from(document.querySelectorAll('[class*="_picbed_"] img, [class*="picbed"] img'));
                    const loaded = imgs.filter((el) => el.complete && el.naturalWidth > 0).length;
                    const spinners = document.querySelectorAll('[class*="_picbed_"] .woo-spinner-main, [class*="picbed"] .woo-spinner-main').length;
                    return { loaded, spinners };
                }"""
            )
            if state["loaded"] >= expected_count and state["spinners"] == 0:
                await asyncio.sleep(0.8)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.6)
    return False


async def _find_first_visible(page: Page, selectors: list[str], timeout_ms: int = 2500):
    for selector in selectors:
        try:
            locator = page.locator(selector).first
            if await locator.is_visible(timeout=timeout_ms):
                return locator, selector
        except Exception:
            continue
    return None, None


async def _is_logged_in(page: Page) -> bool:
    current_url = page.url.lower()
    if any(marker in current_url for marker in LOGIN_MARKERS):
        return False
    composer, _ = await _find_first_visible(page, COMPOSER_SELECTORS, timeout_ms=2000)
    if composer is not None:
        return True
    try:
        login_btn = page.locator("a:has-text('登录/注册'), button:has-text('立即登录')").first
        if await login_btn.is_visible(timeout=800):
            return False
    except Exception:
        pass
    return False


class WeiboPublisher(BasePublisher):
    """Playwright publisher operating on persisted weibo.com sessions."""

    platform = "weibo"

    def __init__(self, settings: Optional[Settings] = None, headless: bool = True) -> None:
        self.settings = settings or resolve_runtime_settings()
        self.headless = headless

    def _has_profile_data(self) -> bool:
        return has_profile_data(self.settings.weibo_state_file, self.settings.weibo_profile_dir)

    async def check_session(self) -> dict[str, Any]:
        if not self._has_profile_data():
            return {
                "platform": self.platform,
                "status": "uninitialized",
                "logged_in": False,
                "detail": "尚未进行过微博扫码登录，请运行 `login weibo`。",
            }
        try:
            async with async_playwright() as p:
                context = await launch_persistent_context(
                    p, self.settings.weibo_profile_dir, headless=True, slow_mo=0
                )
                await restore_storage_state(context, self.settings.weibo_state_file)
                page = context.pages[0] if context.pages else await context.new_page()
                try:
                    await page.goto("https://weibo.com/", wait_until="domcontentloaded", timeout=30000)
                    await _wait_for_weibo_ready(page)
                    logged_in = await _is_logged_in(page)
                    if logged_in:
                        await persist_storage_state(context, self.settings.weibo_state_file)
                    return {
                        "platform": self.platform,
                        "status": "valid" if logged_in else "expired",
                        "logged_in": logged_in,
                        "detail": "微博登录态有效" if logged_in else "微博登录态已过期，请重新扫码登录。",
                    }
                finally:
                    await context.close()
        except Exception as exc:
            return {
                "platform": self.platform,
                "status": "error",
                "logged_in": False,
                "detail": f"检测微博登录态出错：{exc}",
            }

    async def open_login_window(self, timeout_seconds: int = 180) -> dict[str, Any]:
        async with async_playwright() as p:
            context = await launch_persistent_context(
                p, self.settings.weibo_profile_dir, headless=False, slow_mo=40
            )
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto(
                    "https://weibo.com/newlogin?tabtype=weibo&gid=102803&openLoginLayer=1&url=https%3A%2F%2Fweibo.com%2F",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                await _wait_for_weibo_ready(page)
                try:
                    login_trigger = page.locator("a:has-text('登录/注册'), button:has-text('登录/注册')").first
                    if await login_trigger.is_visible(timeout=2000):
                        await login_trigger.click()
                except Exception:
                    pass
                deadline = asyncio.get_event_loop().time() + timeout_seconds
                while asyncio.get_event_loop().time() < deadline:
                    if await _is_logged_in(page):
                        cookies = await context.cookies("https://weibo.com")
                        has_real_sub = any(
                            c.get("name") == "SUB" and not str(c.get("value", "")).startswith("_2Ak")
                            for c in cookies
                        )
                        if has_real_sub:
                            await asyncio.sleep(3.0)
                            await persist_storage_state(context, self.settings.weibo_state_file)
                            return {
                                "ok": True,
                                "platform": self.platform,
                                "status": "valid",
                                "detail": "微博登录成功并已持久化浏览器状态。",
                            }
                    await asyncio.sleep(1.5)
                return {
                    "ok": False,
                    "platform": self.platform,
                    "status": "timeout",
                    "detail": f"等待微博扫码登录超时（{timeout_seconds}秒）。",
                }
            finally:
                await context.close()

    async def publish(
        self,
        text: str,
        image_paths: list[str],
        mode: str = "publish",
    ) -> PublishResult:
        valid_images, err_res = validate_publish_inputs(self.platform, mode, image_paths)
        if err_res is not None:
            return err_res

        steps: list[str] = []
        async with async_playwright() as p:
            context = await launch_persistent_context(
                p, self.settings.weibo_profile_dir, headless=self.headless, slow_mo=70
            )
            await restore_storage_state(context, self.settings.weibo_state_file)
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto("https://weibo.com/", wait_until="domcontentloaded", timeout=30000)
                await _wait_for_weibo_ready(page)
                await dismiss_common_modals(page)
                steps.append("打开微博首页并清理弹窗")

                if await has_text_marker(page, CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="检测到微博安全验证/滑块拦截，已安全中止并保留截图。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                if not await _is_logged_in(page):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_needs_login")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="needs_login",
                        message="微博会话未登录或已过期，请先完成扫码登录。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                composer, used_selector = await _find_first_visible(page, COMPOSER_SELECTORS, timeout_ms=4000)
                if composer is None:
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_no_composer")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未能定位微博发布输入框。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )
                steps.append(f"定位发博框 ({used_selector})")

                await composer.click()
                await composer.fill(text)
                await asyncio.sleep(0.8)
                steps.append(f"填入微博正文 ({len(text)} 字)")

                if valid_images:
                    file_input = page.locator("input[type='file']").first
                    if await file_input.count() == 0:
                        pic_trigger = page.locator(
                            "button[title*='图片'], div[title*='图片'], span:has-text('图片')"
                        ).first
                        if await pic_trigger.is_visible(timeout=2000):
                            await pic_trigger.click()
                            await asyncio.sleep(0.8)
                    target_images = valid_images[:9]
                    await file_input.set_input_files(target_images)
                    steps.append(f"开始上传 {len(target_images)} 张配图")
                    if not await _wait_for_images_uploaded(page, len(target_images)):
                        timeout_shot = await save_step_screenshot(
                            page, self.settings.screenshots_dir, "weibo_upload_timeout"
                        )
                        return PublishResult(
                            platform=self.platform,
                            mode=mode,
                            status="failed",
                            message="微博配图上传未在规定时间内完成，已中止发布避免发出无图微博。",
                            screenshot_path=timeout_shot,
                            steps_log=steps,
                        )
                    steps.append(f"全部 {len(target_images)} 张配图上传并渲染就绪")

                preview_shot = await save_step_screenshot(
                    page, self.settings.screenshots_dir, f"weibo_{mode}_ready"
                )
                steps.append("截取发布前图文预览图")

                if mode == "dry_run":
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="dry_run_ok",
                        message="Dry-Run 完成：已完成正文填入与配图上传，未执行最终发送。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                pub_btn, pub_sel = await _find_first_visible(page, PUBLISH_BTN_SELECTORS, timeout_ms=3000)
                if pub_btn is None:
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未能定位微博「发送/发布」按钮。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                await pub_btn.click()
                steps.append(f"点击发布按钮 ({pub_sel})")
                await asyncio.sleep(4.5)

                if await has_text_marker(page, CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_post_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="点击发布后触发了微博安全验证，请人工处理后重试。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                final_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_published")
                if hasattr(page, "evaluate"):
                    still_dirty = await page.evaluate(
                        """() => {
                            const ta = document.querySelector("textarea[placeholder*='新鲜事'], div[class*='Form_input'] textarea, textarea");
                            return ta ? (ta.value || '').trim().length > 25 : false;
                        }"""
                    )
                    if still_dirty:
                        return PublishResult(
                            platform=self.platform,
                            mode=mode,
                            status="failed",
                            message="点击发送后正文仍残留在微博输入框内，未检测到发出完成，请核查截图。",
                            screenshot_path=final_shot,
                            steps_log=steps,
                        )

                steps.append("已保存发布后验证截图")
                await persist_storage_state(context, self.settings.weibo_state_file)
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="success",
                    message="微博发布指令已提交并完成页面截图校验。",
                    post_url="https://weibo.com/",
                    screenshot_path=final_shot,
                    steps_log=steps,
                )
            except Exception as exc:
                err_shot = None
                try:
                    err_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "weibo_error")
                except Exception:
                    pass
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="failed",
                    message=f"发布过程发生异常：{type(exc).__name__}: {exc}",
                    screenshot_path=err_shot,
                    steps_log=steps,
                )
            finally:
                await context.close()
