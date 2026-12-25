"""TDD regression tests for all Critical & Important findings from Phase B (V2-M2b) whole-branch review."""

from __future__ import annotations

import math

from src.bridge.units import mm_to_mil
from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.evaluator import build_eval_report_from_raw, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.parser.board_parser import _classify_component
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import ComponentInfo, NetInfo, PinInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from src.schemas.layout_plan import PowerDeliveryDirective
from tests.unit.test_knowledge_funnel import _make_sample_context


def _tel() -> RunTelemetry:
    return RunTelemetry(
        client="antigravity",
        provider="google",
        model="gemini-agent",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=10.0,
        total_latency_sec=12.0,
        router_backend="lceda_builtin",
    )


def test_critical_1_empty_pours_and_lines_do_not_falsely_pass_via_legacy_fallback() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    raw = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 2,
        "vias": [
            # Netless vias must NOT be counted as a signal net in VIA_BUDGET
            {"id": "v1", "net": "", "x": 100, "y": 100, "drill": 12, "diameter": 24, "viaType": 0},
            {"id": "v2", "net": "", "x": 200, "y": 100, "drill": 12, "diameter": 24, "viaType": 0},
            {"id": "v3", "net": "", "x": 300, "y": 100, "drill": 12, "diameter": 24, "viaType": 0},
            {"id": "v4", "net": "", "x": 400, "y": 100, "drill": 12, "diameter": 24, "viaType": 0},
        ],
        "lines": [],  # Explicitly empty lines -> power nets have NO copper!
        "pours": [],  # Explicitly empty pours -> STACKUP_REFERENCE MUST FAIL!
        "components": [],
    }

    report = build_eval_report_from_raw(
        raw,
        run_id="c1-empty-check",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="s1",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_tel(),
        initial_ratlines=10,
        profile=EngineeringProfile(),
    )

    stack_cks = [ck for ck in report.constraint_checks if "GND 参考铺铜" in ck.detail or "GND 参考层" in ck.detail]
    assert stack_cks and stack_cks[0].passed is False, "Empty pours=[] must fail STACKUP_REFERENCE!"

    via_cks = [ck for ck in report.constraint_checks if "单网最大过孔" in ck.detail]
    assert via_cks and via_cks[0].measured_value == 0, "Netless vias must not inflate signal-net VIA_BUDGET!"

    eng = report.metrics.engineering_metrics
    assert eng is not None
    assert any(not pv.ampacity_passed for pv in eng.power_net_verifications), "Zero-pour zero-line power net must fail ampacity!"
    assert report.pass_status.overall_pass is False


