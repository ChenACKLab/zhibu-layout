"""TDD unit tests for B3 Module 5 physical geometric evaluation & DFM engineering calculation report."""

from __future__ import annotations

from src.bridge.units import mm_to_mil
from src.evaluator import build_eval_report_from_raw, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import ComponentInfo, NetInfo, PinInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from src.schemas.layout_plan import CrystalProtectionDirective, PowerDeliveryDirective
from tests.unit.test_knowledge_funnel import _make_sample_context


def _sample_telemetry() -> RunTelemetry:
    return RunTelemetry(
        client="antigravity",
        provider="google",
        model="gemini-agent",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=18.2,
        total_latency_sec=24.5,
        router_backend="lceda_builtin",
    )


def test_module5_measures_real_power_crystal_decoupling_via_and_silkscreen_physics() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Add a 16MHz crystal Y1 connected to U2 OSC_IN/OSC_OUT so crystal physical checks run
    ctx.components.append(
        ComponentInfo(
            primitive_id="y1",
            designator="Y1",
            name="16MHz",
            footprint="SMD-3225_4P",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=24.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=3.2, height=2.5),
            category_hint="CRYSTAL",
            pins=[
                PinInfo(pad_number="1", net="OSC_IN", rel_x_mm=-1.1, rel_y_mm=-0.8, abs_x_mm=23.9, abs_y_mm=23.2, pad_width_mm=0.9, pad_height_mm=0.8),
                PinInfo(pad_number="2", net="GND", rel_x_mm=1.1, rel_y_mm=-0.8, abs_x_mm=26.1, abs_y_mm=23.2, pad_width_mm=0.9, pad_height_mm=0.8),
                PinInfo(pad_number="3", net="OSC_OUT", rel_x_mm=1.1, rel_y_mm=0.8, abs_x_mm=26.1, abs_y_mm=24.8, pad_width_mm=0.9, pad_height_mm=0.8),
                PinInfo(pad_number="4", net="GND", rel_x_mm=-1.1, rel_y_mm=0.8, abs_x_mm=23.9, abs_y_mm=24.8, pad_width_mm=0.9, pad_height_mm=0.8),
            ],
        )
    )
    # Give U2 OSC_IN / OSC_OUT pins
    u2_ctx = next(c for c in ctx.components if c.designator == "U2")
    u2_ctx.pins.extend(
        [
            PinInfo(pad_number="7", net="OSC_IN", rel_x_mm=-1.0, rel_y_mm=2.0, abs_x_mm=24.0, abs_y_mm=18.0, pad_width_mm=0.6, pad_height_mm=1.2),
            PinInfo(pad_number="8", net="OSC_OUT", rel_x_mm=1.0, rel_y_mm=2.0, abs_x_mm=26.0, abs_y_mm=18.0, pad_width_mm=0.6, pad_height_mm=1.2),
        ]
    )
    ctx.nets.extend(
        [
            NetInfo(name="OSC_IN", net_type="CLOCK", pin_refs=["Y1.1", "U2.7"]),
            NetInfo(name="OSC_OUT", net_type="CLOCK", pin_refs=["Y1.3", "U2.8"]),
        ]
    )

    profile = EngineeringProfile()
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.crystal_protections = [
        CrystalProtectionDirective(
            crystal_designator="Y1",
            load_cap_designators=[],
            mcu_designator="U2",
            no_pour_top=True,
            no_wires_underneath=True,
            via_fence_enabled=True,
        )
    ]
    plan.power_delivery_plan = [
        PowerDeliveryDirective(
            net_name="VBUS",
            expected_current_a=2.0,
            preferred_carrier="LOCAL_COPPER_POUR",
            pour_anchor_designators=["J1", "U1"],
            rationale="2A local pour",
        ),
        PowerDeliveryDirective(
            net_name="3V3",
            expected_current_a=0.8,
            preferred_carrier="TRUNK_WITH_NECKDOWN",
            pour_anchor_designators=["U1"],
            rationale="0.8A trunk",
        ),
    ]

    raw_eval = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 8,
        "netLengthsMil": {
            "VBUS": mm_to_mil(15.0),
            "3V3": mm_to_mil(28.0),
            "USB_DP": mm_to_mil(12.0),
            "USB_DM": mm_to_mil(12.0),
        },
        "diffPairs": [{"name": "USB_DIFF", "positiveNet": "USB_DP", "negativeNet": "USB_DM"}],
        "vias": [
            # Decoupling GND via 1.0 mm from C3 GND pad (29.0, 17.5)
            {"id": "v_dec", "net": "GND", "x": mm_to_mil(30.0), "y": mm_to_mil(17.5), "drill": 12, "diameter": 24, "viaType": 0},
            # 6 Crystal GND via fence vias around Y1 (25.0, 22.5)
            {"id": "vf1", "net": "GND", "x": mm_to_mil(22.2), "y": mm_to_mil(21.0), "drill": 12, "diameter": 24, "viaType": 2},
            {"id": "vf2", "net": "GND", "x": mm_to_mil(25.0), "y": mm_to_mil(25.0), "drill": 12, "diameter": 24, "viaType": 2},
            {"id": "vf3", "net": "GND", "x": mm_to_mil(27.8), "y": mm_to_mil(21.0), "drill": 12, "diameter": 24, "viaType": 2},
            {"id": "vf4", "net": "GND", "x": mm_to_mil(27.8), "y": mm_to_mil(24.0), "drill": 12, "diameter": 24, "viaType": 2},
            {"id": "vf5", "net": "GND", "x": mm_to_mil(22.2), "y": mm_to_mil(24.0), "drill": 12, "diameter": 24, "viaType": 2},
            {"id": "vf6", "net": "GND", "x": mm_to_mil(25.0), "y": mm_to_mil(20.0), "drill": 12, "diameter": 24, "viaType": 2},
        ],
        "lines": [
            {"net": "VBUS", "layer": 1, "x1": mm_to_mil(5.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(15.0), "y2": mm_to_mil(10.0), "width": mm_to_mil(0.86)},
            {"net": "3V3", "layer": 1, "x1": mm_to_mil(15.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(28.0), "y2": mm_to_mil(18.0), "width": mm_to_mil(0.61)},
            {"net": "3V3", "layer": 1, "x1": mm_to_mil(28.0), "y1": mm_to_mil(18.0), "x2": mm_to_mil(29.0), "y2": mm_to_mil(18.5), "width": mm_to_mil(0.30)},
            # A BOTTOM signal wire far away from Y1 (zero crossing under Y1)
            {"net": "UART_TXD", "layer": 2, "x1": mm_to_mil(30.0), "y1": mm_to_mil(5.0), "x2": mm_to_mil(38.0), "y2": mm_to_mil(5.0), "width": mm_to_mil(0.20)},
        ],
        "pours": [
            {"name": "_ZP_PWR_VBUS", "net": "VBUS", "layer": 1, "priority": 1},
            {"name": "ZP_GND_L1", "net": "GND", "layer": 1, "priority": 10},
            {"name": "ZP_GND_L2", "net": "GND", "layer": 2, "priority": 10},
        ],
        "keepouts": [
            {"name": "_ZP_XTAL_NOPOUR_Y1", "layer": 1, "ruleType": [7]},
            {"name": "_ZP_XTAL_NOWIRES_REF_Y1", "layer": 2, "ruleType": [5]},
        ],
        "silkscreens": [
            {"kind": "attribute", "parentPrimitiveId": "u1", "key": "Designator", "text": "U1", "layer": 3, "x": mm_to_mil(15.0), "y": mm_to_mil(14.0), "fontSize": mm_to_mil(0.9), "lineWidth": mm_to_mil(0.15), "rotation": 0, "mirror": False, "visible": True},
            {"kind": "attribute", "parentPrimitiveId": "u2", "key": "Designator", "text": "U2", "layer": 3, "x": mm_to_mil(18.0), "y": mm_to_mil(18.0), "fontSize": mm_to_mil(0.9), "lineWidth": mm_to_mil(0.15), "rotation": 90, "mirror": False, "visible": True},
        ],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "rotation": 0,
                "pins": [
                    {"padNumber": "2", "net": "3V3", "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "layer": 1, "hole": None, "pad": ["RECT", 40, 40]},
                    {"padNumber": "3", "net": "VBUS", "x": mm_to_mil(13.0), "y": mm_to_mil(10.0), "layer": 1, "hole": None, "pad": ["RECT", 40, 40]},
                ],
            },
            {
                "primitiveId": "u2", "designator": "U2", "layer": 1,
                "x": mm_to_mil(25.0), "y": mm_to_mil(16.0), "rotation": 0,
                "pins": [
                    {"padNumber": "16", "net": "3V3", "x": mm_to_mil(28.0), "y": mm_to_mil(18.0), "layer": 1, "hole": None, "pad": ["RECT", 24, 48]},
                    {"padNumber": "7", "net": "OSC_IN", "x": mm_to_mil(24.0), "y": mm_to_mil(18.5), "layer": 1, "hole": None, "pad": ["RECT", 24, 48]},
                    {"padNumber": "8", "net": "OSC_OUT", "x": mm_to_mil(26.0), "y": mm_to_mil(18.5), "layer": 1, "hole": None, "pad": ["RECT", 24, 48]},
                ],
            },
            {
                "primitiveId": "c3", "designator": "C3", "layer": 1,
                "x": mm_to_mil(29.0), "y": mm_to_mil(18.0), "rotation": 0,
                "pins": [
                    {"padNumber": "1", "net": "3V3", "x": mm_to_mil(29.0), "y": mm_to_mil(18.5), "layer": 1, "hole": None, "pad": ["RECT", 32, 32]},
                    {"padNumber": "2", "net": "GND", "x": mm_to_mil(29.0), "y": mm_to_mil(17.5), "layer": 1, "hole": None, "pad": ["RECT", 32, 32]},
                ],
            },
            {
                "primitiveId": "y1", "designator": "Y1", "layer": 1,
                "x": mm_to_mil(25.0), "y": mm_to_mil(22.5), "rotation": 0,
                "pins": [
                    {"padNumber": "1", "net": "OSC_IN", "x": mm_to_mil(23.9), "y": mm_to_mil(21.7), "layer": 1, "hole": None, "pad": ["RECT", 36, 32]},
                    {"padNumber": "3", "net": "OSC_OUT", "x": mm_to_mil(26.1), "y": mm_to_mil(23.3), "layer": 1, "hole": None, "pad": ["RECT", 36, 32]},
                ],
            },
            {
                "primitiveId": "j1", "designator": "J1", "layer": 1,
                "x": mm_to_mil(4.0), "y": mm_to_mil(17.0), "rotation": 270,
                "pins": [{"padNumber": "13", "net": "GND", "x": mm_to_mil(3.0), "y": mm_to_mil(17.0), "layer": 12, "hole": ["ROUND", 40], "pad": ["ELLIPSE", 60, 60]}],
            },
        ],
    }

    report = build_eval_report_from_raw(
        raw_eval,
        run_id="phys-eval-01",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="fresh-phys-01",
        cli_version="4.1.128.eafc08c8",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_sample_telemetry(),
        initial_ratlines=24,
        profile=profile,
    )

    eng = report.metrics.engineering_metrics
    assert eng is not None
    assert eng.silkscreen_checked_count == 2
    assert eng.silkscreen_collision_count == 0
    assert eng.silkscreen_upside_down_count == 0
    assert eng.crystal_mcu_distance_mm is not None and eng.crystal_mcu_distance_mm <= 4.0
    assert eng.crystal_underneath_wire_crossings == 0
    assert eng.crystal_via_fence_count is not None and eng.crystal_via_fence_count >= 6
    assert eng.decoupling_gnd_via_max_dist_mm is not None and eng.decoupling_gnd_via_max_dist_mm <= 1.2

    vbus_v = next(p for p in eng.power_net_verifications if p.net_name == "VBUS")
    assert vbus_v.has_local_power_pour is True
    assert vbus_v.planned_pad_connection == "DIRECT_CONNECT"
    assert vbus_v.ampacity_passed is True

    v33_v = next(p for p in eng.power_net_verifications if p.net_name == "3V3")
    assert v33_v.measured_max_width_mm is not None and v33_v.measured_max_width_mm >= 0.60
    assert v33_v.ampacity_passed is True

    # Ensure crystal constraint used real physical measurement (not declarative rubber-stamp!)
    xtal_checks = [ck for ck in report.constraint_checks if "XTAL" in ck.constraint_id or "晶振" in ck.detail]
    assert any("底部跨线=0" in ck.detail for ck in xtal_checks)

    md = render_eval_markdown(report)
    assert "电气载流与 DFM 工程计算书" in md
    assert "DIRECT_CONNECT" in md
    assert "VBUS" in md
    assert "丝印碰撞数" in md


