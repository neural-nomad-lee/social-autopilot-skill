from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = SKILL_ROOT / "templates"


def default_home_dir() -> Path:
    """Resolve runtime home directory from env or user home (~/.social-autopilot)."""
    env_home = os.environ.get("SOCIAL_AUTOPILOT_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".social-autopilot").resolve()


class AccountProfile(BaseModel):
    """Account persona, visual branding, and cadence configuration (profile.json)."""

    brand_name: str = "Creator Studio"
    brand_monogram: str = "CS"
    brand_handle: str = ""
    brand_tagline: str = "Creator Studio · 高信噪比内容与效率工作流"
    eyebrow_label: str = "CURATED BRIEF · STUDIO"
    cover_quote: str = "高信噪比表达、拒绝模板套话、面向真实实践判断。"
    niche: str = "Technology, Creator Workflows & Open Source Tools"
    tone_guidelines: str = "客观务实、结构清晰、重一手实践与可执行建议，拒绝标题党。"
    card_theme: str = "daily_alternate"
    daily_post_target: int = Field(default=2, ge=1, le=5)
    daily_max_posts: int = Field(default=5, ge=1, le=10)
    min_publish_interval_minutes: int = Field(default=180, ge=0)
    xhs_daily_max_posts: int = Field(default=2, ge=1, le=5)
    xhs_min_publish_interval_minutes: int = Field(default=360, ge=0)
    enable_weibo: bool = True
    enable_zhihu_pin: bool = True
    enable_zhihu_article: bool = True
    enable_xiaohongshu: bool = True
    default_xhs_topics: list[str] = Field(
        default_factory=lambda: ["效率工具", "干货分享", "内容创作", "自动化", "工作流"]
    )


class Settings(BaseSettings):
    """Runtime settings with overridable directories for isolated testing and multi-account runs."""

    model_config = SettingsConfigDict(
        env_prefix="SOCIAL_AUTOPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    home_dir: Path = Field(default_factory=default_home_dir)
    data_dir: Optional[Path] = None
    output_dir: Optional[Path] = None
    auth_dir: Optional[Path] = None
    profile_path: Optional[Path] = None

    timezone: str = "Asia/Shanghai"
    daily_max_posts: int = Field(default=5, ge=1, le=10)
    min_publish_interval_minutes: int = Field(default=180, ge=0)
    zhihu_article_max_per_day: int = Field(default=1, ge=1, le=3)
    xhs_daily_max_posts: int = Field(default=2, ge=1, le=5)
    xhs_min_publish_interval_minutes: int = Field(default=360, ge=0)
    xhs_headless: bool = False
    github_token: str = ""

    @property
    def resolved_data_dir(self) -> Path:
        return (self.data_dir or (self.home_dir / "data")).expanduser().resolve()

    @property
    def resolved_output_dir(self) -> Path:
        return (self.output_dir or (self.home_dir / "outputs")).expanduser().resolve()

    @property
    def resolved_auth_dir(self) -> Path:
        return (self.auth_dir or (self.home_dir / ".auth")).expanduser().resolve()

    @property
    def resolved_profile_path(self) -> Path:
        return (self.profile_path or (self.home_dir / "profile.json")).expanduser().resolve()

    @property
    def db_path(self) -> Path:
        return self.resolved_data_dir / "autopilot.db"

    @property
    def candidates_dir(self) -> Path:
        return self.resolved_data_dir / "candidates"

    @property
    def drafts_dir(self) -> Path:
        return self.resolved_data_dir / "drafts"

    @property
    def cards_dir(self) -> Path:
        return self.resolved_output_dir / "cards"

    @property
    def screenshots_dir(self) -> Path:
        return self.resolved_output_dir / "screenshots"

    @property
    def weibo_profile_dir(self) -> Path:
        return self.resolved_auth_dir / "weibo_profile"

    @property
    def weibo_state_file(self) -> Path:
        return self.resolved_auth_dir / "weibo_state.json"

    @property
    def zhihu_profile_dir(self) -> Path:
        return self.resolved_auth_dir / "zhihu_profile"

    @property
    def zhihu_state_file(self) -> Path:
        return self.resolved_auth_dir / "zhihu_state.json"

    @property
    def xhs_profile_dir(self) -> Path:
        return self.resolved_auth_dir / "xhs_profile"

    @property
    def xhs_state_file(self) -> Path:
        return self.resolved_auth_dir / "xhs_state.json"

    def ensure_runtime_dirs(self, include_auth: bool = True) -> None:
        """Create local runtime directories if missing."""
        targets = [
            self.resolved_data_dir,
            self.candidates_dir,
            self.drafts_dir,
            self.resolved_output_dir,
            self.cards_dir,
            self.screenshots_dir,
        ]
        if include_auth:
            targets.extend(
                [
                    self.resolved_auth_dir,
                    self.weibo_profile_dir,
                    self.zhihu_profile_dir,
                    self.xhs_profile_dir,
                ]
            )
        for path in targets:
            path.mkdir(parents=True, exist_ok=True)


def load_account_profile(settings: Settings) -> AccountProfile:
    """Load profile.json if present, otherwise return default AccountProfile."""
    p = settings.resolved_profile_path
    if p.is_file():
        return AccountProfile.model_validate_json(p.read_text(encoding="utf-8"))
    return AccountProfile()


def save_account_profile(profile: AccountProfile, path: Path) -> Path:
    """Persist AccountProfile JSON to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def resolve_runtime_settings(
    auth_dir: Optional[Path] = None,
    data_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    profile_path: Optional[Path] = None,
    include_auth: bool = True,
) -> Settings:
    """Construct Settings with explicit CLI overrides and ensure local directories exist."""
    kwargs: dict[str, object] = {}
    if auth_dir is not None:
        kwargs["auth_dir"] = auth_dir
    if data_dir is not None:
        kwargs["data_dir"] = data_dir
    if output_dir is not None:
        kwargs["output_dir"] = output_dir
    if profile_path is not None:
        kwargs["profile_path"] = profile_path
    settings = Settings(**kwargs)
    settings.ensure_runtime_dirs(include_auth=include_auth)
    return settings
