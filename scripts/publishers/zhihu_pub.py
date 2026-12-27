from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, Optional

from playwright.async_api import Page, async_playwright

from scripts.adapters import markdown_to_zhihu_html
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

ZHIHU_LOGIN_MARKERS = ("zhihu.com/signin", "zhihu.com/account")
ZHIHU_CAPTCHA_MARKERS = ("安全验证", "请点击", "拖动滑块", "滑动拼图", "异常访问")


async def _wait_for_zhihu_ready(page: Page) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    await asyncio.sleep(1.8)


async def _is_zhihu_logged_in(page: Page, context) -> bool:
    if any(m in page.url.lower() for m in ZHIHU_LOGIN_MARKERS):
        return False
    try:
        cookies = await context.cookies("https://www.zhihu.com")
        return any(c.get("name") == "z_c0" and bool(c.get("value")) for c in cookies)
    except Exception:
        return False


async def _wait_pin_images_ready(
    page: Page,
    expected_count: int,
    uploaded_ids: set[str],
    timeout_seconds: float = 60.0,
) -> bool:
    """Wait until all N images complete Zhihu server-side processing without errors."""
    insert_btn = page.locator("button:has-text('插入图片')").first
    deadline = asyncio.get_event_loop().time() + timeout_seconds
    while asyncio.get_event_loop().time() < deadline:
        try:
            modal_failed = False
            if hasattr(page, "evaluate"):
                modal_failed = await page.evaluate(
                    "() => document.body ? document.body.innerText.includes('上传失败') : false"
                )
            if modal_failed:
                return False
            if (
                len(uploaded_ids) >= expected_count
                and await insert_btn.is_visible(timeout=500)
                and not await insert_btn.is_disabled()
            ):
                await asyncio.sleep(0.8)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.5)
    return False


