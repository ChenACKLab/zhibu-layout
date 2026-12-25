"""Unit tests for CWD-independent asset paths and dual-edition EDA CLI detection."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_paths_resolve_from_arbitrary_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.paths import (
        get_bridge_script_path,
        get_datasheet_dir,
        get_default_profile_path,
        get_models_config_path,
        get_oshw_index_path,
        get_rules_path,
        get_zhibu_home,
    )

    monkeypatch.delenv("ZHIBU_HOME", raising=False)
    monkeypatch.chdir(tmp_path)

    home = get_zhibu_home()
    assert (home / "config" / "engineering_profile.yaml").is_file()
    assert get_default_profile_path().is_file()
    assert get_models_config_path().is_file()
    assert get_rules_path().is_file()
    assert get_datasheet_dir().is_dir()
    assert get_oshw_index_path().is_file()
    assert get_bridge_script_path("apply_layout_and_route.js").is_file()
    assert get_bridge_script_path("parse_board.js").is_file()
    assert get_bridge_script_path("evaluate_board.js").is_file()


def test_zhibu_home_env_override_takes_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.paths import get_default_profile_path, get_zhibu_home

    custom_home = tmp_path / "custom_zhibu"
    (custom_home / "config").mkdir(parents=True)
    custom_profile = custom_home / "config" / "engineering_profile.yaml"
    custom_profile.write_text("schema_version: '1.0'\nprofile_name: custom\n", encoding="utf-8")

    monkeypatch.setenv("ZHIBU_HOME", str(custom_home))
    assert get_zhibu_home() == custom_home.resolve()
    assert get_default_profile_path() == custom_profile.resolve()


def test_parse_version_tuple_extracts_semver_and_handles_invalid() -> None:
    from src.bridge.lceda_cli import parse_version_tuple

    assert parse_version_tuple("4.1.128.eafc08c8") == (4, 1, 128)
    assert parse_version_tuple("JLCEDA Pro 4.1.70") == (4, 1, 70)
    assert parse_version_tuple("unknown") is None
    assert parse_version_tuple("") is None


def test_detect_eda_executable_prefers_env_then_path_then_known_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.bridge.lceda_cli import detect_eda_executable

    fake_overseas = tmp_path / "easyeda-pro.exe"
    fake_overseas.write_text("", encoding="utf-8")
    fake_mainland = tmp_path / "lceda-pro.exe"
    fake_mainland.write_text("", encoding="utf-8")

    # 1. Explicit env var EASYEDA_PRO_BIN works even when LCEDA_PRO_BIN is unset
    monkeypatch.delenv("LCEDA_PRO_BIN", raising=False)
    monkeypatch.setenv("EASYEDA_PRO_BIN", str(fake_overseas))
    res_env = detect_eda_executable()
    assert res_env.found is True
    assert res_env.distribution == "easyeda-pro"
    assert res_env.edition == "international"
    assert Path(res_env.executable) == fake_overseas

    # 2. PATH fallback discovers easyeda-pro when lceda-pro is absent
    monkeypatch.delenv("EASYEDA_PRO_BIN", raising=False)
    monkeypatch.setattr(
        "src.bridge.lceda_cli.shutil.which",
        lambda name: str(fake_overseas) if name == "easyeda-pro" else None,
    )
    res_path = detect_eda_executable(candidate_paths=[])
    assert res_path.found is True
    assert res_path.distribution == "easyeda-pro"
    assert res_path.on_path is True

    # 3. Default install location fallback discovers lceda-pro when not on PATH
    monkeypatch.setattr("src.bridge.lceda_cli.shutil.which", lambda name: None)
    res_disk = detect_eda_executable(candidate_paths=[fake_mainland])
    assert res_disk.found is True
    assert res_disk.distribution == "lceda-pro"
    assert res_disk.edition == "mainland"
    assert res_disk.on_path is False

    # 4. Missing everywhere returns found=False without crashing
    res_missing = detect_eda_executable(candidate_paths=[tmp_path / "nope.exe"])
    assert res_missing.found is False
    assert res_missing.executable is None