def test_critical_2_undersized_long_power_trace_with_tiny_wide_stub_fails_ampacity() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.power_delivery_plan = [
        PowerDeliveryDirective(
            net_name="VBUS",
            expected_current_a=2.0,  # W_ipc ≈ 0.781 mm at 1oz/10°C
            preferred_carrier="TRUNK_WITH_NECKDOWN",
            pour_anchor_designators=["J1", "U1"],
        )
    ]

    raw = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 0,
        "vias": [],
        "pours": [
            {"name": "GND_L1", "net": "GND", "layer": 1, "priority": 10},
            {"name": "GND_L2", "net": "GND", "layer": 2, "priority": 10},
        ],
        "lines": [
            # 40mm of severely undersized 0.20mm VBUS trace + 1 tiny 0.5mm stub at 0.85mm!
            {"net": "VBUS", "layer": 1, "x1": mm_to_mil(2.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(42.0), "y2": mm_to_mil(10.0), "width": mm_to_mil(0.20)},
            {"net": "VBUS", "layer": 1, "x1": mm_to_mil(42.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(42.5), "y2": mm_to_mil(10.0), "width": mm_to_mil(0.85)},
            {"net": "3V3", "layer": 1, "x1": mm_to_mil(15.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(30.0), "y2": mm_to_mil(10.0), "width": mm_to_mil(0.60)},
        ],
        "components": [],
    }

    report = build_eval_report_from_raw(
        raw,
        run_id="c2-ampacity",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="s2",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_tel(),
        initial_ratlines=10,
        profile=EngineeringProfile(),
    )
    eng = report.metrics.engineering_metrics
    assert eng is not None
    vbus_v = next(pv for pv in eng.power_net_verifications if pv.net_name == "VBUS")
    assert vbus_v.ampacity_passed is False, "40mm 0.20mm trace with a 0.5mm wide stub must NOT pass 2A IPC ampacity!"
    assert report.pass_status.overall_pass is False


def test_critical_3_dual_row_tht_header_labels_stay_on_each_pins_own_side() -> None:
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # 2x3 dual-row 2.54mm ISP header placed vertically near center-east
    pins_2x3 = [
        PinInfo(pad_number="1", net="VBUS", rel_x_mm=-1.27, rel_y_mm=2.54, abs_x_mm=30.0, abs_y_mm=20.0, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
        PinInfo(pad_number="2", net="GND", rel_x_mm=1.27, rel_y_mm=2.54, abs_x_mm=32.54, abs_y_mm=20.0, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
        PinInfo(pad_number="3", net="UART_TXD", rel_x_mm=-1.27, rel_y_mm=0.0, abs_x_mm=30.0, abs_y_mm=17.46, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
        PinInfo(pad_number="4", net="UART_RXD", rel_x_mm=1.27, rel_y_mm=0.0, abs_x_mm=32.54, abs_y_mm=17.46, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
        PinInfo(pad_number="5", net="SWDIO", rel_x_mm=-1.27, rel_y_mm=-2.54, abs_x_mm=30.0, abs_y_mm=14.92, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
        PinInfo(pad_number="6", net="SWCLK", rel_x_mm=1.27, rel_y_mm=-2.54, abs_x_mm=32.54, abs_y_mm=14.92, pad_width_mm=1.5, pad_height_mm=1.5, is_through_hole=True),
    ]
    ctx.components.append(
        ComponentInfo(
            primitive_id="j_isp",
            designator="J9",
            name="HDR-2x3",
            footprint="HDR-TH_6P-2x3-P2.54",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=31.27, y_mm=17.46, rotation_deg=0.0),
            body_size_mm=SizeMm(width=5.08, height=7.62),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=False,
            pins=pins_2x3,
        )
    )
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    legalized = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    v2_geom = build_v2_geometry_bundle(ctx, legalized, plan, compute_power_net_plans(ctx, plan, profile), profile)
    silk = build_silkscreen_plan(ctx, legalized, v2_geom, profile)

    j9_pl = legalized.placements["J9"]
    bminx, bminy, bmaxx, bmaxy = j9_pl.body_polygon.bounds
    hcx, hcy = (bminx + bmaxx) * 0.5, (bminy + bmaxy) * 0.5
    span_x, span_y = bmaxx - bminx, bmaxy - bminy

    for lbl in [p for p in silk.pinout_labels if p.header_designator == "J9"]:
        px, py = j9_pl.pin_world_coords[lbl.pad_number]
        if span_y >= span_x:
            # Label must be on the SAME X side of the header centerline as its own pin!
            assert (lbl.x_mm - hcx) * (px - hcx) > 0, f"Dual-row label {lbl.text} crossed to opposite column!"
        else:
            assert (lbl.y_mm - hcy) * (py - hcy) > 0, f"Dual-row label {lbl.text} crossed to opposite row!"


def test_critical_4_decoupling_gnd_via_max_dist_honors_strict_user_profile() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    tight = EngineeringProfile()
    tight.routing_and_vias.decoupling_gnd_via_max_dist_mm = 0.80
    leg = DeterministicLegalizer(profile=tight).legalize(ctx, plan)
    v2 = build_v2_geometry_bundle(ctx, leg, plan, compute_power_net_plans(ctx, plan, tight), tight)

    for v in v2.stage1_vias:
        if v.role == "DECOUPLING_GND" and v.stub_from_mm is not None:
            d = math.hypot(v.x_mm - v.stub_from_mm[0], v.y_mm - v.stub_from_mm[1])
            assert d <= 0.85, f"DECOUPLING_GND via violated strict 0.80mm user profile: {d:.3f}mm"


def test_important_2_component_classification_preserves_caps_fpc_and_esd_connectors() -> None:
    assert _classify_component("D1", "USBLC6-2SC6", "SOT-23-6L", [], {}) == ("PROTECTION", False)
    assert _classify_component("F1", "BSMD1206-200-12V", "F1206", [], {}) == ("PROTECTION", False)
    assert _classify_component("C10", "10uF Polymer ESD-Safe", "C0805", [], {}) == ("PASSIVE", False)
    assert _classify_component("J1", "USB-C ESD Shielded", "USB-C-16P", [], {}) == ("INTERFACE_CONN", True)
    assert _classify_component("FPC1", "FPC-12P-0.5mm", "FPC-12P", [], {}) == ("INTERFACE_CONN", True)
    assert _classify_component("FB1", "Ferrite Bead 600R", "L0603", [], {}) == ("PASSIVE", False)
    assert _classify_component("FID1", "Fiducial 1mm", "FIDUCIAL", [], {}) == ("OTHER", False)


def test_important_6_7_zero_hole_smd_not_tht_and_silkscreen_failure_blocks_overall_pass() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    # TOP SMD pad with EasyEDA zero-diameter hole record ["ROUND", 0] must NOT collide with BOTTOM silkscreen!
    raw_ok = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 0,
        "vias": [],
        "lines": [
            {"net": "VBUS", "layer": 1, "x1": mm_to_mil(5.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(15.0), "y2": mm_to_mil(10.0), "width": mm_to_mil(0.85)},
            {"net": "3V3", "layer": 1, "x1": mm_to_mil(15.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(28.0), "y2": mm_to_mil(18.0), "width": mm_to_mil(0.60)},
        ],
        "pours": [
            {"name": "GND_L1", "net": "GND", "layer": 1, "priority": 10},
            {"name": "GND_L2", "net": "GND", "layer": 2, "priority": 10},
        ],
        "silkscreens": [
            # BOTTOM silkscreen (layer 4) directly beneath a TOP SMD pad with ["ROUND", 0] hole
            {"kind": "attribute", "parentPrimitiveId": "c9", "key": "Designator", "text": "C9", "layer": 4, "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "fontSize": mm_to_mil(0.9), "lineWidth": mm_to_mil(0.15), "rotation": 0, "mirror": True, "visible": True},
        ],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "rotation": 0,
                "pins": [{"padNumber": "2", "net": "3V3", "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "layer": 1, "hole": ["ROUND", 0], "pad": ["RECT", 40, 40]}],
            },
        ],
    }

    rep_ok = build_eval_report_from_raw(
        raw_ok,
        run_id="imp6-zero-hole",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="s6",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_tel(),
        initial_ratlines=10,
        profile=EngineeringProfile(),
    )
    assert rep_ok.metrics.engineering_metrics is not None
    assert rep_ok.metrics.engineering_metrics.silkscreen_collision_count == 0

    # Now place TOP silkscreen directly on TOP pad + upside-down -> must block overall_pass & emit feedback!
    raw_bad = dict(raw_ok)
    raw_bad["silkscreens"] = [
        {"kind": "attribute", "parentPrimitiveId": "u1", "key": "Designator", "text": "U1", "layer": 3, "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "fontSize": mm_to_mil(0.9), "lineWidth": mm_to_mil(0.15), "rotation": 180, "mirror": False, "visible": True},
    ]
    rep_bad = build_eval_report_from_raw(
        raw_bad,
        run_id="imp7-silk-gate",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="s7",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_tel(),
        initial_ratlines=10,
        profile=EngineeringProfile(),
    )
    assert rep_bad.pass_status.overall_pass is False
    assert any("丝印" in r for r in rep_bad.pass_status.blocking_reasons)
    assert any("丝印" in f for f in rep_bad.feedback_for_next_iter)

    # Also ensure Markdown renders cleanly with zero "None~None" artifacts
    md = render_eval_markdown(rep_ok)
    assert "None~None" not in md