class ZhihuPinPublisher(BasePublisher):
    """Playwright publisher for Zhihu Pins (知乎想法) using persisted sessions."""

    platform = "zhihu_pin"

    def __init__(self, settings: Optional[Settings] = None, headless: bool = True) -> None:
        self.settings = settings or resolve_runtime_settings()
        self.headless = headless

    def _has_profile_data(self) -> bool:
        return has_profile_data(self.settings.zhihu_state_file, self.settings.zhihu_profile_dir)

    async def check_session(self) -> dict[str, Any]:
        if not self._has_profile_data():
            return {
                "platform": "zhihu",
                "status": "uninitialized",
                "logged_in": False,
                "detail": "尚未进行过知乎扫码登录，请运行 `login zhihu`。",
            }
        try:
            async with async_playwright() as p:
                context = await launch_persistent_context(
                    p, self.settings.zhihu_profile_dir, headless=True, slow_mo=0
                )
                await restore_storage_state(context, self.settings.zhihu_state_file)
                page = context.pages[0] if context.pages else await context.new_page()
                try:
                    await page.goto("https://www.zhihu.com/", wait_until="domcontentloaded", timeout=30000)
                    await _wait_for_zhihu_ready(page)
                    logged_in = await _is_zhihu_logged_in(page, context)
                    if logged_in:
                        await persist_storage_state(context, self.settings.zhihu_state_file)
                    return {
                        "platform": "zhihu",
                        "status": "valid" if logged_in else "expired",
                        "logged_in": logged_in,
                        "detail": "知乎登录态有效" if logged_in else "知乎登录态已过期，请重新扫码登录。",
                    }
                finally:
                    await context.close()
        except Exception as exc:
            return {
                "platform": "zhihu",
                "status": "error",
                "logged_in": False,
                "detail": f"检测知乎登录态出错：{exc}",
            }

    async def open_login_window(self, timeout_seconds: int = 180) -> dict[str, Any]:
        async with async_playwright() as p:
            context = await launch_persistent_context(
                p, self.settings.zhihu_profile_dir, headless=False, slow_mo=40
            )
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto("https://www.zhihu.com/signin", wait_until="domcontentloaded", timeout=30000)
                await _wait_for_zhihu_ready(page)
                deadline = asyncio.get_event_loop().time() + timeout_seconds
                while asyncio.get_event_loop().time() < deadline:
                    if await _is_zhihu_logged_in(page, context):
                        await asyncio.sleep(3.0)
                        await persist_storage_state(context, self.settings.zhihu_state_file)
                        return {
                            "ok": True,
                            "platform": "zhihu",
                            "status": "valid",
                            "detail": "知乎登录成功并已持久化浏览器状态。",
                        }
                    await asyncio.sleep(1.5)
                return {
                    "ok": False,
                    "platform": "zhihu",
                    "status": "timeout",
                    "detail": f"等待知乎扫码登录超时（{timeout_seconds}秒）。",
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
                p, self.settings.zhihu_profile_dir, headless=self.headless, slow_mo=70
            )
            await restore_storage_state(context, self.settings.zhihu_state_file)
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto("https://www.zhihu.com/", wait_until="domcontentloaded", timeout=30000)
                await _wait_for_zhihu_ready(page)
                await dismiss_common_modals(page)
                steps.append("打开知乎首页")

                if await has_text_marker(page, ZHIHU_CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="检测到知乎安全验证拦截，已中止并保留截图。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                if not await _is_zhihu_logged_in(page, context):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_needs_login")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="needs_login",
                        message="知乎会话未登录或已过期，请先完成扫码登录。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                if await page.locator(".WritePinV2-Form").count() == 0:
                    pin_trigger = page.locator("button:has-text('发想法')").first
                    if await pin_trigger.is_visible(timeout=3000):
                        await pin_trigger.click()
                        await asyncio.sleep(1.5)
                        steps.append("展开知乎「发想法」编辑框")

                editor = page.locator(".WritePinV2-Form div.public-DraftEditor-content[role='textbox']").first
                if not await editor.is_visible(timeout=4000):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_no_editor")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未能定位知乎想法编辑框。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                select_all_key = "Meta+a" if sys.platform == "darwin" else "Control+a"
                await editor.click()
                await page.keyboard.press(select_all_key)
                await page.keyboard.press("Backspace")
                await asyncio.sleep(0.3)
                await page.keyboard.insert_text(text.rstrip() + " ")
                await asyncio.sleep(0.8)
                steps.append(f"填入知乎想法正文 ({len(text)} 字)")

                if valid_images:
                    uploaded_ids: set[str] = set()

                    async def _on_img_resp(resp) -> None:
                        if "api.zhihu.com/images/" in resp.url and resp.request.method == "GET":
                            try:
                                data = await resp.json()
                                if data.get("status") == "success":
                                    uploaded_ids.add(resp.url.split("/")[-1].split("?")[0])
                            except Exception:
                                pass

                    page.on("response", _on_img_resp)
                    img_btn = page.locator("[class*='WritePin'] button:has(svg.ZDI--Image24)").first
                    await img_btn.click()
                    await asyncio.sleep(1.2)
                    target_images = valid_images[:9]
                    file_input = page.locator("input[type='file'][accept='image/*']").last
                    await file_input.set_input_files(target_images)
                    steps.append(f"向知乎图片弹窗上传 {len(target_images)} 张卡片")
                    if not await _wait_pin_images_ready(page, len(target_images), uploaded_ids):
                        shot = await save_step_screenshot(
                            page, self.settings.screenshots_dir, "zhihu_pin_upload_timeout"
                        )
                        return PublishResult(
                            platform=self.platform,
                            mode=mode,
                            status="failed",
                            message="知乎想法图片上传等待超时，未能完成服务端处理。",
                            screenshot_path=shot,
                            steps_log=steps,
                        )
                    await page.locator("button:has-text('插入图片')").first.click()
                    pin_state = {"attached": 0, "loaded": 0, "failed": False}
                    for _ in range(12):
                        await asyncio.sleep(1.0)
                        if hasattr(page, "evaluate"):
                            pin_state = await page.evaluate(
                                """() => {
                                    const form = document.querySelector('.WritePinV2-Form');
                                    const box = form ? form.parentElement : null;
                                    if (!box) return { attached: 0, loaded: 0, failed: false };
                                    const imgs = Array.from(box.querySelectorAll('img[src*="zhimg"]'));
                                    const loaded = imgs.filter((el) => el.complete && el.naturalWidth > 0).length;
                                    const failed = (box.innerText || '').includes('加载失败');
                                    return { attached: imgs.length, loaded, failed };
                                }"""
                            )
                        if pin_state.get("failed") or pin_state.get("loaded", 0) >= len(target_images):
                            break
                    if pin_state.get("failed"):
                        fail_shot = await save_step_screenshot(
                            page, self.settings.screenshots_dir, "zhihu_pin_img_failed"
                        )
                        return PublishResult(
                            platform=self.platform,
                            mode=mode,
                            status="failed",
                            message="知乎想法草稿内存在「加载失败」缩略图，已中止发布。",
                            screenshot_path=fail_shot,
                            steps_log=steps,
                        )
                    steps.append(f"已确认插入全部卡片图片 (节点={pin_state.get('attached', 0)})")

                pub_btn = page.locator("[class*='WritePin'] button:has-text('发布')").first
                if not await pub_btn.is_visible(timeout=2000) or await pub_btn.is_disabled():
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_not_ready")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="知乎想法「发布」按钮不可见或仍被禁用。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                preview_shot = await save_step_screenshot(
                    page, self.settings.screenshots_dir, f"zhihu_pin_{mode}_ready"
                )
                steps.append("截取知乎想法发布前预览图")

                if mode == "dry_run":
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="dry_run_ok",
                        message="知乎想法 Dry-Run 完成：已完成正文填入与卡片插图，未点击最终发布。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                await pub_btn.click()
                steps.append("点击知乎想法发布按钮")
                await asyncio.sleep(4.5)

                if await has_text_marker(page, ZHIHU_CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(
                        page, self.settings.screenshots_dir, "zhihu_pin_post_captcha"
                    )
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="点击发布知乎想法后触发安全验证，请人工处理后重试。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                final_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_published")
                if hasattr(page, "evaluate"):
                    post_check = await page.evaluate(
                        """() => {
                            const txt = document.body ? document.body.innerText : '';
                            if (txt.includes('发布成功')) return { ok: true, reason: '' };
                            const form = document.querySelector('.WritePinV2-Form');
                            const box = form ? form.parentElement : null;
                            if (box && (box.innerText || '').includes('加载失败')) {
                                return { ok: false, reason: '提交时出现「加载失败」缩略图' };
                            }
                            if (box && (box.innerText || '').includes('发布中')) {
                                return { ok: false, reason: '仍停留在「发布中」未见发布成功回执' };
                            }
                            return { ok: true, reason: '' };
                        }"""
                    )
                    if not post_check.get("ok", True):
                        return PublishResult(
                            platform=self.platform,
                            mode=mode,
                            status="failed",
                            message=f"知乎想法提交未完成校验：{post_check.get('reason', '状态异常')}。",
                            screenshot_path=final_shot,
                            steps_log=steps,
                        )
                steps.append("已保存知乎想法发布后校验截图")
                await persist_storage_state(context, self.settings.zhihu_state_file)
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="success",
                    message="知乎想法发布指令已提交并完成页面截图校验。",
                    post_url="https://www.zhihu.com/",
                    screenshot_path=final_shot,
                    steps_log=steps,
                )
            except Exception as exc:
                err_shot = None
                try:
                    err_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_pin_error")
                except Exception:
                    pass
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="failed",
                    message=f"发布知乎想法发生异常：{type(exc).__name__}: {exc}",
                    screenshot_path=err_shot,
                    steps_log=steps,
                )
            finally:
                await context.close()


