<div align="center">

# Social Autopilot Skill

**一个面向小红书、新浪微博、知乎（想法 & 专栏）的跨平台账号自动维护与图文发布 Agent Skill**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Playwright](https://img.shields.io/badge/Browser-Playwright-2EAD33.svg?logo=playwright&logoColor=white)](https://playwright.dev/)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-SKILL.md-111827.svg)](SKILL.md)

[English](README.md) | 简体中文

</div>

---

## 为什么做这个 Skill？

中文内容创作者与独立开发者在同时维护**小红书、微博、知乎**时，往往消耗大量时间在重复机械劳动上，而普通脚本极易踩中三类坑：
1. **官方接口门槛高或野生接口易失效**（未认证账号无发布权限，逆向接口频繁校验签名）。
2. **假成功与残缺发布**（图片还在转圈就点发送导致纯文字发出、知乎缩略图异步加载失败、小红书首枚 `#话题` 吞字错位）。
3. **跨平台水土不服**（小红书正文带外链限流、标题超 20 字报错、卡片比例被裁切、底部遮挡页脚）。

**`social-autopilot-skill`** 将一整套**实机跑通的 Playwright 持久化会话发布引擎 + `1080×1440` (`3:4`) 双主题视觉卡片渲染器 + SQLite 账号记忆与防风控护栏**封装为标准 [SKILL.md](SKILL.md)，可直接在 **Antigravity、Claude Code、Codex、Cursor** 或本地定时任务中使用。

---

## 核心特性

- **一次结构化创作，三端原生适配**：同一份 JSON 稿件自动衍生：
  - **小红书图文**：标题压缩至 `<=20` 字、外链自动清洗为可搜索提示（如 `GitHub 搜 owner/repo`）、Tiptap 光标预热与下拉点选绑定 `#话题`、强制 `1080×1440`（`3:4`）每卡一条精细排版 + 底部防遮挡留白。
  - **新浪微博**：强 Hook 首行 + 互动结尾、`#话题#` 标签、`1–9` 张配图上传进度轮询、提交后校验输入框清空防假成功。
  - **知乎想法 & 专栏长文**：想法支持 `api.zhihu.com/images/` 上传回执监听与「加载失败」拦截；专栏自动将结构化要点汇编为 Markdown 并通过 `ClipboardEvent` 粘贴进 Draft.js 富文本编辑器。
- **双风格高质感配图（按天自动交替）**：内置「暗黑玻璃风 `obsidian_glass`」与「瑞士社论风 `swiss_editorial`」，默认 `daily_alternate` 按自然日自动轮换，支持自定义品牌名称、角标与署名。
- **账号持续维护闭环**：内置 `status` 近 7–14 天防撞车记忆、各平台每日配额（知乎专栏 ≤1/天、小红书 ≤2/天）与最小冷却间隔（180 分钟 / 360 分钟）、`dry_run` 截图预演以及验证码自动熔断。

---

## 视觉卡片预览（`1080×1440` · `3:4`）

| 暗黑玻璃风（封面） | 暗黑玻璃风（内容卡） | 瑞士社论风（封面） | 瑞士社论风（内容卡） |
| :---: | :---: | :---: | :---: |
| ![Obsidian Cover](assets/demo_obsidian_cover.png) | ![Obsidian Content](assets/demo_obsidian_content.png) | ![Swiss Cover](assets/demo_swiss_cover.png) | ![Swiss Content](assets/demo_swiss_content.png) |

---

## 已解决的实战深坑汇总

| 平台 | 典型自动化深坑 | 本项目内置工程解法 |
| :--- | :--- | :--- |
| **小红书** | 发布按钮位于封闭 Shadow DOM `<xhs-publish-btn>`，常规选择器点不到 | 先匹配常规按钮，未命中时读取 `<xhs-publish-btn>` 宿主坐标执行真实鼠标偏移点击 |
| **小红书** | 正文末尾带 emoji 时 `Enter` 换行后第 1 个 `#话题` 吞字错位 | 强制将 ProseMirror `Selection` 折叠至文末，换行后先键入空格预热再输入 `#` 并匹配候选浮层 |
| **小红书** | 图片还在上传红圈转圈时提交导致丢图 | 轮询 `.img-container .mask.hover-mask` 数量对齐且 `.spinner-red` 归零后才放行 |
| **微博** | 图片未传完或风控静默拦截导致「发送」假成功 | 等待 `[class*="picbed"] img` 加载完毕且 `.woo-spinner-main` 清零，点击后校验输入框已清空 |
| **知乎想法** | 缩略图异步出现红色「加载失败」仍误提交 | 监听 `api.zhihu.com/images/` 接口成功回执，并在点击发布前后扫描 `加载失败` 状态 |
| **知乎专栏** | 直接粘贴 Markdown 丢失标题、引用块和超链接 | `markdown_to_zhihu_html()` 转干净 HTML 后通过 `ClipboardEvent('paste')` 注入 Draft.js |

---

## 3 分钟快速上手

### 1. 作为 Agent Skill 安装

将仓库克隆到项目 `.agents/skills/` 或全局 Skill 目录（如 `~/.agents/skills/`、`~/.gemini/config/skills/`）：

```bash
git clone https://github.com/neural-nomad-lee/social-autopilot-skill.git ~/.agents/skills/social-autopilot-skill
cd ~/.agents/skills/social-autopilot-skill
```

### 2. 安装 Python 依赖与 Chromium

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
```

### 3. 初始化账号人设并扫码持久化登录态

```bash
# 初始化 ~/.social-autopilot/profile.json（自定义品牌名、领域定位与发布频次）
python -m scripts.cli init-profile --brand-name "你的工作室名称" --brand-handle "@你的账号名"

# 首次扫码登录（Cookie 仅保存在本地 ~/.social-autopilot/.auth，绝不会上传）
python -m scripts.cli login weibo
python -m scripts.cli login zhihu
python -m scripts.cli login xiaohongshu

# 诊断运行环境与三平台会话状态
python -m scripts.cli doctor
```

### 4. 渲染预览、Dry-Run 演练与正式发布

```bash
# 渲染示例双风格卡片
python -m scripts.cli render --sample

# 或导入你的结构化内容稿件并自动渲染套图
python -m scripts.cli save-batch --file examples/post_payload.example.json

# 先在真实页面填入正文、传图、绑话题但不点击最终发布（生成现场核验截图）
python -m scripts.cli publish --next --target all --mode dry_run

# 确认无误后执行正式发布（受每日上限与冷却时间保护）
python -m scripts.cli publish --next --target all --mode publish
```

---

## 安全与合规声明

- **仅用于维护个人授权账号**：请遵守各平台社区规范，严禁用于批量注册、营销轰炸或非授权操作。
- **零验证码绕过**：触发滑动拼图或安全验证时立即返回 `captcha_blocked` 并保留截图，交由人工处理。
- **严格隐私隔离**：`.gitignore` 默认屏蔽 `.auth/`、`*.db`、`*_state.json`、`screenshots/` 等一切会话与本地数据文件。

---

## 开源协议

[MIT License](LICENSE)
