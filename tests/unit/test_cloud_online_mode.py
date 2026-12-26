"""TDD tests for native JLCEDA Cloud (ONLINE mode) support across bridge, parser, executor, evaluator, and CLI."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from src.bridge.lceda_cli import EdaCliError, LcedaCli, SessionInfo
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_parse_project_ref_recognizes_cloud_epro_and_eprj3(tmp_path: Path) -> None:
    from src.bridge.lceda_cli import parse_project_ref, sanitize_cloud_project_slug

    c1 = parse_project_ref("cloud:73a8be19963e42658c709ccb2787ec63")
    assert c1.kind == "cloud"
    assert c1.cloud_uuid == "73a8be19963e42658c709ccb2787ec63"
    assert c1.path is None

    c2 = parse_project_ref("CLOUD:abc-123")
    assert c2.kind == "cloud"
    assert c2.cloud_uuid == "abc-123"

    epro = tmp_path / "demo.epro2"
    epro.write_bytes(b"PK\x03\x04")
    p_epro = parse_project_ref(epro)
    assert p_epro.kind == "epro"
    assert p_epro.path == epro.resolve()

    proj_dir = tmp_path / "my_board"
    proj_dir.mkdir()
    eprj3 = proj_dir / "my_board.eprj3"
    eprj3.write_text("{}", encoding="utf-8")
    p_eprj = parse_project_ref(proj_dir)
    assert p_eprj.kind == "eprj3"
    assert p_eprj.path == eprj3.resolve()

    slug = sanitize_cloud_project_slug("智布-Case5_MP1584 降压!")
    assert slug.isascii()
    assert all(ch.isalnum() or ch == "-" for ch in slug)
    assert len(slug) >= 4


def test_open_cloud_project_mounts_exports_backup_and_closes_session(tmp_path: Path) -> None:
    cli = LcedaCli(executable="lceda-pro")
    opened_paths: list[Any] = []
    closed_sids: list[tuple[str, bool]] = []
    invoked_codes: list[str] = []

    def fake_open(path=None, *, headless=True, timeout_sec=90.0):
        opened_paths.append((path, headless))
        return SessionInfo(session_id="cloud-s1", render_id="9", path=None, headless=headless)

    def fake_close(sid, *, destroy=True):
        closed_sids.append((sid, destroy))
        return {"sessionId": sid, "status": "closed"}

    def fake_invoke(sid, code, *, args=None, timeout_ms=60000):
        invoked_codes.append(code)
        if "openProject" in code:
            return {
                "uuid": "proj-uuid-1",
                "friendlyName": "智布-云端工程",
                "teamUuid": "team-personal",
            }
        if "getProjectFile" in code:
            return {
                "fileName": "backup.epro2",
                "b64": base64.b64encode(b"FAKE-EPRO2-ZIP").decode("ascii"),
            }
        raise AssertionError(f"Unexpected invoke_code: {code[:80]}")

    cli.open_session = fake_open  # type: ignore[method-assign]
    cli.close_session = fake_close  # type: ignore[method-assign]
    cli.invoke_code = fake_invoke  # type: ignore[method-assign]

    backup_epro2 = tmp_path / "out" / "backup.epro2"
    with cli.open_cloud_project(
        "proj-uuid-1",
        headless=True,
        keep_open=False,
        export_epro2_path=backup_epro2,
    ) as cs:
        assert cs.session.session_id == "cloud-s1"
        assert cs.project_uuid == "proj-uuid-1"
        assert cs.friendly_name == "智布-云端工程"

    assert opened_paths == [(None, True)]
    assert closed_sids == [("cloud-s1", True)]
    assert backup_epro2.read_bytes() == b"FAKE-EPRO2-ZIP"


def test_parse_eprj3_project_dispatches_cloud_uuid_to_open_cloud_project() -> None:
    from src.bridge.lceda_cli import CloudSession
    from src.parser.board_parser import parse_eprj3_project

    cli = LcedaCli(executable="lceda-pro")
    cli.get_version = lambda: "4.1.128"  # type: ignore[method-assign]
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]
    cloud_opened: list[str] = []

    @contextmanager
    def fake_open_cloud(uuid_str, *, headless=True, keep_open=False, export_epro2_path=None):
        cloud_opened.append(uuid_str)
        yield CloudSession(
            session=SessionInfo(session_id="cs-parse", render_id="1", path=None, headless=headless),
            project_uuid=uuid_str,
            friendly_name="CloudBoard",
            team_uuid="team-1",
            created_new=False,
        )

    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = lambda sid, script, **kw: {  # type: ignore[method-assign]
        "project": {"name": "CloudBoard", "uuid": "uuid-abc", "boardName": "Board1", "pcbUuid": "pcb-1"},
        "canvasOrigin": {"offsetX": 0, "offsetY": 0},
        "copperLayerCount": 2,
        "allLayers": [],
        "outlinePolylines": [{"id": "o1", "polygon": ["R", 0, 1000, 1000, 1000, 0, 0]}],
        "outlineLines": [],
        "components": [],
        "pads": [],
        "keepouts": [],
        "netClasses": [],
        "diffPairs": [],
        "equalLengthGroups": [],
        "schematics": [],
    }

    ctx = parse_eprj3_project("cloud:uuid-abc", cli=cli, headless=True)
    assert cloud_opened == ["uuid-abc"]
    assert ctx.project.project_path == "cloud:uuid-abc"
    assert ctx.project.project_uuid == "uuid-abc"
    assert ctx.eda_meta.run_mode == "ONLINE"


def test_executor_auto_target_builds_in_cloud_when_online_and_clones_cloud_sources(tmp_path: Path) -> None:
    from src.bridge.lceda_cli import CloudProjectInfo, CloudSession
    from src.engine.executor import LayoutEngineExecutor

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]
    events: list[tuple[str, Any]] = []

    def fake_clone(source_uuid, *, friendly_name, project_name=None, team_hint=None, folder_uuid=None, session_id=None):
        events.append(("clone", source_uuid, friendly_name))
        return CloudProjectInfo(
            uuid="cloned-cloud-uuid-99",
            friendly_name=friendly_name,
            team_uuid="team-personal",
        )

    @contextmanager
    def fake_open_cloud(uuid_str, *, headless=True, keep_open=False, export_epro2_path=None):
        events.append(("open_cloud", uuid_str, keep_open))
        yield CloudSession(
            session=SessionInfo(session_id="cs-build", render_id="2", path=None, headless=headless),
            project_uuid=uuid_str,
            friendly_name="zhibu-demo",
            team_uuid="team-personal",
            created_new=True,
        )
        if export_epro2_path is not None:
            p = Path(export_epro2_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"PK\x03\x04CLOUD-BACKUP")

    def fake_invoke_file(sid, script, *, args=None, timeout_ms=60000):
        events.append(("invoke", sid))
        return {
            "modifiedCount": len(ctx.components),
            "initialRatlines": 10,
            "routingInfo": {"backend": "lceda_builtin", "state": "completed"},
            "pourResults": [],
            "saved": True,
        }

    cli.clone_cloud_project = fake_clone  # type: ignore[method-assign]
    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = fake_invoke_file  # type: ignore[method-assign]

    executor = LayoutEngineExecutor(cli=cli, profile=profile)
    res = executor.execute(
        project_path="cloud:src-schematic-uuid-1",
        context=ctx,
        plan=plan,
        output_project_dir=tmp_path / "out_proj",
        save_target="auto",
        eda_project_name="智布-云端实测",
    )

    assert res.cloud_project_uuid == "cloned-cloud-uuid-99"
    assert res.cloud_project_name == "智布-云端实测"
    assert res.output_epro2_file is not None and res.output_epro2_file.is_file()
    assert res.saved is True
    assert ("clone", "src-schematic-uuid-1", "智布-云端实测") in events
    assert ("open_cloud", "cloned-cloud-uuid-99", False) in events


def test_executor_rejects_explicit_cloud_target_when_client_is_half_offline(tmp_path: Path) -> None:
    from src.engine.executor import LayoutEngineExecutor

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    src_dir = tmp_path / "local_board"
    src_dir.mkdir()
    eprj3 = src_dir / "local_board.eprj3"
    eprj3.write_text("{}", encoding="utf-8")

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "HALF_OFFLINE"  # type: ignore[method-assign]

    executor = LayoutEngineExecutor(cli=cli, profile=profile)
    with pytest.raises(EdaCliError) as exc_info:
        executor.execute(
            project_path=eprj3,
            context=ctx,
            plan=plan,
            output_project_dir=tmp_path / "out_proj",
            save_target="cloud",
        )
    assert exc_info.value.code == "CLOUD_REQUIRES_ONLINE_MODE"


def test_executor_blocks_eprj3_in_online_mode_to_prevent_bridge_downgrade(tmp_path: Path) -> None:
    """Calling `lceda-pro open --path <.eprj3>` silently downgrades JLCEDA Pro from ONLINE to HALF_OFFLINE.
    When in ONLINE mode, executor must reject `.eprj3` under auto/cloud target with an actionable error."""
    from src.engine.executor import LayoutEngineExecutor

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    src_dir = tmp_path / "local_board"
    src_dir.mkdir()
    eprj3 = src_dir / "local_board.eprj3"
    eprj3.write_text("{}", encoding="utf-8")

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]

    executor = LayoutEngineExecutor(cli=cli, profile=profile)
    with pytest.raises(EdaCliError) as exc_info:
        executor.execute(
            project_path=eprj3,
            context=ctx,
            plan=plan,
            output_project_dir=tmp_path / "out_proj",
            save_target="auto",
        )
    assert exc_info.value.code == "EPRJ3_IN_ONLINE_MODE"


def test_executor_builds_epro2_purely_in_online_cloud_without_opening_local_path(tmp_path: Path) -> None:
    from src.bridge.lceda_cli import CloudProjectInfo, CloudSession
    from src.engine.executor import LayoutEngineExecutor

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    epro2 = tmp_path / "demo_sch.epro2"
    epro2.write_bytes(b"PK\x03\x04SCH")

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]
    events: list[tuple[str, Any]] = []

    def forbid_local_open(*args, **kwargs):
        raise AssertionError("open_eprj3 MUST NOT be called in ONLINE mode!")

    def fake_import(path, *, friendly_name, project_name=None, description="", team_hint=None, folder_uuid=None, session_id=None):
        events.append(("import", Path(path).name, friendly_name))
        return CloudProjectInfo(uuid="new-cloud-uuid-55", friendly_name=friendly_name, team_uuid="team-personal")

    @contextmanager
    def fake_open_cloud(uuid_str, *, headless=True, keep_open=False, export_epro2_path=None):
        events.append(("open_cloud", uuid_str, headless, keep_open))
        yield CloudSession(
            session=SessionInfo(session_id="cs-epro2", render_id="4", path=None, headless=headless),
            project_uuid=uuid_str,
            friendly_name="智布-云端导入",
            team_uuid="team-personal",
            created_new=True,
        )
        if export_epro2_path is not None:
            p = Path(export_epro2_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"PK\x03\x04FINISHED")

    cli.open_eprj3 = forbid_local_open  # type: ignore[method-assign]
    cli.import_epro2_to_cloud = fake_import  # type: ignore[method-assign]
    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = lambda sid, script, **kw: {  # type: ignore[method-assign]
        "modifiedCount": len(ctx.components),
        "initialRatlines": 8,
        "routingInfo": {"backend": "lceda_builtin", "state": "completed"},
        "pourResults": [],
        "saved": True,
    }

    res = LayoutEngineExecutor(cli=cli, profile=profile).execute(
        project_path=epro2,
        context=ctx,
        plan=plan,
        output_project_dir=tmp_path / "out_proj",
        save_target="auto",
        eda_project_name="智布-云端导入",
    )
    assert res.cloud_project_uuid == "new-cloud-uuid-55"
    assert res.output_epro2_file is not None and res.output_epro2_file.is_file()
    assert ("import", "demo_sch.epro2", "智布-云端导入") in events


def test_wait_online_teams_js_verifies_is_online_mode_true() -> None:
    js = LcedaCli._wait_online_teams_js("Personal")
    assert "isOnlineMode" in js


def test_evaluator_verifies_cloud_project_in_brand_new_session(tmp_path: Path) -> None:
    from src.bridge.lceda_cli import CloudSession
    from src.evaluator.board_evaluator import FreshSessionEvaluator

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    telemetry = RunTelemetry(
        client="antigravity",
        provider="google",
        model="gemini",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=10.0,
        total_latency_sec=10.0,
        router_backend="lceda_builtin",
    )

    cli = LcedaCli(executable="lceda-pro")
    cli.get_version = lambda: "4.1.128"  # type: ignore[method-assign]
    reopened_uuids: list[str] = []

    @contextmanager
    def fake_open_cloud(uuid_str, *, headless=True, keep_open=False, export_epro2_path=None):
        reopened_uuids.append(uuid_str)
        yield CloudSession(
            session=SessionInfo(session_id="fresh-cloud-eval", render_id="3", path=None, headless=headless),
            project_uuid=uuid_str,
            friendly_name="EvaluatedCloud",
            team_uuid="team-personal",
            created_new=False,
        )

    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = lambda sid, script, **kw: {  # type: ignore[method-assign]
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "violations": []},
        "viaCount": 4,
        "vias": [],
        "lines": [],
        "pours": [],
        "netLengthsMil": {},
        "components": [],
        "silkscreens": [],
        "standalonePads": [],
    }

    ev = FreshSessionEvaluator(cli=cli)
    rep = ev.evaluate(
        eprj3_path="cloud:verified-cloud-uuid-77",
        run_id="cloud_eval_test",
        iteration=1,
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=telemetry,
        initial_ratlines=12,
        screenshot_out_path=None,
    )

    assert reopened_uuids == ["verified-cloud-uuid-77"]
    assert rep.verification_session.reopened_in_fresh_session is True
    assert rep.verification_session.eprj3_path == "cloud:verified-cloud-uuid-77"
    assert rep.verification_session.cloud_project_uuid == "verified-cloud-uuid-77"
    assert rep.metrics.drc_error_count == 0


def test_cli_parser_supports_cloud_target_flags_and_cloud_subcommands() -> None:
    from src.cli import _build_parser

    parser = _build_parser()

    ns_build = parser.parse_args(
        [
            "build",
            "--project", "cloud:abc123",
            "--context", "ctx.json",
            "--constraints", "c.json",
            "--plan", "p.json",
            "--out-dir", "out",
            "--save-target", "cloud",
            "--cloud-team", "Personal",
            "--cloud-folder", "folder-1",
            "--in-place",
        ]
    )
    assert ns_build.save_target == "cloud"
    assert ns_build.cloud_team == "Personal"
    assert ns_build.cloud_folder == "folder-1"
    assert ns_build.in_place is True

    ns_list = parser.parse_args(["cloud", "list", "--team", "Personal", "--json"])
    assert ns_list.command == "cloud"
    assert ns_list.cloud_action == "list"
    assert ns_list.team == "Personal"
    assert ns_list.as_json is True

    ns_imp = parser.parse_args(
        ["cloud", "import", "--file", "demo.epro2", "--name", "智布-演示板", "--team", "Personal", "--json"]
    )
    assert ns_imp.command == "cloud"
    assert ns_imp.cloud_action == "import"
    assert ns_imp.file == "demo.epro2"
    assert ns_imp.name == "智布-演示板"


def test_clone_cloud_project_falls_back_to_export_and_import_when_copy_project_returns_empty() -> None:
    cli = LcedaCli(executable="lceda-pro")
    captured: list[str] = []
    cli.invoke_code = lambda sid, code, **kw: (captured.append(code), {"uuid": "cloned-fb-1", "friendlyName": "智布-克隆", "teamUuid": "t1"})[1]  # type: ignore[method-assign]

    res = cli.clone_cloud_project("src-uuid-1", friendly_name="智布-克隆", session_id="s-1")
    assert res.uuid == "cloned-fb-1"
    assert len(captured) == 1
    assert "getProjectFileByProjectUuid" in captured[0]
    assert "importProjectByProjectFile" in captured[0]
