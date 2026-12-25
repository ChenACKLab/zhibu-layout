"""Unit tests for atomic CLI subcommands (doctor, profile, prepare, validate-plan, build) and run_agent dispatch."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from src.bridge.lceda_cli import EdaDetectionResult
from src.engine.executor import EngineExecutionResult
from src.engine.legalizer import LegalizedLayout, LegalizerDiagnostics
from src.evaluator import build_eval_report_from_raw
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.engineering_profile import EngineeringProfile, load_engineering_profile
from src.schemas.eval_report import RunTelemetry
from tests.unit.test_knowledge_funnel import _make_sample_context


@dataclass
class _FakeCli:
    detection: EdaDetectionResult
    version: str = "4.1.128.eafc08c8"
    doctor_val: dict[str, Any] | None = None
    mode_val: str = "ONLINE"
    doctor_exc: Exception | None = None

    def get_version(self) -> str:
        return self.version

    def doctor(self) -> dict[str, Any]:
        if self.doctor_exc:
            raise self.doctor_exc
        return dict(self.doctor_val or {"connected": False, "bridgeVersion": None, "versionMatch": None})

    def mode_query(self) -> str:
        return self.mode_val


def test_doctor_exit_codes_for_cold_start_mismatch_and_old_version() -> None:
    from src.cli import run_doctor

    found_det = EdaDetectionResult(
        found=True,
        executable="C:/Program Files/lceda-pro/lceda-pro.exe",
        distribution="lceda-pro",
        edition="mainland",
        product="JLCEDA Pro",
        on_path=True,
        source="path",
    )

    # 1. Cold start (connected=False) -> exit 0 with warning
    r_cold = run_doctor(
        cli=_FakeCli(
            detection=found_det,
            version="4.1.128.eafc08c8",
            doctor_val={"connected": False, "bridgeVersion": None, "versionMatch": None},
            mode_val="ONLINE",
        )  # type: ignore[arg-type]
    )
    assert r_cold["exit_code"] == 0
    assert r_cold["ready"] is True
    assert any("connected" in w.lower() or "冷启动" in w or "headless" in w.lower() for w in r_cold["warnings"])

    # 2. OFFLINE mode -> exit 0 with warning
    r_off = run_doctor(
        cli=_FakeCli(
            detection=found_det,
            version="4.1.128.eafc08c8",
            doctor_val={"connected": True, "bridgeVersion": "4.1.128", "versionMatch": True},
            mode_val="OFFLINE",
        )  # type: ignore[arg-type]
    )
    assert r_off["exit_code"] == 0
    assert r_off["ready"] is True
    assert any("offline" in w.lower() for w in r_off["warnings"])

    # 3. Connected bridge version mismatch -> exit 1
    r_mis = run_doctor(
        cli=_FakeCli(
            detection=found_det,
            version="4.1.128.eafc08c8",
            doctor_val={"connected": True, "bridgeVersion": "4.1.100", "versionMatch": False},
            mode_val="ONLINE",
        )  # type: ignore[arg-type]
    )
    assert r_mis["exit_code"] == 1
    assert r_mis["ready"] is False

    # 4. Outdated version (< 4.1.70) -> exit 1
    r_old = run_doctor(
        cli=_FakeCli(
            detection=found_det,
            version="4.1.50.0000",
            doctor_val={"connected": False},
            mode_val="ONLINE",
        )  # type: ignore[arg-type]
    )
    assert r_old["exit_code"] == 1
    assert r_old["ready"] is False

    # 5. Missing executable -> exit 1
    missing_det = EdaDetectionResult(
        found=False,
        executable=None,
        distribution=None,
        edition=None,
        product=None,
        on_path=False,
        source="missing",
    )
    r_miss = run_doctor(cli=_FakeCli(detection=missing_det))  # type: ignore[arg-type]
    assert r_miss["exit_code"] == 1
    assert r_miss["ready"] is False


def test_cli_profile_and_validate_from_external_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli import main

    monkeypatch.chdir(tmp_path)

    rc = main(["profile", "--show", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert Path(out["profile_path"]).is_file()
    assert out["profile"]["electrical"]["copper_thickness_oz"] == 1.0
    assert out["profile"]["routing_and_vias"]["power_routing_order"] == "after_signals"

    dest = tmp_path / "custom_profile.yaml"
    rc2 = main(["profile", "--init", str(dest)])
    assert rc2 == 0
    assert dest.is_file()
    loaded = load_engineering_profile(dest)
    assert loaded.profile_name == "standard_jlcpcb_1oz"


def test_render_prepare_summary_is_compact_and_highlights_l3_and_p0_p1(tmp_path: Path) -> None:
    from src.cli import render_prepare_summary

    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    profile = EngineeringProfile()

    md, payload = render_prepare_summary(ctx, constraints, profile, tmp_path)
    assert len(md) < 10000
    assert "U99" in md
    assert "L3_FALLBACK" in md
    assert "validate-plan" in md
    for c in constraints.constraints:
        if c.priority in {"P0", "P1"}:
            assert c.constraint_id in md
    assert payload["needs_human_review_count"] >= 1
    assert payload["required_constraint_ids"]


def test_validate_plan_cli_reports_schema_and_semantic_errors_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli import main

    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    good_plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    ctx_file = tmp_path / "board_context.json"
    cst_file = tmp_path / "layout_constraints.json"
    ctx_file.write_text(ctx.model_dump_json(indent=2), encoding="utf-8")
    cst_file.write_text(constraints.model_dump_json(indent=2), encoding="utf-8")

    # 1. Valid plan -> exit 0
    good_file = tmp_path / "good_plan.json"
    good_file.write_text(good_plan.model_dump_json(indent=2), encoding="utf-8")
    rc = main(["validate-plan", "--context", str(ctx_file), "--constraints", str(cst_file), "--plan", str(good_file), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["schema_errors"] == []
    assert data["semantic_errors"] == []

    # 2. Malformed JSON -> exit 2 (clean JSON error, no traceback)
    broken_file = tmp_path / "broken.json"
    broken_file.write_text("{not valid json", encoding="utf-8")
    rc_broken = main(["validate-plan", "--context", str(ctx_file), "--constraints", str(cst_file), "--plan", str(broken_file), "--json"])
    assert rc_broken == 2
    data_broken = json.loads(capsys.readouterr().out)
    assert data_broken["ok"] is False
    assert data_broken["schema_errors"]

    # 3. Illegal x_mm coordinate -> exit 2
    coord_dict = good_plan.model_dump(mode="json")
    coord_dict["zones"][0]["x_mm"] = 12.3
    coord_file = tmp_path / "coord.json"
    coord_file.write_text(json.dumps(coord_dict), encoding="utf-8")
    rc_coord = main(["validate-plan", "--context", str(ctx_file), "--constraints", str(cst_file), "--plan", str(coord_file), "--json"])
    assert rc_coord == 2
    data_coord = json.loads(capsys.readouterr().out)
    assert any("x_mm" in e for e in data_coord["schema_errors"])

    # 4. Hallucinated designator -> exit 2
    bad_des = good_plan.model_dump(mode="json")
    bad_des["zones"][0]["designators"].append("U999")
    bad_des_file = tmp_path / "bad_des.json"
    bad_des_file.write_text(json.dumps(bad_des), encoding="utf-8")
    rc_sem = main(["validate-plan", "--context", str(ctx_file), "--constraints", str(cst_file), "--plan", str(bad_des_file), "--json"])
    assert rc_sem == 2
    data_sem = json.loads(capsys.readouterr().out)
    assert any("U999" in e for e in data_sem["semantic_errors"])


def test_build_cli_rejects_invalid_plan_and_supports_fail_on_eval_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.cli import main

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    good_plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    proj_file = tmp_path / "demo.eprj3"
    proj_file.write_text("{}", encoding="utf-8")
    ctx_file = tmp_path / "board_context.json"
    cst_file = tmp_path / "layout_constraints.json"
    plan_file = tmp_path / "plan.json"
    ctx_file.write_text(ctx.model_dump_json(indent=2), encoding="utf-8")
    cst_file.write_text(constraints.model_dump_json(indent=2), encoding="utf-8")

    # 1. Invalid plan fails fast with exit 2 without invoking EDA
    bad_plan_dict = good_plan.model_dump(mode="json")
    bad_plan_dict["zones"][0]["x_mm"] = 5.0
    plan_file.write_text(json.dumps(bad_plan_dict), encoding="utf-8")
    rc_bad = main([
        "build",
        "--project", str(proj_file),
        "--context", str(ctx_file),
        "--constraints", str(cst_file),
        "--plan", str(plan_file),
        "--out-dir", str(tmp_path / "out_bad"),
        "--json",
    ])
    assert rc_bad == 2
    capsys.readouterr()

    # 2. Valid plan with failing DRC eval -> exit 0 default, exit 3 with --fail-on-eval-fail
    plan_file.write_text(good_plan.model_dump_json(indent=2), encoding="utf-8")

    class _FakeExecutor:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def execute(self, *, output_project_dir: Path, **kwargs: Any) -> EngineExecutionResult:
            out_dir = Path(output_project_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            eprj = out_dir / "demo.eprj3"
            eprj.write_text("{}", encoding="utf-8")
            return EngineExecutionResult(
                output_project_dir=out_dir,
                output_eprj3_file=eprj,
                legalized=LegalizedLayout(placements={}, diagnostics=LegalizerDiagnostics(), board_outline_mm=[]),
                modified_count=4,
                initial_ratlines=12,
                router_backend="lceda_builtin",
                routing_state="completed",
                pour_results=[],
                saved=True,
                engine_latency_sec=11.5,
                warnings=[],
                power_plans=[],
                v2_stats={"profile": "standard_jlcpcb_1oz"},
            )

    class _FakeEvaluator:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def evaluate(self, *, eprj3_path: Path, run_id: str, iteration: int, context: Any, constraints: Any, plan: Any, telemetry: RunTelemetry, initial_ratlines: int, screenshot_out_path: Path | None = None, **kwargs: Any):
            if screenshot_out_path:
                screenshot_out_path.write_bytes(b"PNG")
            raw_fail = {
                "copperLayerCount": 2,
                "ratlineTotal": 1,
                "ratlines": [{"net": "3V3"}],
                "drc": {
                    "state": "failed",
                    "totalCount": 1,
                    "violations": [{"ruleName": "Clearance", "errorType": "Track to Pad", "position": {"x": 0, "y": 0}, "obj1": "t1", "obj2": "p1"}],
                },
                "viaCount": 5,
                "netLengthsMil": {"3V3": 100.0},
                "components": [],
            }
            return build_eval_report_from_raw(
                raw_fail,
                run_id=run_id,
                iteration=iteration,
                eprj3_path=eprj3_path,
                session_id="sess-test",
                cli_version="4.1.128",
                context=context,
                constraints=constraints,
                plan=plan,
                telemetry=telemetry,
                initial_ratlines=initial_ratlines,
                screenshot_path=screenshot_out_path,
            )

    monkeypatch.setattr("src.cli.LayoutEngineExecutor", _FakeExecutor)
    monkeypatch.setattr("src.cli.FreshSessionEvaluator", _FakeEvaluator)
    monkeypatch.setattr("src.cli.LcedaCli", lambda: _FakeCli(detection=EdaDetectionResult(True, "lceda-pro", "lceda-pro", "mainland", "JLCEDA Pro", True, "path")))

    csv_path = tmp_path / "bench.csv"
    out_dir = tmp_path / "run_iter1"
    rc_ok = main([
        "build",
        "--project", str(proj_file),
        "--context", str(ctx_file),
        "--constraints", str(cst_file),
        "--plan", str(plan_file),
        "--client", "codex",
        "--provider", "openai",
        "--model", "gpt-5",
        "--out-dir", str(out_dir),
        "--benchmark-csv", str(csv_path),
        "--json",
    ])
    assert rc_ok == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["overall_pass"] is False
    assert payload["drc_error_count"] == 1
    assert (out_dir / "eval_report.json").is_file()
    assert (out_dir / "eval_report.md").is_file()
    assert (out_dir / "v2_engineering_trace.json").is_file()
    assert csv_path.is_file() and "codex" in csv_path.read_text(encoding="utf-8")

    # With --fail-on-eval-fail -> exit 3
    rc_strict = main([
        "build",
        "--project", str(proj_file),
        "--context", str(ctx_file),
        "--constraints", str(cst_file),
        "--plan", str(plan_file),
        "--out-dir", str(tmp_path / "run_iter1_strict"),
        "--fail-on-eval-fail",
        "--json",
    ])
    assert rc_strict == 3


def test_run_agent_dispatches_subcommands_while_preserving_legacy_flags(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import run_agent

    monkeypatch.setattr("sys.argv", ["run_agent.py", "profile", "--show", "--json"])
    with pytest.raises(SystemExit) as exc:
        run_agent.main()
    assert exc.value.code == 0
    out = json.loads(capsys.readouterr().out)
    assert "profile" in out
