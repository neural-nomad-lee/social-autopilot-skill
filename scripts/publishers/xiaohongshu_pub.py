from __future__ import annotations

import asyncio
from typing import Any, Optional

from playwright.async_api import Page, async_playwright

from scripts.adapters import extract_xhs_topics, format_xhs_title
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

XHS_LOGIN_MARKERS = ("/login", "signin", "passport")
XHS_CAPTCHA_MARKERS = ("滑动验证", "滑块", "请完成验证", "安全验证", "验证过于频繁", "访问异常")


async def _wait_for_xhs_ready(page: Page, wait_for_publish: bool = False) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:
        pass
    if wait_for_publish and hasattr(page, "evaluate"):
        for _ in range(20):
            try:
                ready = await page.evaluate(
                    """() => {
                        if (document.querySelector("input[type='file'], .creator-tab")) return true;
                        const txt = document.body ? document.body.innerText : '';
                        return txt.includes('扫码登录') || txt.includes('上传图文') || txt.includes('滑动验证');
                    }"""
                )
                if ready:
                    await asyncio.sleep(0.8)
                    return
            except Exception:
                pass
            await asyncio.sleep(0.8)
    await asyncio.sleep(1.5)


async def _is_xhs_logged_in(page: Page, context) -> bool:
    if any(m in page.url.lower() for m in XHS_LOGIN_MARKERS):
        return False
    try:
        cookies = await context.cookies("https://creator.xiaohongshu.com")
        has_cookie = any(
            c.get("name") in ("web_session", "customer-sso-sid", "x-user-id-creator.xiaohongshu.com")
            and bool(c.get("value"))
            for c in cookies
        )
        if has_cookie:
            return True
    except Exception:
        pass
    try:
        login_prompt = page.locator("text=扫码登录, text=手机号登录, button:has-text('登录')").first
        if await login_prompt.is_visible(timeout=800):
            return False
    except Exception:
        pass
    return "/creator" in page.url or "/publish" in page.url


async def _wait_xhs_images_uploaded(
    page: Page,
    expected_count: int,
    timeout_seconds: float = 75.0,
) -> bool:
    """Wait until every XHS thumbnail transitions from uploading spinner to hover-mask ready state."""
    if not hasattr(page, "evaluate"):
        await asyncio.sleep(0.5)
        return True
    deadline = asyncio.get_event_loop().time() + timeout_seconds
    while asyncio.get_event_loop().time() < deadline:
        try:
            state = await page.evaluate(
                """() => {
                    const doneCards = document.querySelectorAll('.img-container .mask.hover-mask').length;
                    const spinners = document.querySelectorAll(
                        '.img-container .mask.uploading, .img-container .spinner-red, [class*="progress"], .el-loading-mask'
                    ).length;
                    const imgs = Array.from(document.querySelectorAll(
                        '.img-container img.preview, .format-img img, .img-list img, .upload-list img, [class*="img-card"] img'
                    ));
                    const readyImgs = imgs.filter((el) => el.complete && el.naturalWidth > 0).length;
                    const cards = document.querySelectorAll('.img-container, .img-list-item, [class*="img-card"]').length;
                    return { doneCards, spinners, readyImgs, cards };
                }"""
            )
            if state["doneCards"] >= expected_count and state["spinners"] == 0:
                await asyncio.sleep(1.0)
                return True
        except Exception:
            pass
        await asyncio.sleep(0.8)
    return False


