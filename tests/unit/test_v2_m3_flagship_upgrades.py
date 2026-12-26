"""TDD tests for V2-M3 flagship upgrades:
  1. Universal 2L & 4L+ exposed-pad (EP) opposite-layer NO_WIRES guard (kills SOIC-8EP / QFN-EP thermal-via DRC)
  2. Single-session cloud import/clone + lock-safe keep_open reopen + cloud active session detection
  3. DRC=0-gated JLCPCB manufacturing package exporter (`zhibu-layout export`)
  4. Self-contained interactive HTML DFM review scorecard (`eval_report.html`)
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from src.bridge.lceda_cli import CloudProjectInfo, CloudSession, EdaCliError, LcedaCli, SessionInfo
from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import PinInfo
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_two_layer_exposed_pad_power_ic_emits_opposite_layer_no_wires_guard() -> None:
    """Even on a 2-layer board (e.g. MP1584EN SOIC-8EP), GND exposed-pad ICs must emit
    an opposite-outer-layer NO_WIRES cutout so traces never collide with footprint thermal vias."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    u1 = next(c for c in ctx.components if c.designator == "U1")
    u1.category_hint = "POWER_IC"
    u1.pins.append(
        PinInfo(
            pad_number="9",
            net="GND",
            rel_x_mm=0.0,
            rel_y_mm=0.0,
            abs_x_mm=u1.current_pose.x_mm,
            abs_y_mm=u1.current_pose.y_mm,
            pad_width_mm=2.5,
            pad_height_mm=3.2,
        )
    )

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    pwr = compute_power_net_plans(ctx, plan, profile)
    bundle = build_v2_geometry_bundle(ctx, leg, plan, pwr, profile)

    ep_back_kos = [k for k in bundle.crystal_keepouts if k.name == "_ZP_EP_BACK_NOWIRES_U1"]
    assert len(ep_back_kos) == 1, f"Expected 2L opposite-layer EP NO_WIRES cutout, got {[k.name for k in bundle.crystal_keepouts]}"
    assert ep_back_kos[0].layer_id == 2
    assert ep_back_kos[0].rule_types == [5]


def test_open_cloud_project_supports_single_session_clone_and_import(tmp_path: Path) -> None:
    """Importing or cloning inside the same ONLINE session eliminates a full Electron cold-start (~5-8s)."""
    cli = LcedaCli(executable="lceda-pro")
    open_calls: list[tuple[Any, bool]] = []
    invoked: list[str] = []

    def fake_open(path=None, *, headless=True, timeout_sec=90.0):
        open_calls.append((path, headless))
        return SessionInfo(session_id="single-sess-1", render_id="2", path=None, headless=headless)

    def fake_invoke(sid, code, *, args=None, timeout_ms=60000):
        invoked.append(code)
        if "copyProject" in code:
            return {"uuid": "cloned-99", "friendlyName": "智布-单会话", "teamUuid": "team-1"}
        if "openProject" in code:
            return {"uuid": "cloned-99", "friendlyName": "智布-单会话", "teamUuid": "team-1"}
        raise AssertionError(f"Unexpected code: {code[:60]}")

    cli.open_session = fake_open  # type: ignore[method-assign]
    cli.close_session = lambda sid, destroy=True: {}  # type: ignore[method-assign]
    cli.invoke_code = fake_invoke  # type: ignore[method-assign]

    with cli.open_cloud_project(
        None,
        clone_from_uuid="src-1",
        friendly_name="智布-单会话",
        headless=False,
        keep_open=False,
    ) as cs:
        assert cs.project_uuid == "cloned-99"
        assert cs.created_new is True

    # Must have opened ONLY ONE Electron session for both clone + open!
    assert len(open_calls) == 1
    assert open_calls[0] == (None, False)


