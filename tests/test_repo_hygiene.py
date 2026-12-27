from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.collectors import SourceSpec
from scripts.config import AccountProfile
from scripts.state_store import PostBatchPayload

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PATTERNS = [
    re.compile("agi" + r"[-_ ]?hunt", re.IGNORECASE),
    re.compile("agi" + r"[-_ ]?radar", re.IGNORECASE),
    re.compile("agi" + "hunt" + r"\.info", re.IGNORECASE),
    re.compile("\u9020\u7269\u8005\u5907\u5fd8\u5f55"),
    re.compile("\u7b97\u529b\u8fb9\u754c\u7b14\u8bb0"),
    re.compile("\u4f5c\u56fe\u5c0f\u5b66\u751f"),
    re.compile("/Users/" + "lixiaoyu"),
]

SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache", "outputs", "data", ".auth"}
TEXT_SUFFIXES = {".md", ".py", ".html", ".json", ".toml", ".yml", ".yaml", ".txt"}


def test_zero_forbidden_keywords_or_personal_paths():
    violations: list[str] = []
    for path in REPO_ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in {"LICENSE", ".gitignore"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for pattern in FORBIDDEN_PATTERNS:
            if pattern.search(text):
                violations.append(f"{path.relative_to(REPO_ROOT)} matched {pattern.pattern}")
    assert not violations, f"Forbidden terms found: {violations}"


def test_skill_frontmatter_and_example_schemas():
    skill_md = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\n")
    frontmatter = skill_md.split("---\n", 2)[1]
    assert "name: social-autopilot" in frontmatter
    assert "description:" in frontmatter

    examples_dir = REPO_ROOT / "examples"
    AccountProfile.model_validate_json((examples_dir / "profile.example.json").read_text(encoding="utf-8"))
    PostBatchPayload.model_validate_json((examples_dir / "post_payload.example.json").read_text(encoding="utf-8"))
    raw_sources = json.loads((examples_dir / "sources.example.json").read_text(encoding="utf-8"))
    assert len(raw_sources) >= 2
    for item in raw_sources:
        SourceSpec.model_validate(item)


def test_no_sensitive_runtime_artifacts_present():
    for forbidden_dir in (".auth", "data"):
        target = REPO_ROOT / forbidden_dir
        assert not target.exists(), f"Sensitive directory {forbidden_dir} must not exist in repo root"
    assert not list(REPO_ROOT.rglob("*.db"))
    assert not list(REPO_ROOT.rglob("*_state.json"))
