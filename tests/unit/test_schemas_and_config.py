"""Step 1 acceptance tests (ACC-01): core schemas, anti-coordinate guardrails, multi-side support, and 5-vendor model config."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.schemas import (
    SCHEMA_MODELS,
    BoardContext,
    EvalReport,
    LayoutConstraints,
    LayoutPlan,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_models_yaml_covers_all_five_vendors() -> None:
    cfg_path = REPO_ROOT / "config" / "models.yaml"
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))

    assert data["default_model"] in data["models"]
    providers = {entry["provider"] for entry in data["models"].values()}
    expected = {"google", "deepseek", "kimi", "openai", "glm"}
    assert expected.issubset(providers)

    for preset_name, entry in data["models"].items():
        assert entry.get("model"), f"{preset_name} missing model name"
        assert entry.get("api_key_env"), f"{preset_name} missing api_key_env"
        assert entry.get("protocol") in {"google-genai", "openai-compatible"}


def test_layout_plan_forbids_absolute_coordinates() -> None:
    base_plan = {
        "schema_version": "1.0",
        "iteration": 1,
        "design_rationale": "双面高密度四层板：MCU与USB放顶层，辅助去耦电容允许底层回贴。",
        "assembly_policy": {
            "placement_mode": "DOUBLE_SIDE_ALLOWED",
            "primary_side": "TOP",
            "side_overrides": [
                {"designator": "C3", "side": "BOTTOM", "reason": "背贴在 U1 电源脚正下方以缩短回流路径"}
            ],
        },
        "via_policy": {
            "minimize_vias": True,
            "max_vias_per_signal_net": 2,
            "prefer_same_layer_short_nets": True,
            "ground_pour_layers": ["TOP", "INNER_1", "INNER_2", "BOTTOM"],
        },
        "zones": [
            {
                "zone_id": "Z-MCU",
                "name": "MCU Core",
                "role": "MCU_CORE",
                "board_region": "CENTER",
                "preferred_side": "TOP",
                "designators": ["U1", "C3"],
                "adjacent_zones": [],
                "keep_away_from_zones": [],
            }
        ],
        "edge_locks": [
            {
                "designator": "J1",
                "edge": "WEST",
                "order_along_edge": 1,
                "side": "TOP",
                "facing": "OUTWARD",
                "flush_to_edge": True,
            }
        ],
        "decoupling_pairings": [
            {
                "capacitor_designator": "C3",
                "target_ic_designator": "U1",
                "target_power_net": "3V3",
                "target_pin_numbers": ["12"],
                "preferred_side": "BACKSIDE_UNDER_IC",
                "max_distance_mm": 2.5,
                "priority": "P0",
            }
        ],
        "proximity_groups": [],
        "routing_priorities": [
            {
                "rank": 1,
                "net_or_pair": "USB_DP/USB_DM",
                "kind": "DIFF_PAIR",
                "preferred_layers": ["TOP"],
                "min_width_mm": 0.2,
                "avoid_vias": True,
            }
        ],
        "constraint_responses": [
            {
                "constraint_id": "C-001",
                "status": "HONORED",
                "action_taken": "C3 与 U1.12 配对并允许背贴缩短去耦环路",
            }
        ],
    }

    # Valid multi-layer / double-sided plan must pass
    plan = LayoutPlan.model_validate(base_plan)
    assert plan.assembly_policy.placement_mode == "DOUBLE_SIDE_ALLOWED"
    assert "INNER_1" in plan.via_policy.ground_pour_layers

    # Injecting absolute coordinate into zone must be rejected
    bad_plan = json.loads(json.dumps(base_plan))
    bad_plan["zones"][0]["x_mm"] = 12.5
    with pytest.raises(ValidationError):
        LayoutPlan.model_validate(bad_plan)

    # Injecting absolute coordinate into edge_lock must be rejected
    bad_plan_edge = json.loads(json.dumps(base_plan))
    bad_plan_edge["edge_locks"][0]["y_mm"] = 5.0
    with pytest.raises(ValidationError):
        LayoutPlan.model_validate(bad_plan_edge)


def test_layout_constraints_requires_explicit_l3_fallback_reason() -> None:
    now = datetime.now(timezone.utc)
    valid = LayoutConstraints.model_validate(
        {
            "schema_version": "1.0",
            "project_name": "demo",
            "generated_at": now,
            "summary": {
                "total_constraints": 1,
                "by_source_level": {
                    "L1_LOCAL": 0,
                    "L2_DATASHEET": 0,
                    "L2_OSHW": 0,
                    "L3_FALLBACK": 1,
                },
                "needs_human_review_count": 1,
            },
            "constraints": [
                {
                    "constraint_id": "C-001",
                    "category": "GENERAL",
                    "priority": "P1",
                    "title": "未知芯片 U99 人工复核提示",
                    "description": "未命中本地 L1/L2 规则库，应用通用去耦与散热间距策略并建议人工核查原厂手册。",
                    "targets": {"designators": ["U99"]},
                    "params": {},
                    "source_level": "L3_FALLBACK",
                    "citation": {
                        "source_id": "FALLBACK_POLICY",
                        "location": "L3_DEFAULT",
                        "excerpt": "无 L2 Datasheet 命中，仅提供通用降级提示。",
                    },
                    "fallback_reason": "本地知识库未收录 U99 对应立创编号的数据手册。",
                    "needs_human_review": True,
                }
            ],
            "fallback_notices": [
                {
                    "designator": "U99",
                    "lcsc_part": "C999999",
                    "mpn": "UNKNOWN-IC",
                    "reason": "未命中 L2 Datasheet",
                    "suggested_action": "请人工补充芯片手册 Layout Guidelines",
                }
            ],
        }
    )
    assert valid.summary.by_source_level.L3_FALLBACK == 1

    # Missing fallback_reason on L3_FALLBACK must fail
    with pytest.raises(ValidationError):
        LayoutConstraints.model_validate(
            {
                "schema_version": "1.0",
                "project_name": "demo",
                "generated_at": now,
                "summary": {
                    "total_constraints": 1,
                    "by_source_level": {"L3_FALLBACK": 1},
                    "needs_human_review_count": 1,
                },
                "constraints": [
                    {
                        "constraint_id": "C-001",
                        "category": "GENERAL",
                        "priority": "P1",
                        "title": "bad",
                        "description": "missing reason",
                        "source_level": "L3_FALLBACK",
                        "citation": {"source_id": "FALLBACK", "location": "L3", "excerpt": ""},
                        "fallback_reason": None,
                        "needs_human_review": True,
                    }
                ],
                "fallback_notices": [],
            }
        )


def test_board_context_and_eval_report_minimal_roundtrip() -> None:
    now = datetime.now(timezone.utc)
    ctx = BoardContext.model_validate(
        {
            "project": {
                "name": "sample_4layer",
                "project_path": "E:/proj/sample.eprj3",
                "project_uuid": "proj-1",
                "board_name": "Board1",
                "pcb_uuid": "pcb-1",
                "parsed_at": now,
            },
            "eda_meta": {
                "cli_version": "4.1.128.eafc08c8",
                "run_mode": "ONLINE",
                "canvas_origin_mil": {"offset_x": 0.0, "offset_y": 0.0},
            },
            "board": {
                "outline_polygon_mm": [(0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0)],
                "bbox_mm": {"min_x": 0.0, "min_y": 0.0, "max_x": 50.0, "max_y": 40.0, "width": 50.0, "height": 40.0},
            },
            "stackup": {
                "copper_layer_count": 4,
                "layers": [
                    {"layer_id": 1, "name": "TopLayer", "type": "SIGNAL"},
                    {"layer_id": 15, "name": "InnerLayer1", "type": "PLANE"},
                    {"layer_id": 16, "name": "InnerLayer2", "type": "PLANE"},
                    {"layer_id": 2, "name": "BottomLayer", "type": "SIGNAL"},
                ],
            },
            "design_rules": {
                "rule_config_name": "Default",
                "min_clearance_mm": 0.15,
                "min_trace_width_mm": 0.15,
                "min_via_drill_mm": 0.3,
                "min_via_diameter_mm": 0.6,
            },
            "components": [],
            "nets": [],
        }
    )
    assert ctx.stackup.copper_layer_count == 4
    assert ctx.eda_meta.run_mode == "ONLINE"

    report = EvalReport.model_validate(
        {
            "run_id": "run-001",
            "iteration": 1,
            "verification_session": {
                "eprj3_path": "E:/proj/sample_out.eprj3",
                "reopened_in_fresh_session": True,
                "session_id": "sess-99",
                "verified_at": now,
                "cli_version": "4.1.128.eafc08c8",
                "drc_state": "passed",
            },
            "run_telemetry": {
                "provider": "google",
                "model": "gemini-2.5-flash",
                "prompt_tokens": 1200,
                "completion_tokens": 450,
                "total_tokens": 1650,
                "llm_latency_sec": 2.4,
                "engine_latency_sec": 5.1,
                "total_latency_sec": 7.5,
                "router_backend": "lceda_builtin",
            },
            "metrics": {
                "copper_layer_count": 4,
                "drc_error_count": 0,
                "drc_warning_count": 0,
                "total_ratlines_initial": 30,
                "unrouted_ratlines": 0,
                "unrouted_rate": 0.0,
                "total_trace_length_mm": 215.4,
                "via_count": 12,
                "diff_pair_max_skew_mm": 0.08,
                "side_distribution": {
                    "top_smd_count": 18,
                    "bottom_smd_count": 4,
                    "tht_count": 2,
                    "primary_side_smd_ratio": 18 / 22,
                },
                "constraint_compliance_rate": 1.0,
                "avg_decoupling_distance_mm": 1.85,
            },
            "pass_status": {
                "overall_pass": True,
                "drc_zero_pass": True,
                "routing_complete_pass": True,
                "constraints_pass": True,
            },
        }
    )
    assert report.pass_status.overall_pass is True


def test_exported_docs_schemas_match_pydantic_models() -> None:
    docs_schema_dir = REPO_ROOT / "docs" / "schemas"
    for filename, model_cls in SCHEMA_MODELS.items():
        path = docs_schema_dir / filename
        assert path.exists(), f"Missing exported schema: {path}"
        disk_schema = json.loads(path.read_text(encoding="utf-8"))
        expected_schema = model_cls.model_json_schema()
        expected_schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        assert disk_schema == expected_schema, f"Schema drift detected in {filename}"


def test_readme_contains_required_competition_hashtag() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "#嘉立创EDA AI生态热身赛" in readme


def test_env_example_declares_all_model_env_vars() -> None:
    cfg = yaml.safe_load((REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    env_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    declared_keys = {
        line.split("=", 1)[0].strip()
        for line in env_text.splitlines()
        if line.strip() and not line.strip().startswith("#") and "=" in line
    }
    for preset_name, entry in cfg["models"].items():
        assert entry["api_key_env"] in declared_keys, f"{preset_name}: missing {entry['api_key_env']} in .env.example"
        if "base_url_env" in entry:
            assert entry["base_url_env"] in declared_keys, f"{preset_name}: missing {entry['base_url_env']} in .env.example"

