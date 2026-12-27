from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field


class PublishResult(BaseModel):
    """Standardized result returned by any social platform publisher."""

    platform: str
    mode: str  # publish | dry_run
    status: str  # success | dry_run_ok | needs_login | captcha_blocked | quota_exceeded | cooldown_blocked | failed
    message: str
    post_url: Optional[str] = None
    screenshot_path: Optional[str] = None
    steps_log: list[str] = Field(default_factory=list)


def validate_publish_inputs(
    platform: str,
    mode: str,
    image_paths: list[str],
    require_image: bool = False,
) -> tuple[list[str], Optional[PublishResult]]:
    """Validate publish mode and image attachment paths uniformly across platforms."""
    if mode not in ("publish", "dry_run"):
        return [], PublishResult(
            platform=platform,
            mode=mode,
            status="failed",
            message=f"Unsupported publish mode: {mode}",
        )
    valid_images = [p for p in image_paths if Path(p).is_file()]
    if require_image and not valid_images:
        return [], PublishResult(
            platform=platform,
            mode=mode,
            status="failed",
            message=f"{platform} 至少需要 1 张有效配图。",
        )
    if image_paths and len(valid_images) != len(image_paths):
        missing = [p for p in image_paths if not Path(p).is_file()]
        return [], PublishResult(
            platform=platform,
            mode=mode,
            status="failed",
            message=f"配图文件不存在：{missing}",
        )
    return valid_images, None


class BasePublisher(ABC):
    """Abstract publisher interface for multi-platform browser automation."""

    platform: str

    @abstractmethod
    async def check_session(self) -> dict[str, Any]:
        """Inspect whether persisted login cookies are active."""

    @abstractmethod
    async def open_login_window(self, timeout_seconds: int = 180) -> dict[str, Any]:
        """Launch a visible browser window for QR/manual authentication."""

    @abstractmethod
    async def publish(
        self,
        text: str,
        image_paths: list[str],
        mode: str = "publish",
    ) -> PublishResult:
        """Publish or dry-run a post with optional image attachments."""
