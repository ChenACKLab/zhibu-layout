"""Unit tests for V2-M2a schema upgrades, V2 semantic guardrails, power_routing_order precedence, and CSV migration."""

from __future__ import annotations

import csv
from pathlib import Path

from src.engine.executor import _build_engine_and_staged_plan
from src.engine.power_calc import compute_power_net_plans
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan, validate_plan_semantics
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from src.schemas.layout_plan import (
    CrystalProtectionDirective,
    EdgeLock,
    LayoutPlan,
    OrderedChain,
    PowerDeliveryDirective,
)
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_run_telemetry_supports_extended_providers_and_client_field() -> None:
    for provider_name, client_name in [
        ("anthropic", "claude-code"),
        ("qwen", "workbuddy"),
        ("minimax", "cursor"),
        ("other", "cline"),
    ]:
        t = RunTelemetry(
            client=client_name,
            provider=provider_name,  # type: ignore[arg-type]
            model="test-model",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            llm_latency_sec=0.1,
            engine_latency_sec=1.0,
            total_latency_sec=1.1,
            router_backend="lceda_builtin",
        )
        assert t.provider == provider_name
        assert t.client == client_name

    # Backward-compatible default when `client` is omitted
    t_legacy = RunTelemetry(
        provider="google",
        model="gemini-2.5-flash",
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        llm_latency_sec=0.2,
        engine_latency_sec=1.0,
        total_latency_sec=1.2,
        router_backend="lceda_builtin",
    )
    assert t_legacy.client == "cli"


def test_power_routing_order_inherits_profile_when_omitted_and_allows_override() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    baseline = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    # Plan omitting power_routing_order -> defaults to None and MUST inherit profile's joint_with_class_rules
    raw_plan = baseline.model_dump(mode="json")
    raw_plan.pop("power_routing_order", None)
    plan_omitted = LayoutPlan.model_validate(raw_plan)
    assert plan_omitted.power_routing_order is None

    profile_joint = EngineeringProfile()
    profile_joint.routing_and_vias.power_routing_order = "joint_with_class_rules"
    power_plans = compute_power_net_plans(ctx, plan_omitted, profile_joint)
    _, staged_inherited, _ = _build_engine_and_staged_plan(
        ctx, plan_omitted, power_plans, profile_joint, [1, 2]
    )
    assert staged_inherited["powerRoutingOrder"] == "JOINT_WITH_CLASS_RULES"

    # Explicit override on plan still overrides profile for congestion recovery iterations
    plan_override = plan_omitted.model_copy(update={"power_routing_order": "AFTER_SIGNALS"})
    _, staged_override, _ = _build_engine_and_staged_plan(
        ctx, plan_override, power_plans, profile_joint, [1, 2]
    )
    assert staged_override["powerRoutingOrder"] == "AFTER_SIGNALS"


def test_validate_plan_semantics_checks_v2_directives_and_duplicate_edge_orders() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    # Inject bad V2 fields and duplicate edge lock slot
    plan.ordered_chains.append(
        OrderedChain(chain_id="PC-BAD", kind="POWER_ENTRY", designators=["J1", "U_FAKE"])
    )
    plan.power_delivery_plan.append(
        PowerDeliveryDirective(
            net_name="NON_EXISTENT_RAIL",
            expected_current_a=1.2,
            pour_anchor_designators=["U_GHOST"],
        )
    )
    plan.crystal_protections.append(
        CrystalProtectionDirective(
            crystal_designator="Y_BAD",
            load_cap_designators=["C_BAD"],
            mcu_designator="U_BAD",
        )
    )
    plan.edge_locks.append(
        EdgeLock(
            designator="U1",
            edge="WEST",
            order_along_edge=1,  # collides with J1 on (WEST, 1)
            side="TOP",
            facing="OUTWARD",
            flush_to_edge=True,
        )
    )

    errs = validate_plan_semantics(plan, ctx, constraints)
    joined = "\n".join(errs)
    assert "U_FAKE" in joined
    assert "NON_EXISTENT_RAIL" in joined
    assert "U_GHOST" in joined
    assert "Y_BAD" in joined
    assert "C_BAD" in joined
    assert "U_BAD" in joined
    assert "duplicate" in joined.lower() or "WEST" in joined


def test_benchmark_csv_upgrades_legacy_header_without_shifting_rows(tmp_path: Path) -> None:
    from src.benchmark_csv import BENCHMARK_CSV_HEADERS, append_benchmark_csv

    csv_file = tmp_path / "benchmark_summary.csv"
    legacy_headers = [h for h in BENCHMARK_CSV_HEADERS if h != "client"]
    with open(csv_file, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=legacy_headers)
        w.writeheader()
        w.writerow(
            {
                "run_id": "legacy_run_1",
                "project_name": "case_1",
                "provider": "google",
                "model": "gemini-agent",
                "drc_errors": "0",
                "overall_pass": "True",
            }
        )

    append_benchmark_csv(
        csv_file,
        {
            "run_id": "new_run_2",
            "project_name": "case_1",
            "client": "codex",
            "provider": "openai",
            "model": "gpt-5",
            "drc_errors": 0,
            "overall_pass": True,
        },
    )

    with open(csv_file, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
        header = f.seek(0) or f.readline().strip().split(",")

    assert header == BENCHMARK_CSV_HEADERS
    assert "client" in BENCHMARK_CSV_HEADERS
    assert len(rows) == 2
    assert rows[0]["run_id"] == "legacy_run_1"
    assert rows[0]["client"] == ""
    assert rows[0]["provider"] == "google"
    assert rows[0]["overall_pass"] == "True"
    assert rows[1]["run_id"] == "new_run_2"
    assert rows[1]["client"] == "codex"
    assert rows[1]["provider"] == "openai"
    assert rows[1]["overall_pass"] == "True"