def test_get_active_user_project_reads_user_window_without_closing_it() -> None:
    cli = LcedaCli(executable="lceda-pro")
    cli.session_list = lambda: [  # type: ignore[method-assign]
        {
            "sessionId": "user-win-1",
            "status": "alive",
            "origin": "user",
            "headless": False,
            "path": None,
            "title": "嘉立创EDA(专业版)",
        }
    ]
    cli.invoke_code = lambda sid, code, **kw: {  # type: ignore[method-assign]
        "isOnlineMode": True,
        "uuid": "active-cloud-uuid-42",
        "friendlyName": "STM32电赛单片机开发板",
        "teamUuid": "team-personal",
        "boardName": "Board1",
        "pcbCount": 1,
        "schematicCount": 1,
    }
    closed: list[str] = []
    cli.close_session = lambda sid, destroy=True: closed.append(sid) or {}  # type: ignore[method-assign]

    active = cli.get_active_user_project()
    assert active is not None
    assert active["ref"] == "cloud:active-cloud-uuid-42"
    assert active["friendly_name"] == "STM32电赛单片机开发板"
    assert active["is_online_mode"] is True
    assert closed == [], "MUST NEVER close or disturb origin=user window!"


def test_cloud_build_releases_lock_before_eval_then_reopens_visible_when_keep_open(tmp_path: Path) -> None:
    """In Cloud mode with --visible --keep-open, build session must close to release JLCEDA Cloud's
    document lock BEFORE FreshSessionEvaluator runs, then reopen visibly AFTER verification passes."""
    from src.cli import run_build
    from src.evaluator.board_evaluator import build_eval_report_from_raw

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    ctx_path = tmp_path / "board_context.json"
    cst_path = tmp_path / "layout_constraints.json"
    plan_path = tmp_path / "layout_plan.json"
    ctx_path.write_text(ctx.model_dump_json(indent=2), encoding="utf-8")
    cst_path.write_text(constraints.model_dump_json(indent=2), encoding="utf-8")
    plan_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")

    timeline: list[str] = []
    cli = LcedaCli(executable="lceda-pro")
    cli.get_version = lambda: "4.1.128"  # type: ignore[method-assign]
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]

    @contextmanager
    def fake_open_cloud(
        project_uuid=None,
        *,
        headless=True,
        keep_open=False,
        export_epro2_path=None,
        clone_from_uuid=None,
        import_epro2_path=None,
        friendly_name=None,
        project_name=None,
        description="",
        team_hint=None,
        folder_uuid=None,
    ):
        tag = "build" if clone_from_uuid else ("reopen_visible" if keep_open else "eval")
        timeline.append(f"enter:{tag}:keep_open={keep_open}:headless={headless}")
        yield CloudSession(
            session=SessionInfo(session_id=f"s-{tag}", render_id="1", path=None, headless=headless),
            project_uuid=project_uuid or "cloud-new-88",
            friendly_name=friendly_name or "TestCloud",
            team_uuid="team-1",
            created_new=bool(clone_from_uuid),
        )
        if export_epro2_path is not None:
            p = Path(export_epro2_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"PK\x03\x04BACKUP")
        timeline.append(f"exit:{tag}:closed={not keep_open}")

    def fake_invoke_file(sid, script, *, args=None, timeout_ms=60000):
        name = Path(script).name
        timeline.append(f"invoke:{name}")
        if name == "apply_layout_and_route.js":
            return {
                "modifiedCount": len(ctx.components),
                "initialRatlines": 8,
                "routingInfo": {"backend": "lceda_builtin", "state": "completed"},
                "pourResults": [],
                "stageTimingsMs": {"setup_place_rules_ratlines": 1200, "stage2_routing": 2400, "save": 800, "totalScriptMs": 4400},
                "saved": True,
            }
        if name == "evaluate_board.js":
            return {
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
        raise AssertionError(f"Unexpected script: {name}")

    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = fake_invoke_file  # type: ignore[method-assign]
    cli.invoke_code = lambda sid, code, **kw: {"opened": True}  # type: ignore[method-assign]

    res = run_build(
        project_path="cloud:src-uuid-1",
        context_path=ctx_path,
        constraints_path=cst_path,
        plan_path=plan_path,
        out_dir=tmp_path / "out_run",
        headless=False,
        keep_open=True,
        cli=cli,
    )

    assert res["ok"] is True
    # Build MUST exit & close BEFORE eval starts, and visible reopen happens AFTER eval!
    exit_build_idx = timeline.index("exit:build:closed=True")
    enter_eval_idx = timeline.index("enter:eval:keep_open=False:headless=True")
    reopen_idx = timeline.index("enter:reopen_visible:keep_open=True:headless=False")
    assert exit_build_idx < enter_eval_idx < reopen_idx

    # Self-contained HTML review scorecard must also be generated!
    html_path = Path(res["artifacts"]["eval_report_html"])
    assert html_path.is_file()
    html_text = html_path.read_text(encoding="utf-8")
    assert "智布 Layout" in html_text
    assert "cloud:cloud-new-88" in html_text
    assert "stage2_routing" in html_text


def test_export_manufacturing_blocks_when_drc_fails_and_exports_when_drc_zero(tmp_path: Path) -> None:
    from src.cli import run_export_manufacturing

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]
    cli.get_version = lambda: "4.1.128"  # type: ignore[method-assign]

    @contextmanager
    def fake_open_cloud(uuid_str, **kw):
        yield CloudSession(
            session=SessionInfo(session_id="exp-s1", render_id="1", path=None, headless=True),
            project_uuid=uuid_str,
            friendly_name="TestBoard",
            team_uuid="team-1",
            created_new=False,
        )

    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]

    # 1. Fail gate: DRC > 0 must block manufacturing export by default!
    cli.invoke_file = lambda sid, script, **kw: {  # type: ignore[method-assign]
        "projectName": "TestBoard",
        "boardName": "Board1",
        "drc": {"state": "failed", "totalCount": 3},
        "unroutedRatlines": 0,
        "files": {},
        "orderUrls": {},
    }
    res_fail = run_export_manufacturing(
        project_path="cloud:bad-board-1",
        out_dir=tmp_path / "mfg_blocked",
        cli=cli,
    )
    assert res_fail["ok"] is False
    assert res_fail["exit_code"] == 3
    assert res_fail["drc_error_count"] == 3

    # 2. Pass gate: DRC == 0 & unrouted == 0 writes Gerber, BOM, CPL, STEP, iBOM, PDF + manifest!
    cli.invoke_file = lambda sid, script, **kw: {  # type: ignore[method-assign]
        "projectName": "TestBoard",
        "boardName": "Board1",
        "drc": {"state": "passed", "totalCount": 0},
        "unroutedRatlines": 0,
        "files": {
            "gerber": {"fileName": "Gerber_TestBoard.zip", "b64": base64.b64encode(b"PK\x03\x04GERBER").decode("ascii")},
            "bom": {"fileName": "BOM_TestBoard.csv", "b64": base64.b64encode("Designator\tValue\nR1\t10k\n".encode("utf-16")).decode("ascii")},
            "cpl": {"fileName": "PickAndPlace_TestBoard.csv", "b64": base64.b64encode(b"Designator,X,Y\nR1,10,20\n").decode("ascii")},
            "step": {"fileName": "Model3D_TestBoard.step", "b64": base64.b64encode(b"ISO-10303-21;").decode("ascii")},
            "ibom": {"fileName": "iBOM_TestBoard.html", "b64": base64.b64encode(b"<html>iBOM</html>").decode("ascii")},
            "pdf": {"fileName": "Assembly_TestBoard.pdf", "b64": base64.b64encode(b"%PDF-1.4").decode("ascii")},
        },
        "orderUrls": {
            "pcbOrderUrl": "https://www.jlc.com/order/pcb",
            "smtOrderUrl": "https://www.jlc.com/order/smt",
        },
    }
    res_ok = run_export_manufacturing(
        project_path="cloud:good-board-1",
        out_dir=tmp_path / "mfg_ok",
        cli=cli,
    )
    assert res_ok["ok"] is True
    assert res_ok["exit_code"] == 0
    assert Path(res_ok["artifacts"]["gerber"]).is_file()
    assert Path(res_ok["artifacts"]["bom"]).is_file()
    assert Path(res_ok["artifacts"]["bom_utf8"]).is_file()
    assert "R1" in Path(res_ok["artifacts"]["bom_utf8"]).read_text(encoding="utf-8")
    assert Path(res_ok["artifacts"]["cpl"]).is_file()
    assert Path(res_ok["artifacts"]["step"]).is_file()
    assert Path(res_ok["artifacts"]["ibom"]).is_file()
    assert Path(res_ok["artifacts"]["pdf"]).is_file()
    assert Path(res_ok["artifacts"]["manifest"]).is_file()


