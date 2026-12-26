"""Unit tests for Module 5 Evaluator, Markdown reporter, and benchmark CSV orchestration."""

from __future__ import annotations

from pathlib import Path

from src.bridge.units import mm_to_mil
from src.evaluator import build_eval_report_from_raw, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.eval_report import RunTelemetry
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_evaluator_computes_drc_ratlines_lengths_and_compliance_accurately() -> None:
    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    raw_eval = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 9,
        "netLengthsMil": {
            "3V3": mm_to_mil(35.0),
            "VBUS": mm_to_mil(18.0),
            "USB_DP": mm_to_mil(14.2),
            "USB_DM": mm_to_mil(14.6),
        },
        "diffPairs": [{"name": "USB_DIFF", "positiveNet": "USB_DP", "negativeNet": "USB_DM"}],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "rotation": 0,
                "pins": [{"padNumber": "2", "net": "3V3", "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "layer": 1, "hole": None}],
            },
            {
                "primitiveId": "u2", "designator": "U2", "layer": 1,
                "x": mm_to_mil(25.0), "y": mm_to_mil(16.0), "rotation": 0,
                "pins": [{"padNumber": "16", "net": "3V3", "x": mm_to_mil(28.0), "y": mm_to_mil(18.0), "layer": 1, "hole": None}],
            },
            {
                "primitiveId": "c3", "designator": "C3", "layer": 1,
                "x": mm_to_mil(29.0), "y": mm_to_mil(18.5), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "3V3", "x": mm_to_mil(29.0), "y": mm_to_mil(18.5), "layer": 1, "hole": None}],
            },
            {
                "primitiveId": "j1", "designator": "J1", "layer": 1,
                "x": mm_to_mil(4.0), "y": mm_to_mil(17.0), "rotation": 270,
                "pins": [{"padNumber": "13", "net": "GND", "x": mm_to_mil(3.0), "y": mm_to_mil(17.0), "layer": 12, "hole": ["ROUND", 40]}],
            },
            {
                "primitiveId": "u99", "designator": "U99", "layer": 1,
                "x": mm_to_mil(35.0), "y": mm_to_mil(24.0), "rotation": 0,
                "pins": [],
            },
        ],
    }

    telemetry = RunTelemetry(
        provider="deepseek",
        model="deepseek-chat",
        prompt_tokens=1500,
        completion_tokens=600,
        total_tokens=2100,
        llm_latency_sec=3.2,
        engine_latency_sec=24.5,
        total_latency_sec=27.7,
        router_backend="lceda_builtin",
    )

    report = build_eval_report_from_raw(
        raw_eval,
        run_id="unit-eval-01",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="fresh-sess-42",
        cli_version="4.1.128.eafc08c8",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=telemetry,
        initial_ratlines=28,
    )

    assert report.verification_session.reopened_in_fresh_session is True
    assert report.pass_status.overall_pass is True
    assert report.metrics.drc_error_count == 0
    assert report.metrics.unrouted_ratlines == 0
    assert report.metrics.via_count == 9
    assert report.metrics.diff_pair_max_skew_mm is not None and report.metrics.diff_pair_max_skew_mm <= 0.5
    assert report.metrics.avg_decoupling_distance_mm is not None and report.metrics.avg_decoupling_distance_mm <= 1.5
    assert report.metrics.constraint_compliance_rate == 1.0

    md = render_eval_markdown(report)
    assert "✅ PASS" in md
    assert "fresh-sess-42" in md
    assert "deepseek/deepseek-chat" in md


def test_benchmark_csv_append_creates_headers_and_rows(tmp_path: Path) -> None:
    from run_agent import BENCHMARK_CSV_HEADERS, _append_benchmark_csv

    csv_file = tmp_path / "benchmark_summary.csv"
    _append_benchmark_csv(csv_file, {"run_id": "r1", "provider": "google", "drc_errors": 0, "overall_pass": True})
    _append_benchmark_csv(csv_file, {"run_id": "r2", "provider": "deepseek", "drc_errors": 1, "overall_pass": False})

    lines = csv_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 3
    assert lines[0].split(",") == BENCHMARK_CSV_HEADERS
    assert "r1" in lines[1] and "google" in lines[1]
    assert "r2" in lines[2] and "deepseek" in lines[2]


def test_agent_plan_rejects_coordinates_and_hallucinations_and_accepts_gemini_examples(tmp_path: Path) -> None:
    import json
    import pytest
    from pydantic import ValidationError

    from src.planner import validate_plan_semantics
    from src.schemas import LayoutPlan

    ctx = _make_sample_context(include_unknown_ic=True, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    baseline = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    # 1. Illegal absolute coordinate in agent-plan JSON must be rejected
    bad_coord = baseline.model_dump(mode="json")
    bad_coord["zones"][0]["x_mm"] = 12.5
    with pytest.raises(ValidationError):
        LayoutPlan.model_validate_json(json.dumps(bad_coord))

    # 2. Hallucinated designator in agent-plan JSON must be caught by semantic guard
    bad_des = baseline.model_dump(mode="json")
    bad_des["zones"][0]["designators"].append("U999")
    parsed_bad = LayoutPlan.model_validate_json(json.dumps(bad_des))
    errs = validate_plan_semantics(parsed_bad, ctx, constraints)
    assert any("U999" in e for e in errs)

    # 3. All shipped Google Gemini plans (Case 1-4 + real OSHWHub Case 5-6) must pass strict zero-coordinate schema validation
    plan_dir = Path(__file__).resolve().parents[2] / "examples" / "gemini_plans"
    plan_files = sorted(plan_dir.glob("case*_plan.json"))
    assert len(plan_files) == 6
    for pf in plan_files:
        plan = LayoutPlan.model_validate_json(pf.read_text(encoding="utf-8"))
        assert len(plan.zones) >= 3
        assert len(plan.edge_locks) >= 2
        assert len(plan.constraint_responses) >= 8

