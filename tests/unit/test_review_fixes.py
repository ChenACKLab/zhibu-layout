"""TDD regression tests for Whole-Branch Review Important findings (V2-M2a)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.bridge.lceda_cli import EdaDetectionResult
from src.engine.executor import EngineExecutionResult
from src.engine.legalizer import LegalizedLayout, LegalizerDiagnostics
from src.evaluator import build_eval_report_from_raw
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import ComponentInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_validate_plan_handles_utf8_bom_and_non_utf8_files_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Important #1: PowerShell 5.1 UTF-8 BOM JSON must pass; non-UTF-8/binary file must exit 2 cleanly (no traceback)."""
    from src.cli import main

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    good_plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    ctx_file = tmp_path / "board_context.json"
    cst_file = tmp_path / "layout_constraints.json"
    # Write context, constraints, and plan WITH UTF-8 BOM (PowerShell 5.1 default for -Encoding UTF8)
    ctx_file.write_bytes(b"\xef\xbb\xbf" + ctx.model_dump_json(indent=2).encode("utf-8"))
    cst_file.write_bytes(b"\xef\xbb\xbf" + constraints.model_dump_json(indent=2).encode("utf-8"))
    bom_plan = tmp_path / "bom_plan.json"
    bom_plan.write_bytes(b"\xef\xbb\xbf" + good_plan.model_dump_json(indent=2).encode("utf-8"))

    rc_bom = main(
        ["validate-plan", "--context", str(ctx_file), "--constraints", str(cst_file), "--plan", str(bom_plan), "--json"]
    )
    assert rc_bom == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Non-UTF-8 binary/GBK bytes must return exit 2 + valid JSON, never crash with UnicodeDecodeError
    bad_encoding_plan = tmp_path / "gbk_plan.json"
    bad_encoding_plan.write_bytes(b"\xff\xfe\x80\x81invalid_encoding")
    rc_bad = main(
        [
            "validate-plan",
            "--context",
            str(ctx_file),
            "--constraints",
            str(cst_file),
            "--plan",
            str(bad_encoding_plan),
            "--json",
        ]
    )
    assert rc_bad == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["schema_errors"]


def test_build_and_profile_init_handle_same_source_and_destination_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Important #2: build with --plan <out_dir>/layout_plan.json and profile --profile X --init X must not raise SameFileError."""
    from src.cli import main

    # 1. profile --profile X --init X
    prof_file = tmp_path / "engineering_profile.yaml"
    assert main(["profile", "--init", str(prof_file)]) == 0
    capsys.readouterr()
    assert main(["profile", "--profile", str(prof_file), "--init", str(prof_file)]) == 0
    capsys.readouterr()

    # 2. build when plan_path IS out_dir/layout_plan.json (and UTF-8 BOM encoded!)
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    good_plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    out_dir = tmp_path / "iter_1"
    out_dir.mkdir()
    proj_file = tmp_path / "demo.eprj3"
    proj_file.write_text("{}", encoding="utf-8")
    ctx_file = tmp_path / "board_context.json"
    cst_file = tmp_path / "layout_constraints.json"
    plan_file = out_dir / "layout_plan.json"
    ctx_file.write_bytes(b"\xef\xbb\xbf" + ctx.model_dump_json(indent=2).encode("utf-8"))
    cst_file.write_bytes(b"\xef\xbb\xbf" + constraints.model_dump_json(indent=2).encode("utf-8"))
    plan_file.write_bytes(b"\xef\xbb\xbf" + good_plan.model_dump_json(indent=2).encode("utf-8"))

    class _FakeExecutor:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def execute(self, *, output_project_dir: Path, **kwargs: Any) -> EngineExecutionResult:
            od = Path(output_project_dir)
            od.mkdir(parents=True, exist_ok=True)
            ep = od / "demo.eprj3"
            ep.write_text("{}", encoding="utf-8")
            return EngineExecutionResult(
                output_project_dir=od,
                output_eprj3_file=ep,
                legalized=LegalizedLayout(placements={}, diagnostics=LegalizerDiagnostics(), board_outline_mm=[]),
                modified_count=1,
                initial_ratlines=1,
                router_backend="lceda_builtin",
                routing_state="completed",
                pour_results=[],
                saved=True,
                engine_latency_sec=1.0,
                warnings=[],
                power_plans=[],
                v2_stats={},
            )

    class _FakeEvaluator:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def evaluate(self, *, eprj3_path: Path, run_id: str, iteration: int, context: Any, constraints: Any, plan: Any, telemetry: RunTelemetry, initial_ratlines: int, screenshot_out_path: Path | None = None, **kwargs: Any):
            return build_eval_report_from_raw(
                {"copperLayerCount": 2, "ratlineTotal": 0, "ratlines": [], "drc": {"state": "passed", "totalCount": 0, "violations": []}, "viaCount": 1, "netLengthsMil": {}, "components": []},
                run_id=run_id,
                iteration=iteration,
                eprj3_path=eprj3_path,
                session_id="s1",
                cli_version="4.1.128",
                context=context,
                constraints=constraints,
                plan=plan,
                telemetry=telemetry,
                initial_ratlines=initial_ratlines,
                screenshot_path=screenshot_out_path,
            )

    class _FakeCli:
        detection = EdaDetectionResult(True, "lceda-pro", "lceda-pro", "mainland", "JLCEDA Pro", True, "path")

    monkeypatch.setattr("src.cli.LayoutEngineExecutor", _FakeExecutor)
    monkeypatch.setattr("src.cli.FreshSessionEvaluator", _FakeEvaluator)
    monkeypatch.setattr("src.cli.LcedaCli", _FakeCli)

    rc = main(
        [
            "build",
            "--project",
            str(proj_file),
            "--context",
            str(ctx_file),
            "--constraints",
            str(cst_file),
            "--plan",
            str(plan_file),
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_render_prepare_summary_truncates_large_passive_boards_with_real_categories(tmp_path: Path) -> None:
    """Important #4: Boards with >60 components must summarize PASSIVE/OTHER parts instead of dead 'PASSIVE_OTHER'."""
    from src.cli import render_prepare_summary

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    for idx in range(10, 80):
        ctx.components.append(
            ComponentInfo(
                primitive_id=f"r_extra_{idx}",
                designator=f"R{idx}",
                name="10k",
                value="10k",
                footprint="R0603",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=10.0, y_mm=10.0, rotation_deg=0.0),
                body_size_mm=SizeMm(width=1.8, height=1.0),
                pins=[],
                category_hint="PASSIVE",
            )
        )
    constraints = KnowledgeRetriever().retrieve(ctx)
    md, _ = render_prepare_summary(ctx, constraints, EngineeringProfile(), tmp_path)
    assert "Additional " in md
    assert "R79" in md
    # Component table rows in Section 3 should stay capped at 60 rather than dumping all 70+ passives
    sec3 = md.split("## 3.", 1)[1].split("## 4.", 1)[0]
    table_rows = [ln for ln in sec3.splitlines() if ln.startswith("| `")]
    assert len(table_rows) <= 60


def test_run_agent_normalize_provider_accepts_extended_providers() -> None:
    """Important #5: Legacy run_agent.py LLM path must preserve anthropic/qwen/minimax/other instead of mapping to google."""
    from run_agent import _normalize_provider

    assert _normalize_provider("anthropic") == "anthropic"
    assert _normalize_provider("qwen") == "qwen"
    assert _normalize_provider("minimax") == "minimax"
    assert _normalize_provider("unknown_vendor") == "other"