def test_cli_parser_supports_cloud_active_and_export_subcommands() -> None:
    from src.cli import _build_parser

    parser = _build_parser()
    ns_act = parser.parse_args(["cloud", "active", "--json"])
    assert ns_act.command == "cloud"
    assert ns_act.cloud_action == "active"
    assert ns_act.as_json is True

    ns_exp = parser.parse_args(
        ["export", "--project", "cloud:abc123", "--out-dir", "mfg", "--no-3d", "--allow-drc-errors", "--json"]
    )
    assert ns_exp.command == "export"
    assert ns_exp.project == "cloud:abc123"
    assert ns_exp.out_dir == "mfg"
    assert ns_exp.include_3d is False
    assert ns_exp.allow_drc_errors is True
    assert ns_exp.as_json is True


def test_export_manufacturing_reassembles_chunked_large_3d_step_files(tmp_path: Path) -> None:
    """Large 3D STEP models (> 8MB IPC cap) must transfer via multi-chunk reads without RESULT_TOO_LARGE."""
    from src.cli import run_export_manufacturing

    cli = LcedaCli(executable="lceda-pro")
    cli.mode_query = lambda: "ONLINE"  # type: ignore[method-assign]
    cli.get_version = lambda: "4.1.128"  # type: ignore[method-assign]

    @contextmanager
    def fake_open_cloud(uuid_str, **kw):
        yield CloudSession(
            session=SessionInfo(session_id="exp-chunk", render_id="1", path=None, headless=True),
            project_uuid=uuid_str,
            friendly_name="ChunkBoard",
            team_uuid="team-1",
            created_new=False,
        )

    step_payload = b"ISO-10303-21;HEADER;/*BIG_STEP_MODEL*/ENDSEC;DATA;ENDSEC;END-ISO-10303-21;"
    step_b64 = base64.b64encode(step_payload).decode("ascii")
    mid = len(step_b64) // 2
    chunks = [step_b64[:mid], step_b64[mid:]]
    chunk_calls: list[tuple[str, int]] = []

    def fake_invoke(sid, script, *, args=None, timeout_ms=60000):
        act = (args or {}).get("action", "run")
        if act == "run":
            return {
                "projectName": "ChunkBoard",
                "boardName": "Board1",
                "drc": {"state": "passed", "totalCount": 0},
                "unroutedRatlines": 0,
                "files": {
                    "gerber": {"fileName": "Gerber_ChunkBoard.zip", "b64": base64.b64encode(b"PK\x03\x04G").decode("ascii")},
                    "step": {"fileName": "Model3D_ChunkBoard.step", "totalChunks": 2, "chunked": True},
                },
                "orderUrls": {},
            }
        if act == "read_chunk":
            key = args["key"]
            idx = int(args["chunkIndex"])
            chunk_calls.append((key, idx))
            return {"key": key, "chunkIndex": idx, "chunk": chunks[idx]}
        raise AssertionError(f"Unexpected action: {act}")

    cli.open_cloud_project = fake_open_cloud  # type: ignore[method-assign]
    cli.invoke_file = fake_invoke  # type: ignore[method-assign]

    res = run_export_manufacturing(project_path="cloud:chunk-1", out_dir=tmp_path / "mfg_chunk", cli=cli)
    assert res["ok"] is True
    assert chunk_calls == [("step", 0), ("step", 1)]
    assert Path(res["artifacts"]["step"]).read_bytes() == step_payload


def test_import_epro2_to_cloud_js_retries_with_timestamp_suffix_on_name_collision(tmp_path: Path) -> None:
    epro = tmp_path / "demo.epro2"
    epro.write_bytes(b"PK\x03\x04DEMO")

    cli = LcedaCli(executable="lceda-pro")
    captured: list[str] = []
    cli.invoke_code = lambda sid, code, **kw: (captured.append(code), {"uuid": "u1", "friendlyName": "demo-123456", "teamUuid": "t1"})[1]  # type: ignore[method-assign]

    info = cli.import_epro2_to_cloud(epro, friendly_name="demo", session_id="s-1")
    assert info.uuid == "u1"
    assert len(captured) == 1
    assert "fallbackFriendly" in captured[0]

