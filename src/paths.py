"""CWD-independent asset path resolver for zhibu-layout (works in repo checkout and external PCB workspaces)."""

from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_SRC_DIR = Path(__file__).resolve().parent
_DEFAULT_REPO_ROOT = _PACKAGE_SRC_DIR.parent


def get_zhibu_home() -> Path:
    """Resolve the zhibu-layout asset root (honoring ZHIBU_HOME env var if set)."""
    override = os.environ.get("ZHIBU_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return _DEFAULT_REPO_ROOT


def get_default_profile_path() -> Path:
    return get_zhibu_home() / "config" / "engineering_profile.yaml"


def get_models_config_path() -> Path:
    return get_zhibu_home() / "config" / "models.yaml"


def get_rules_path() -> Path:
    return get_zhibu_home() / "rules" / "common_rules.yaml"


def get_datasheet_dir() -> Path:
    return get_zhibu_home() / "knowledge_base" / "datasheets"


def get_oshw_index_path() -> Path:
    return get_zhibu_home() / "knowledge_base" / "oshw_cases" / "index.yaml"


def get_bridge_script_path(script_name: str) -> Path:
    return _PACKAGE_SRC_DIR / "bridge" / "scripts" / script_name