class ZhihuArticlePublisher(ZhihuPinPublisher):
    """Playwright publisher for Zhihu Zhuanlan Articles (知乎专栏文章)."""

    platform = "zhihu_article"

    async def publish_article(
        self,
        title: str,
        markdown_body: str,
        cover_image_path: Optional[str] = None,
        mode: str = "publish",
    ) -> PublishResult:
        if mode not in ("publish", "dry_run"):
            return PublishResult(
                platform=self.platform,
                mode=mode,
                status="failed",
                message=f"Unsupported publish mode: {mode}",
            )

        html_body = markdown_to_zhihu_html(markdown_body)
        steps: list[str] = []
        async with async_playwright() as p:
            context = await launch_persistent_context(
                p, self.settings.zhihu_profile_dir, headless=self.headless, slow_mo=70
            )
            await restore_storage_state(context, self.settings.zhihu_state_file)
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto("https://zhuanlan.zhihu.com/write", wait_until="domcontentloaded", timeout=30000)
                await _wait_for_zhihu_ready(page)
                await dismiss_common_modals(page)
                steps.append("打开知乎专栏写作页")

                if await has_text_marker(page, ZHIHU_CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_art_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="检测到知乎安全验证拦截，已中止并保留截图。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                if not await _is_zhihu_logged_in(page, context):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_art_needs_login")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="needs_login",
                        message="知乎会话未登录或已过期，请先完成扫码登录。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                title_input = page.locator("textarea[placeholder*='请输入标题']").first
                await title_input.fill(title[:100])
                steps.append(f"填入专栏文章标题 ({len(title[:100])} 字)")

                select_all_key = "Meta+a" if sys.platform == "darwin" else "Control+a"
                editor = page.locator("div.public-DraftEditor-content[role='textbox']").first
                await editor.click()
                await page.keyboard.press(select_all_key)
                await page.keyboard.press("Backspace")
                await asyncio.sleep(0.3)
                await page.evaluate(
                    """({ html, plain }) => {
                        const ed = document.querySelector('div.public-DraftEditor-content[role="textbox"]');
                        if (!ed) return;
                        const dt = new DataTransfer();
                        dt.setData('text/html', html);
                        dt.setData('text/plain', plain);
                        ed.dispatchEvent(new ClipboardEvent('paste', {
                            clipboardData: dt,
                            bubbles: true,
                            cancelable: true
                        }));
                    }""",
                    {"html": html_body, "plain": markdown_body},
                )
                await asyncio.sleep(2.0)
                steps.append("通过富文本粘贴写入专栏正文")

                if cover_image_path and Path(cover_image_path).is_file():
                    try:
                        await page.locator("button:has-text('发布设置')").first.click()
                        await asyncio.sleep(1.0)
                        cover_input = page.locator("input.UploadPicture-input[type='file']").first
                        if await cover_input.count() > 0:
                            await cover_input.set_input_files(cover_image_path)
                            await asyncio.sleep(3.5)
                            steps.append("已上传专栏封面图")
                        await page.locator("button:has-text('回到顶部')").first.click()
                        await asyncio.sleep(0.5)
                    except Exception:
                        steps.append("封面上传跳过（不影响正文发布）")

                preview_shot = await save_step_screenshot(
                    page, self.settings.screenshots_dir, f"zhihu_article_{mode}_ready"
                )
                steps.append("截取知乎专栏发布前预览图")

                if mode == "dry_run":
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="dry_run_ok",
                        message="知乎专栏 Dry-Run 完成：已完成标题、富文本正文与封面填入，未点击最终发布。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                pub_btn = page.locator("button:has-text('发布')").last
                if await pub_btn.is_disabled():
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="知乎专栏「发布」按钮仍处于禁用状态。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )
                await pub_btn.click()
                steps.append("点击知乎专栏发布按钮")
                await asyncio.sleep(5.0)

                if await has_text_marker(page, ZHIHU_CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(
                        page, self.settings.screenshots_dir, "zhihu_art_post_captcha"
                    )
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="点击发布专栏后触发安全验证，请人工处理后重试。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                final_shot = await save_step_screenshot(
                    page, self.settings.screenshots_dir, "zhihu_article_published"
                )
                steps.append(f"已保存专栏发布后校验截图 ({page.url})")
                await persist_storage_state(context, self.settings.zhihu_state_file)
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="success",
                    message="知乎专栏文章已提交发布并完成页面截图校验。",
                    post_url=page.url if "/p/" in page.url else "https://zhuanlan.zhihu.com/",
                    screenshot_path=final_shot,
                    steps_log=steps,
                )
            except Exception as exc:
                err_shot = None
                try:
                    err_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "zhihu_art_error")
                except Exception:
                    pass
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="failed",
                    message=f"发布知乎专栏发生异常：{type(exc).__name__}: {exc}",
                    screenshot_path=err_shot,
                    steps_log=steps,
                )
            finally:
                await context.close()

    async def publish(
        self,
        text: str,
        image_paths: list[str],
        mode: str = "publish",
    ) -> PublishResult:
        lines = text.splitlines()
        title = lines[0][:90] if lines else "内容汇编"
        cover = image_paths[0] if image_paths else None
        return await self.publish_article(title=title, markdown_body=text, cover_image_path=cover, mode=mode)