async def _click_xhs_publish_button(page: Page) -> Optional[str]:
    """Click the visible enabled XHS publish button, supporting closed Shadow DOM <xhs-publish-btn>."""
    for pub_sel in (
        "button.publishBtn:not([disabled])",
        "button:text-is('发布'):not([disabled])",
        "button:has-text('发布'):not([disabled])",
        "[class*='publishBtn']:not([disabled])",
    ):
        try:
            loc = page.locator(pub_sel)
            count = await loc.count() if hasattr(loc, "count") else 1
            for idx in range(min(count, 8)):
                candidate = loc.nth(idx) if hasattr(loc, "nth") else loc.first
                if not (hasattr(candidate, "is_visible") and await candidate.is_visible(timeout=800)):
                    continue
                if hasattr(candidate, "inner_text"):
                    btn_text = (await candidate.inner_text(timeout=400)).strip()
                    if "has-text('发布')" in pub_sel and btn_text and btn_text not in ("发布", "确认发布", "立即发布"):
                        continue
                await candidate.click()
                return pub_sel
        except Exception:
            continue

    try:
        xhs_host = page.locator("xhs-publish-btn").first
        if hasattr(xhs_host, "count") and await xhs_host.count() > 0:
            submit_disabled = (
                await xhs_host.get_attribute("submit-disabled")
                if hasattr(xhs_host, "get_attribute")
                else None
            )
            is_publish = (
                await xhs_host.get_attribute("is-publish")
                if hasattr(xhs_host, "get_attribute")
                else None
            )
            if submit_disabled == "true" or is_publish == "false":
                return None
            if hasattr(xhs_host, "scroll_into_view_if_needed"):
                await xhs_host.scroll_into_view_if_needed()
                await asyncio.sleep(0.3)
            box = await xhs_host.bounding_box() if hasattr(xhs_host, "bounding_box") else None
            if box and box["width"] > 0 and box["height"] > 0 and hasattr(page, "mouse"):
                save_draft = (
                    await xhs_host.get_attribute("is-save-draft")
                    if hasattr(xhs_host, "get_attribute")
                    else "true"
                )
                center_x = box["x"] + box["width"] / 2.0
                offset_x = min(64.0, box["width"] * 0.12) if save_draft != "false" else 0.0
                click_x = center_x + offset_x
                click_y = box["y"] + box["height"] / 2.0
                if hasattr(page.mouse, "move"):
                    await page.mouse.move(click_x, click_y)
                    await asyncio.sleep(0.15)
                await page.mouse.click(click_x, click_y)
                return "xhs-publish-btn"
    except Exception:
        pass
    return None


async def _wait_xhs_post_submitted(page: Page, timeout_seconds: float = 12.0) -> tuple[bool, bool]:
    """Poll after clicking publish; returns (submitted_ok, captcha_hit)."""
    await asyncio.sleep(2.0)
    if await has_text_marker(page, XHS_CAPTCHA_MARKERS):
        return False, True
    if not hasattr(page, "evaluate"):
        return True, False

    deadline = asyncio.get_event_loop().time() + timeout_seconds
    while asyncio.get_event_loop().time() < deadline:
        if await has_text_marker(page, XHS_CAPTCHA_MARKERS):
            return False, True
        try:
            submitted = await page.evaluate(
                """() => {
                    const href = window.location.href || '';
                    if (href.includes('success') || href.includes('note-manager') || href.includes('published=true')) return true;
                    const txt = document.body ? document.body.innerText : '';
                    if (txt.includes('发布成功') || txt.includes('笔记发布成功')) return true;
                    const editor = document.querySelector('div.tiptap.ProseMirror, #post-textarea, .ql-editor, [contenteditable="true"]');
                    if (!editor) return true;
                    return (editor.innerText || '').trim().length < 10;
                }"""
            )
            if submitted:
                await asyncio.sleep(1.0)
                return True, False
        except Exception:
            pass
        await asyncio.sleep(1.0)
    return False, await has_text_marker(page, XHS_CAPTCHA_MARKERS)