def test_module5_detects_crystal_underneath_wire_crossing_and_upside_down_silkscreen() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    ctx.components.append(
        ComponentInfo(
            primitive_id="y1",
            designator="Y1",
            name="16MHz",
            footprint="SMD-3225_4P",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=22.5, rotation_deg=0.0),
            body_size_mm=SizeMm(width=3.2, height=2.5),
            category_hint="CRYSTAL",
            pins=[
                PinInfo(pad_number="1", net="OSC_IN", rel_x_mm=-1.1, rel_y_mm=-0.8, abs_x_mm=23.9, abs_y_mm=21.7, pad_width_mm=0.9, pad_height_mm=0.8),
                PinInfo(pad_number="3", net="OSC_OUT", rel_x_mm=1.1, rel_y_mm=0.8, abs_x_mm=26.1, abs_y_mm=23.3, pad_width_mm=0.9, pad_height_mm=0.8),
            ],
        )
    )
    ctx.nets.extend(
        [
            NetInfo(name="OSC_IN", net_type="CLOCK", pin_refs=["Y1.1"]),
            NetInfo(name="OSC_OUT", net_type="CLOCK", pin_refs=["Y1.3"]),
        ]
    )

    profile = EngineeringProfile()
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    raw_eval = {
        "copperLayerCount": 2,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 2,
        "netLengthsMil": {},
        "diffPairs": [],
        "vias": [],
        "lines": [
            # Signal line crossing RIGHT UNDER Y1 (25.0, 22.5) on BOTTOM reference layer (layer 2)!
            {"net": "UART_TXD", "layer": 2, "x1": mm_to_mil(20.0), "y1": mm_to_mil(22.5), "x2": mm_to_mil(30.0), "y2": mm_to_mil(22.5), "width": mm_to_mil(0.20)},
        ],
        "pours": [],
        "keepouts": [],
        "silkscreens": [
            # Upside-down 180 deg text sitting RIGHT ON TOP OF U1 pad (15.0, 10.0)!
            {"kind": "attribute", "parentPrimitiveId": "u1", "key": "Designator", "text": "U1", "layer": 3, "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "fontSize": mm_to_mil(0.9), "lineWidth": mm_to_mil(0.15), "rotation": 180, "mirror": False, "visible": True},
        ],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "rotation": 0,
                "pins": [{"padNumber": "2", "net": "3V3", "x": mm_to_mil(15.0), "y": mm_to_mil(10.0), "layer": 1, "hole": None, "pad": ["RECT", 40, 40]}],
            },
            {
                "primitiveId": "y1", "designator": "Y1", "layer": 1,
                "x": mm_to_mil(25.0), "y": mm_to_mil(22.5), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "OSC_IN", "x": mm_to_mil(23.9), "y": mm_to_mil(21.7), "layer": 1, "hole": None, "pad": ["RECT", 36, 32]}],
            },
        ],
    }

    report = build_eval_report_from_raw(
        raw_eval,
        run_id="phys-eval-fail-01",
        iteration=1,
        eprj3_path="E:/demo/out.eprj3",
        session_id="fresh-phys-02",
        cli_version="4.1.128.eafc08c8",
        context=ctx,
        constraints=constraints,
        plan=plan,
        telemetry=_sample_telemetry(),
        initial_ratlines=10,
        profile=profile,
    )

    eng = report.metrics.engineering_metrics
    assert eng is not None
    assert eng.crystal_underneath_wire_crossings == 1
    assert eng.silkscreen_upside_down_count == 1
    assert eng.silkscreen_collision_count >= 1
