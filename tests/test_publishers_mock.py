from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from scripts.config import resolve_runtime_settings
from scripts.publishers.weibo_pub import WeiboPublisher
from scripts.publishers.xiaohongshu_pub import XiaohongshuPublisher
from scripts.publishers.zhihu_pub import ZhihuArticlePublisher, ZhihuPinPublisher


class _FakeLocator:
    def __init__(self, visible: bool = True, text: str = "", count_val: int = 1):
        self._visible = visible
        self._text = text
        self._count = count_val
        self.first = self
        self.last = self

    def nth(self, _idx: int):
        return self

    async def is_visible(self, timeout=0):
        return self._visible

    async def is_disabled(self):
        return False

    async def count(self):
        return self._count

    async def click(self):
        return None

    async def fill(self, _val):
        return None

    async def set_input_files(self, _files):
        return None

    async def inner_text(self, timeout=0):
        return self._text

    async def bounding_box(self):
        return {"x": 10.0, "y": 10.0, "width": 80.0, "height": 30.0}

    async def evaluate(self, _script, _arg=None):
        return None


class _FakeContext:
    def __init__(self, page, cookies_map=None):
        self.pages = [page]
        self._cookies_map = cookies_map or {}

    async def new_page(self):
        return self.pages[0]

    async def cookies(self, url: str = ""):
        return self._cookies_map.get(url, [])

    async def storage_state(self, path: str):
        Path(path).write_text('{"cookies": [], "origins": []}', encoding="utf-8")

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_weibo_publisher_branches(tmp_path: Path, monkeypatch):
    settings = resolve_runtime_settings(
        auth_dir=tmp_path / ".auth",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "outputs",
    )
    img = tmp_path / "card.png"
    img.write_bytes(b"png")

    class FakeWeiboPage:
        def __init__(self, logged_in: bool = True, captcha: bool = False):
            self.url = "https://weibo.com/" if logged_in else "https://passport.weibo.com/signin"
            self._logged_in = logged_in
            self._captcha = captcha
            self.keyboard = type("KB", (), {"press": lambda *_: None})()

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def screenshot(self, path: str, **_kwargs):
            Path(path).write_bytes(b"shot")

        def locator(self, selector: str):
            if selector == "body":
                return _FakeLocator(True, "安全验证 拖动滑块" if self._captcha else "微博首页")
            if "登录" in selector:
                return _FakeLocator(not self._logged_in)
            if any(k in selector for k in ("textarea", "发送", "发布", "file")):
                return _FakeLocator(self._logged_in)
            return _FakeLocator(False)

    def _patch(logged_in: bool, captcha: bool):
        page = FakeWeiboPage(logged_in=logged_in, captcha=captcha)

        @asynccontextmanager
        async def _pw():
            yield object()

        async def _launch(*_args, **_kwargs):
            return _FakeContext(page)

        monkeypatch.setattr("scripts.publishers.weibo_pub.async_playwright", _pw)
        monkeypatch.setattr("scripts.publishers.weibo_pub.launch_persistent_context", _launch)

    _patch(logged_in=True, captcha=False)
    pub = WeiboPublisher(settings=settings)
    dry = await pub.publish("测试微博", [str(img)], mode="dry_run")
    assert dry.status == "dry_run_ok"

    _patch(logged_in=False, captcha=False)
    need_login = await pub.publish("测试微博", [str(img)], mode="publish")
    assert need_login.status == "needs_login"

    _patch(logged_in=True, captcha=True)
    cap = await pub.publish("测试微博", [str(img)], mode="publish")
    assert cap.status == "captcha_blocked"


@pytest.mark.asyncio
async def test_zhihu_and_xhs_publishers_dry_run_mock(tmp_path: Path, monkeypatch):
    settings = resolve_runtime_settings(
        auth_dir=tmp_path / ".auth",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "outputs",
    )
    img = tmp_path / "card.png"
    img.write_bytes(b"png")

    class _FakeKeyboard:
        async def press(self, *_args, **_kwargs):
            return None

        async def insert_text(self, *_args, **_kwargs):
            return None

        async def type(self, *_args, **_kwargs):
            return None

    class _FakeMouse:
        async def click(self, *_args, **_kwargs):
            return None

        async def move(self, *_args, **_kwargs):
            return None

    class FakeRichPage:
        def __init__(self, url: str):
            self.url = url
            self.keyboard = _FakeKeyboard()
            self.mouse = _FakeMouse()

        def on(self, *_args, **_kwargs):
            return None

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_load_state(self, *_args, **_kwargs):
            return None

        async def screenshot(self, path: str, **_kwargs):
            Path(path).write_bytes(b"shot")

        async def evaluate(self, script: str, _arg=None):
            if "doneCards" in script:
                return {"doneCards": 1, "spinners": 0, "readyImgs": 1, "cards": 1}
            if "zhimg" in script:
                return {"attached": 1, "loaded": 1, "failed": False}
            if "上传失败" in script:
                return False
            return True

        def locator(self, selector: str):
            if selector == "body":
                return _FakeLocator(True, "正常创作页")
            if "登录" in selector:
                return _FakeLocator(False)
            return _FakeLocator(True)

    @asynccontextmanager
    async def _pw():
        yield object()

    zh_ctx = _FakeContext(
        FakeRichPage("https://zhuanlan.zhihu.com/write"),
        cookies_map={"https://www.zhihu.com": [{"name": "z_c0", "value": "token"}]},
    )

    async def _launch_zh(*_args, **_kwargs):
        return zh_ctx

    monkeypatch.setattr("scripts.publishers.zhihu_pub.async_playwright", _pw)
    monkeypatch.setattr("scripts.publishers.zhihu_pub.launch_persistent_context", _launch_zh)
    zh_art = ZhihuArticlePublisher(settings=settings)
    art_res = await zh_art.publish_article("测试专栏标题", "## 01. 章节\n\n- 正文内容", str(img), mode="dry_run")
    assert art_res.status == "dry_run_ok"

    zh_pin = ZhihuPinPublisher(settings=settings)
    pin_res = await zh_pin.publish("测试知乎想法", [], mode="dry_run")
    assert pin_res.status == "dry_run_ok"

    xhs_ctx = _FakeContext(
        FakeRichPage("https://creator.xiaohongshu.com/publish/publish"),
        cookies_map={"https://creator.xiaohongshu.com": [{"name": "web_session", "value": "token"}]},
    )

    async def _launch_xhs(*_args, **_kwargs):
        return xhs_ctx

    monkeypatch.setattr("scripts.publishers.xiaohongshu_pub.async_playwright", _pw)
    monkeypatch.setattr("scripts.publishers.xiaohongshu_pub.launch_persistent_context", _launch_xhs)
    xhs = XiaohongshuPublisher(settings=settings, headless=True)
    xhs_res = await xhs.publish_note("测试标题", "无外链正文", ["效率工具"], [str(img)], mode="dry_run")
    assert xhs_res.status == "dry_run_ok"