class XiaohongshuPublisher(BasePublisher):
    """Playwright publisher for Xiaohongshu Creator Studio (图文笔记)."""

    platform = "xiaohongshu"

    def __init__(self, settings: Optional[Settings] = None, headless: Optional[bool] = None) -> None:
        self.settings = settings or resolve_runtime_settings()
        self.headless = self.settings.xhs_headless if headless is None else headless

    def _has_profile_data(self) -> bool:
        return has_profile_data(self.settings.xhs_state_file, self.settings.xhs_profile_dir)

    async def check_session(self) -> dict[str, Any]:
        if not self._has_profile_data():
            return {
                "platform": self.platform,
                "status": "uninitialized",
                "logged_in": False,
                "detail": "尚未进行过小红书扫码登录，请运行 `login xiaohongshu`。",
            }
        try:
            async with async_playwright() as p:
                context = await launch_persistent_context(
                    p,
                    self.settings.xhs_profile_dir,
                    headless=True,
                    slow_mo=0,
                    stealth=True,
                    channel="chrome",
                )
                await restore_storage_state(context, self.settings.xhs_state_file)
                page = context.pages[0] if context.pages else await context.new_page()
                try:
                    await page.goto(
                        "https://creator.xiaohongshu.com/creator/home",
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    await _wait_for_xhs_ready(page)
                    logged_in = await _is_xhs_logged_in(page, context)
                    if logged_in:
                        await persist_storage_state(context, self.settings.xhs_state_file)
                    return {
                        "platform": self.platform,
                        "status": "valid" if logged_in else "expired",
                        "logged_in": logged_in,
                        "detail": "小红书创作者登录态有效"
                        if logged_in
                        else "小红书登录态已过期，请重新扫码登录。",
                    }
                finally:
                    await context.close()
        except Exception as exc:
            return {
                "platform": self.platform,
                "status": "error",
                "logged_in": False,
                "detail": f"检测小红书登录态出错：{exc}",
            }

    async def open_login_window(self, timeout_seconds: int = 180) -> dict[str, Any]:
        async with async_playwright() as p:
            context = await launch_persistent_context(
                p,
                self.settings.xhs_profile_dir,
                headless=False,
                slow_mo=40,
                stealth=True,
                channel="chrome",
            )
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                await page.goto(
                    "https://creator.xiaohongshu.com/login",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                await _wait_for_xhs_ready(page)
                deadline = asyncio.get_event_loop().time() + timeout_seconds
                while asyncio.get_event_loop().time() < deadline:
                    if await _is_xhs_logged_in(page, context) and "/login" not in page.url.lower():
                        await asyncio.sleep(3.0)
                        await persist_storage_state(context, self.settings.xhs_state_file)
                        return {
                            "ok": True,
                            "platform": self.platform,
                            "status": "valid",
                            "detail": "小红书创作者登录成功并已持久化浏览器状态。",
                        }
                    await asyncio.sleep(1.5)
                return {
                    "ok": False,
                    "platform": self.platform,
                    "status": "timeout",
                    "detail": f"等待小红书扫码登录超时（{timeout_seconds}秒）。",
                }
            finally:
                await context.close()

    async def publish(
        self,
        text: str,
        image_paths: list[str],
        mode: str = "dry_run",
    ) -> PublishResult:
        first_line = (text.strip().splitlines() or ["今日干货分享"])[0]
        title = format_xhs_title(first_line, max_chars=20)
        topics = extract_xhs_topics(text)
        return await self.publish_note(
            title=title,
            text=text,
            topics=topics,
            image_paths=image_paths,
            mode=mode,
        )

    async def publish_note(
        self,
        title: str,
        text: str,
        topics: list[str],
        image_paths: list[str],
        mode: str = "dry_run",
    ) -> PublishResult:
        valid_images, err_res = validate_publish_inputs(
            self.platform, mode, image_paths, require_image=True
        )
        if err_res is not None:
            return err_res

        clean_title = format_xhs_title(title or "今日干货分享", max_chars=20)
        clean_body = (text or "").strip()[:920]
        target_images = valid_images[:18]
        steps: list[str] = []

        async with async_playwright() as p:
            context = await launch_persistent_context(
                p,
                self.settings.xhs_profile_dir,
                headless=self.headless,
                slow_mo=85,
                stealth=True,
                channel="chrome",
            )
            await restore_storage_state(context, self.settings.xhs_state_file)
            page = context.pages[0] if context.pages else await context.new_page()
            try:
                last_nav_err: Optional[Exception] = None
                for _ in range(2):
                    try:
                        await page.goto(
                            "https://creator.xiaohongshu.com/publish/publish",
                            wait_until="domcontentloaded",
                            timeout=45000,
                        )
                        last_nav_err = None
                        break
                    except Exception as nav_exc:
                        last_nav_err = nav_exc
                        await asyncio.sleep(2.5)
                if last_nav_err is not None:
                    raise last_nav_err

                await _wait_for_xhs_ready(page, wait_for_publish=True)
                await dismiss_common_modals(page)
                steps.append("打开小红书创作者发布页")

                if await has_text_marker(page, XHS_CAPTCHA_MARKERS):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="检测到小红书安全验证/滑块拦截，已安全中止并保留截图。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                if not await _is_xhs_logged_in(page, context):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_needs_login")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="needs_login",
                        message="小红书会话未登录或已过期，请先完成扫码登录。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                switched_tab = False
                for tab_sel in (
                    ".creator-tab span.title:text-is('上传图文')",
                    "span:text-is('上传图文')",
                    "text=上传图文",
                ):
                    try:
                        tabs = page.locator(tab_sel)
                        tab_count = await tabs.count()
                        for idx in range(tab_count):
                            candidate = tabs.nth(idx) if hasattr(tabs, "nth") else tabs.first
                            box = await candidate.bounding_box() if hasattr(candidate, "bounding_box") else None
                            if box and box["x"] >= 0 and box["y"] >= 0 and box["width"] > 0 and hasattr(page, "mouse"):
                                await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                                await asyncio.sleep(1.2)
                                steps.append("切换至「上传图文」Tab")
                                switched_tab = True
                                break
                            if box is None and await candidate.is_visible(timeout=1200):
                                await candidate.click()
                                await asyncio.sleep(1.0)
                                steps.append("切换至「上传图文」Tab")
                                switched_tab = True
                                break
                        if switched_tab:
                            break
                    except Exception:
                        continue

                file_input = page.locator(
                    "input.upload-input[accept*='png'], input[type='file'][accept*='image'], input[type='file'][accept*='png'], input[type='file']"
                ).first
                if await file_input.count() == 0:
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_no_file_input")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未找到小红书图片上传控件，页面结构可能已变更。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                await file_input.set_input_files(target_images)
                steps.append(f"上传 {len(target_images)} 张 3:4 卡片配图")
                if not await _wait_xhs_images_uploaded(page, len(target_images)):
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_upload_timeout")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="小红书图片上传等待超时或未完成全部渲染。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )
                steps.append(f"确认全部 {len(target_images)} 张配图上传渲染完毕")

                try:
                    guide_btn = page.locator("button.feature-guide__btn, button:has-text('我知道了')").first
                    if hasattr(guide_btn, "is_visible") and await guide_btn.is_visible(timeout=1200):
                        await guide_btn.click()
                        await asyncio.sleep(0.4)
                except Exception:
                    pass

                title_input = None
                for sel in (
                    "input[placeholder*='填写标题']",
                    "input.d-text[placeholder*='标题']",
                    "input[maxlength='20']",
                    "input[placeholder*='标题']",
                ):
                    loc = page.locator(sel).first
                    try:
                        if await loc.is_visible(timeout=2500):
                            title_input = loc
                            break
                    except Exception:
                        continue

                if title_input is None:
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_no_title_input")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未能定位小红书 20 字标题输入框。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )
                await title_input.click()
                await title_input.fill(clean_title)
                await asyncio.sleep(0.6)
                steps.append(f"填入小红书短标题 ({len(clean_title)}/20 字)")

                editor = None
                for sel in (
                    "div.tiptap.ProseMirror",
                    ".ProseMirror[contenteditable='true']",
                    "#post-textarea",
                    "div.ql-editor",
                    "div[contenteditable='true'][role='textbox']",
                    "div[contenteditable='true']",
                ):
                    loc = page.locator(sel).last
                    try:
                        if await loc.is_visible(timeout=2500):
                            editor = loc
                            break
                    except Exception:
                        continue

                if editor is None:
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_no_editor")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未能定位小红书正文编辑器。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )
                await editor.click()
                await page.keyboard.insert_text(clean_body)
                await asyncio.sleep(0.6)
                if hasattr(editor, "evaluate"):
                    try:
                        await editor.evaluate(
                            """(el) => {
                                el.focus();
                                const range = document.createRange();
                                range.selectNodeContents(el);
                                range.collapse(false);
                                const sel = window.getSelection();
                                sel.removeAllRanges();
                                sel.addRange(range);
                            }"""
                        )
                    except Exception:
                        pass
                await page.keyboard.press("Enter")
                await asyncio.sleep(0.6)
                await page.keyboard.type(" ", delay=40)
                await asyncio.sleep(0.6)

                topic_pop_selectors = (
                    "[data-tippy-root] li",
                    "[data-tippy-root] [class*='item']",
                    ".tippy-box li",
                    ".tippy-box [class*='item']",
                    "[class*='topic-list'] li",
                    "[class*='topic-list'] [class*='item']",
                    "[class*='mention'] [class*='item']",
                    ".d-popover li",
                    ".d-popover [class*='item']",
                )
                for idx, topic in enumerate(topics[:5]):
                    await page.keyboard.type("#", delay=50)
                    await asyncio.sleep(0.75 if idx == 0 else 0.45)
                    await page.keyboard.type(topic, delay=70)
                    await asyncio.sleep(1.5)
                    picked = False
                    saw_popup_mismatch = False
                    topic_lower = topic.lower()
                    prefix = topic_lower[:2] if len(topic_lower) >= 2 else topic_lower
                    for pop_sel in topic_pop_selectors:
                        try:
                            pop_loc = page.locator(pop_sel)
                            pop_count = await pop_loc.count() if hasattr(pop_loc, "count") else 1
                            for item_idx in range(min(pop_count, 6)):
                                item = pop_loc.nth(item_idx) if hasattr(pop_loc, "nth") else pop_loc.first
                                if not (hasattr(item, "is_visible") and await item.is_visible(timeout=250)):
                                    continue
                                item_text = (
                                    (await item.inner_text(timeout=300)).strip().lower()
                                    if hasattr(item, "inner_text")
                                    else ""
                                )
                                if topic_lower in item_text or (prefix and prefix in item_text):
                                    await item.click()
                                    picked = True
                                    break
                                if item_text:
                                    saw_popup_mismatch = True
                            if picked:
                                break
                        except Exception:
                            continue
                    if not picked:
                        if saw_popup_mismatch:
                            await page.keyboard.press("Escape")
                        else:
                            await page.keyboard.press("Enter")
                    await asyncio.sleep(0.3)
                    await page.keyboard.type(" ", delay=30)
                    await asyncio.sleep(0.4)
                steps.append(f"填入去外链正文 ({len(clean_body)} 字) 并绑定 {len(topics[:5])} 个话题")

                if hasattr(page, "evaluate"):
                    await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                    await asyncio.sleep(0.5)

                preview_shot = await save_step_screenshot(page, self.settings.screenshots_dir, f"xhs_{mode}_ready")
                steps.append("截取小红书发布前预览截图")

                if mode == "dry_run":
                    await persist_storage_state(context, self.settings.xhs_state_file)
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="dry_run_ok",
                        message="小红书 Dry-Run 完成：已上传 3:4 套图并填好 20 字标题、去外链正文与话题，未点击发布。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                await asyncio.sleep(1.0)
                clicked_target = await _click_xhs_publish_button(page)
                if clicked_target is None:
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="未检测到可点击的小红书「发布」按钮。",
                        screenshot_path=preview_shot,
                        steps_log=steps,
                    )

                steps.append(f"点击小红书发布按钮 ({clicked_target})")
                submitted_ok, captcha_hit = await _wait_xhs_post_submitted(page, timeout_seconds=12.0)
                if captcha_hit:
                    shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_post_captcha")
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="captcha_blocked",
                        message="点击小红书发布后触发安全验证，已保存截图等待人工处理。",
                        screenshot_path=shot,
                        steps_log=steps,
                    )

                final_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_published")
                if not submitted_ok:
                    return PublishResult(
                        platform=self.platform,
                        mode=mode,
                        status="failed",
                        message="点击小红书发布后未检测到成功跳转或编辑区清空，请检查现场截图。",
                        screenshot_path=final_shot,
                        steps_log=steps,
                    )

                await persist_storage_state(context, self.settings.xhs_state_file)
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="success",
                    message="小红书图文笔记发布指令已提交并完成页面回执校验。",
                    post_url="https://creator.xiaohongshu.com/new/note-manager",
                    screenshot_path=final_shot,
                    steps_log=steps,
                )
            except Exception as exc:
                err_shot = None
                try:
                    err_shot = await save_step_screenshot(page, self.settings.screenshots_dir, "xhs_error")
                except Exception:
                    pass
                return PublishResult(
                    platform=self.platform,
                    mode=mode,
                    status="failed",
                    message=f"发布小红书发生异常：{type(exc).__name__}: {exc}",
                    screenshot_path=err_shot,
                    steps_log=steps,
                )
            finally:
                await context.close()
