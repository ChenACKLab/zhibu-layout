"""Unit tests for model-agnostic universal PCB rules:
  - Capacitance parser & small-before-large decoupling ordering + auto-enrichment
  - Stackup-aware impedance rule calculation (90Ω USB / 100Ω HDMI / 120Ω CAN)
  - Parser IC-vs-connector disambiguation (TUSB321 X2QFN) & +1V2/+3V3_ANA rails
  - Realistic USB-A / Type-C mechanical overhang (pads 100% inside, XH2.54 unaffected)
  - Smart EP opposite-layer guard (never traps pure-SMD backside decoupling caps)
  - Factory-grade smart silkscreen (no hidden-under-body, dense passive anti-drift, port labels)
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from shapely.geometry import Polygon

from src.engine.impedance_calc import classify_diff_pair_protocol, compute_impedance_plan
from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan, infer_port_function_label, silkscreen_box_polygon
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.knowledge import KnowledgeRetriever
from src.parser.board_parser import _classify_component, _classify_net, parse_capacitance_farads
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentInfo,
    DesignRules,
    DiffPairSpec,
    EdaMeta,
    NetInfo,
    PinInfo,
    PoseMm,
    ProjectMeta,
    SizeMm,
    StackupInfo,
)
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import AssemblyPolicy, DecouplingPairing, EdgeLock, LayoutPlan, LayoutZone, ViaPolicy


def test_parse_capacitance_farads_covers_standard_and_eia_formats() -> None:
    assert math.isclose(parse_capacitance_farads("18pF") or 0.0, 18e-12, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("100nF") or 0.0, 100e-9, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("0.1uF") or 0.0, 100e-9, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("4u7") or 0.0, 4.7e-6, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("10uF 0805") or 0.0, 10e-6, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("100µF") or 0.0, 100e-6, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("104") or 0.0, 100e-9, rel_tol=1e-6)
    assert math.isclose(parse_capacitance_farads("106") or 0.0, 10e-6, rel_tol=1e-6)
    assert parse_capacitance_farads("10k") is None


def test_parser_disambiguates_tusb321_ic_and_fractional_power_rails() -> None:
    pins_12 = [
        PinInfo(pad_number=str(i), net="+5V" if i == 12 else "GND", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=0.0, abs_y_mm=0.0)
        for i in range(1, 13)
    ]
    cat, is_edge = _classify_component("U3", "TUSB321 USB Type-C CC Logic", "X2QFN-12_L1.6-W1.6-P0.40", pins_12, {})
    assert cat != "INTERFACE_CONN"
    assert is_edge is False

    assert _classify_net("+1V2", set()) == "POWER"
    assert _classify_net("+3V3_ANA", set()) == "POWER"
    assert _classify_net("1V8_CORE", set()) == "POWER"
    # Sense / detect / fault / enable control signals mentioning VBUS/PWR must stay SIGNAL (never 1A power pours!)
    assert _classify_net("HUB_VBUS_DET", set()) == "SIGNAL"
    assert _classify_net("TC_VBUS_DET", set()) == "SIGNAL"
    assert _classify_net("UP_TC_VBUS_DET", set()) == "SIGNAL"
    assert _classify_net("P1_PWREN", set()) == "SIGNAL"
    assert _classify_net("P1_OVCURJ", set()) == "SIGNAL"


def test_all_common_rules_yaml_entries_validate_against_schema() -> None:
    from pathlib import Path
    import yaml
    from src.schemas.layout_constraints import ConstraintCitation, LayoutConstraint

    raw = yaml.safe_load(Path("rules/common_rules.yaml").read_text(encoding="utf-8"))
    rules = raw.get("rules") or []
    assert len(rules) >= 6
    for idx, r in enumerate(rules, start=1):
        c = LayoutConstraint(
            constraint_id=f"C-{idx:03d}",
            source_level="L1_LOCAL",
            citation=ConstraintCitation(source_id="rules/common_rules.yaml", location=r["rule_id"], excerpt=r["title"]),
            title=r["title"],
            category=r["category"],
            priority=r["priority"],
            description=r["description"],
            params=r.get("params") or {},
        )
        assert c.category == r["category"]


def test_impedance_calc_auto_selects_stackup_matched_90_100_120_ohm_rules() -> None:
    assert classify_diff_pair_protocol("P1_SSTX", "P1_SSTX_P", "P1_SSTX_N") == "USB_90"
    assert classify_diff_pair_protocol("HDMI_CLK", "HDMI_CLK_P", "HDMI_CLK_N") == "HS_100"
    assert classify_diff_pair_protocol("CAN_BUS", "CANH", "CANL") == "BUS_120"

    now = datetime.now(timezone.utc)
    ctx_4l = BoardContext(
        project=ProjectMeta(name="usb3_test", project_path="x", project_uuid="u", board_name="B", pcb_uuid="p", parsed_at=now),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (80, 0), (80, 40), (0, 40)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=80, max_y=40, width=80, height=40),
        ),
        stackup=StackupInfo(copper_layer_count=4, layers=[]),
        design_rules=DesignRules(
            rule_config_name="Default",
            min_clearance_mm=0.15,
            min_trace_width_mm=0.08,
            min_via_drill_mm=0.30,
            min_via_diameter_mm=0.60,
            diff_pairs=[
                DiffPairSpec(name="P1_SSTX", pos_net="P1_SSTX_P", neg_net="P1_SSTX_N"),
                DiffPairSpec(name="HDMI_D0", pos_net="HDMI_D0_P", neg_net="HDMI_D0_N"),
            ],
        ),
        components=[
            ComponentInfo(
                primitive_id="u1",
                designator="U1",
                name="GL3510",
                footprint="QFN-64",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=40, y_mm=20, rotation_deg=0),
                body_size_mm=SizeMm(width=8.0, height=8.0),
                pins=[
                    PinInfo(pad_number="1", net="P1_SSTX_P", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=40.0, abs_y_mm=20.0, min_adj_pitch_mm=0.40),
                    PinInfo(pad_number="2", net="P1_SSTX_N", rel_x_mm=0.4, rel_y_mm=0.0, abs_x_mm=40.4, abs_y_mm=20.0, min_adj_pitch_mm=0.40),
                ],
                category_hint="MCU",
            )
        ],
        nets=[],
    )
    prof = EngineeringProfile()
    imp = compute_impedance_plan(ctx_4l, prof)
    assert imp.stackup_preset == "jlc_4l_7628"
    assert imp.is_fine_pitch_board is True
    assert imp.effective_signal_width_mil <= 5.5
    assert imp.effective_neck_mil <= 5.0
    by_proto = {r.protocol: r for r in imp.diff_rules}
    assert by_proto["USB_90"].target_impedance_ohm == 90.0
    assert by_proto["USB_90"].width_mil == 5.0 and by_proto["USB_90"].gap_mil == 5.0
    assert by_proto["HS_100"].target_impedance_ohm == 100.0
    assert by_proto["HS_100"].width_mil == 4.5 and by_proto["HS_100"].gap_mil == 5.5


def test_legalizer_enforces_small_cap_closer_than_bulk_even_when_weak_agent_reverses_order() -> None:
    now = datetime.now(timezone.utc)
    ctx = BoardContext(
        project=ProjectMeta(name="cap_order_test", project_path="x", project_uuid="u", board_name="B", pcb_uuid="p", parsed_at=now),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (50, 0), (50, 40), (0, 40)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=50, max_y=40, width=50, height=40),
        ),
        stackup=StackupInfo(copper_layer_count=2, layers=[]),
        design_rules=DesignRules(rule_config_name="Default", min_clearance_mm=0.15, min_trace_width_mm=0.15, min_via_drill_mm=0.3, min_via_diameter_mm=0.6),
        components=[
            ComponentInfo(
                primitive_id="u1",
                designator="U1",
                name="STM32",
                footprint="LQFP-48",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=25, y_mm=20, rotation_deg=0),
                body_size_mm=SizeMm(width=9.0, height=9.0),
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=-4.5, rel_y_mm=0.0, abs_x_mm=20.5, abs_y_mm=20.0),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=-4.5, rel_y_mm=-1.0, abs_x_mm=20.5, abs_y_mm=19.0),
                ],
                category_hint="MCU",
            ),
            ComponentInfo(
                primitive_id="c_bulk",
                designator="C1",
                name="100uF",
                value="100uF",
                footprint="C1206",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=10, y_mm=20, rotation_deg=0),
                body_size_mm=SizeMm(width=3.6, height=2.0),
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=-1.4, rel_y_mm=0.0, abs_x_mm=8.6, abs_y_mm=20.0),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=1.4, rel_y_mm=0.0, abs_x_mm=11.4, abs_y_mm=20.0),
                ],
                category_hint="DECOUPLING_CAP",
            ),
            ComponentInfo(
                primitive_id="c_hf",
                designator="C2",
                name="100nF",
                value="100nF",
                footprint="C0603",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=10, y_mm=10, rotation_deg=0),
                body_size_mm=SizeMm(width=1.8, height=1.0),
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=-0.7, rel_y_mm=0.0, abs_x_mm=9.3, abs_y_mm=10.0),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0.7, rel_y_mm=0.0, abs_x_mm=10.7, abs_y_mm=10.0),
                ],
                category_hint="DECOUPLING_CAP",
            ),
        ],
        nets=[
            NetInfo(name="3V3", net_type="POWER", pin_refs=["U1.1", "C1.1", "C2.1"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.2", "C1.2", "C2.2"]),
        ],
    )
    # Deliberately simulate a weak Agent listing bulk C1 FIRST and OMITTING small C2 completely!
    plan = LayoutPlan(
        iteration=1,
        design_rationale="Weak agent minimal plan missing C2 decoupling pairing",
        assembly_policy=AssemblyPolicy(placement_mode="SINGLE_SIDE_PREFERRED", primary_side="TOP"),
        via_policy=ViaPolicy(ground_pour_layers=["TOP", "BOTTOM"]),
        zones=[LayoutZone(zone_id="Z1", name="Core", role="MCU_CORE", board_region="CENTER", designators=["U1", "C1", "C2"])],
        decoupling_pairings=[
            DecouplingPairing(
                capacitor_designator="C1",
                target_ic_designator="U1",
                target_power_net="3V3",
                target_pin_numbers=["1"],
                preferred_side="NEAREST_PIN",
                max_distance_mm=5.0,
                priority="P0",
            )
        ],
    )
    leg = DeterministicLegalizer(profile=EngineeringProfile()).legalize(ctx, plan)
    assert leg.diagnostics.overlap_count == 0
    assert leg.diagnostics.out_of_board_count == 0
    # C2 (100nF) must be auto-discovered AND placed strictly closer to U1.1 than bulk C1 (100uF)!
    d_small = leg.diagnostics.decoupling_distances_mm["U1:C2"]
    d_bulk = leg.diagnostics.decoupling_distances_mm["U1:C1"]
    assert d_small < d_bulk, f"Expected 100nF C2 ({d_small}mm) closer to U1.1 than 100uF C1 ({d_bulk}mm)"


def test_legalizer_mechanical_overhang_for_usb_receptacle_keeps_pads_inside_and_xh254_inside() -> None:
    now = datetime.now(timezone.utc)
    # USB-A shroud extends -7.0mm past pins on -Y side; copper pins sit at y=0..+2.0
    usb_a = ComponentInfo(
        primitive_id="j_usb",
        designator="J2",
        name="USB3.0-A-FEMALE",
        footprint="USB3-A-TH",
        mount_type="THT",
        layer="TOP",
        current_pose=PoseMm(x_mm=25, y_mm=10, rotation_deg=0),
        body_size_mm=SizeMm(width=14.0, height=14.0),
        body_bounds_local_mm=(-7.0, -9.0, 7.0, 5.0),
        pins=[
            PinInfo(pad_number="1", net="VBUS_P1", rel_x_mm=-3.5, rel_y_mm=1.0, abs_x_mm=21.5, abs_y_mm=11.0, pad_width_mm=1.2, pad_height_mm=1.2, is_through_hole=True),
            PinInfo(pad_number="2", net="P1_DM", rel_x_mm=0.0, rel_y_mm=1.0, abs_x_mm=25.0, abs_y_mm=11.0, pad_width_mm=1.2, pad_height_mm=1.2, is_through_hole=True),
            PinInfo(pad_number="3", net="GND", rel_x_mm=3.5, rel_y_mm=1.0, abs_x_mm=28.5, abs_y_mm=11.0, pad_width_mm=1.2, pad_height_mm=1.2, is_through_hole=True),
        ],
        category_hint="INTERFACE_CONN",
        is_edge_candidate=True,
    )
    xh = ComponentInfo(
        primitive_id="j_xh",
        designator="J9",
        name="XH2.54-2P",
        footprint="CONN-TH_2P-P2.54_XH",
        mount_type="THT",
        layer="TOP",
        current_pose=PoseMm(x_mm=25, y_mm=30, rotation_deg=0),
        body_size_mm=SizeMm(width=7.5, height=5.8),
        body_bounds_local_mm=(-3.75, -2.9, 3.75, 2.9),
        pins=[
            PinInfo(pad_number="1", net="VBUS_P1", rel_x_mm=-1.27, rel_y_mm=0.0, abs_x_mm=23.73, abs_y_mm=30.0, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
            PinInfo(pad_number="2", net="GND", rel_x_mm=1.27, rel_y_mm=0.0, abs_x_mm=26.27, abs_y_mm=30.0, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
        ],
        category_hint="INTERFACE_CONN",
        is_edge_candidate=True,
    )
    ctx = BoardContext(
        project=ProjectMeta(name="overhang_test", project_path="x", project_uuid="u", board_name="B", pcb_uuid="p", parsed_at=now),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (50, 0), (50, 35), (0, 35)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=50, max_y=35, width=50, height=35),
        ),
        stackup=StackupInfo(copper_layer_count=2, layers=[]),
        design_rules=DesignRules(rule_config_name="Default", min_clearance_mm=0.15, min_trace_width_mm=0.15, min_via_drill_mm=0.3, min_via_diameter_mm=0.6),
        components=[usb_a, xh],
        nets=[NetInfo(name="VBUS_P1", net_type="POWER", pin_refs=["J2.1", "J9.1"]), NetInfo(name="GND", net_type="GROUND", pin_refs=["J2.3", "J9.2"])],
    )
    plan = LayoutPlan(
        iteration=1,
        design_rationale="Test realistic USB-A overhang vs XH2.54 stay-inside",
        assembly_policy=AssemblyPolicy(placement_mode="SINGLE_SIDE_PREFERRED", primary_side="TOP"),
        via_policy=ViaPolicy(ground_pour_layers=["TOP", "BOTTOM"]),
        zones=[LayoutZone(zone_id="Z1", name="IO", role="INTERFACE", board_region="SOUTH", designators=["J2", "J9"])],
        edge_locks=[
            EdgeLock(designator="J2", edge="SOUTH", order_along_edge=1, facing="OUTWARD", flush_to_edge=True),
            EdgeLock(designator="J9", edge="NORTH", order_along_edge=1, facing="OUTWARD", flush_to_edge=True),
        ],
    )
    leg = DeterministicLegalizer(profile=EngineeringProfile()).legalize(ctx, plan)
    assert leg.diagnostics.out_of_board_count == 0
    # USB-A bezel overhangs south edge (min_y < 0.0), while ALL copper pins stay strictly inside (y >= 0.45)!
    j2_pl = leg.placements["J2"]
    assert j2_pl.body_polygon.bounds[1] < -1.0, f"Expected USB-A bezel overhang past south edge, got {j2_pl.body_polygon.bounds}"
    for pt in j2_pl.pin_world_coords.values():
        assert pt[1] >= 0.45, f"USB-A copper pad leaked outside board edge: {pt}"
    # XH2.54 must stay 100% inside north edge (max_y <= 35.0)
    j9_pl = leg.placements["J9"]
    assert j9_pl.body_polygon.bounds[3] <= 35.01


def test_smart_silkscreen_port_labels_and_ep_guard_skips_smd_backside_caps() -> None:
    now = datetime.now(timezone.utc)
    j_host = ComponentInfo(
        primitive_id="j1",
        designator="J1",
        name="TYPE-C-24P",
        footprint="USB-C-24P",
        mount_type="MIXED",
        layer="TOP",
        current_pose=PoseMm(x_mm=5, y_mm=20, rotation_deg=0),
        body_size_mm=SizeMm(width=9.0, height=9.0),
        pins=[PinInfo(pad_number="A4", net="VBUS_HOST_RAW", rel_x_mm=0, rel_y_mm=0, abs_x_mm=5, abs_y_mm=20)],
        category_hint="INTERFACE_CONN",
        is_edge_candidate=True,
    )
    j_aux = ComponentInfo(
        primitive_id="j6",
        designator="J6",
        name="TYPE-C-6P",
        footprint="USB-C-6P",
        mount_type="MIXED",
        layer="TOP",
        current_pose=PoseMm(x_mm=15, y_mm=35, rotation_deg=0),
        body_size_mm=SizeMm(width=9.0, height=7.0),
        pins=[PinInfo(pad_number="A4", net="VBUS_AUX_RAW", rel_x_mm=0, rel_y_mm=0, abs_x_mm=15, abs_y_mm=35)],
        category_hint="INTERFACE_CONN",
        is_edge_candidate=True,
    )
    assert infer_port_function_label(j_host) == "HOST"
    assert infer_port_function_label(j_aux) == "5V IN"

    # Verify smart EP opposite-layer guard skips _ZP_EP_BACK_NOWIRES when pure-SMD EP has backside cap under it
    u1_ep = ComponentInfo(
        primitive_id="u1",
        designator="U1",
        name="GL3510",
        footprint="QFN-64",
        mount_type="SMD",
        layer="TOP",
        current_pose=PoseMm(x_mm=25, y_mm=20, rotation_deg=0),
        body_size_mm=SizeMm(width=8.0, height=8.0),
        pins=[
            PinInfo(pad_number="1", net="+1V2", rel_x_mm=-3.8, rel_y_mm=0.0, abs_x_mm=21.2, abs_y_mm=20.0),
            PinInfo(pad_number="65", net="GND", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=25.0, abs_y_mm=20.0, pad_width_mm=5.4, pad_height_mm=5.4, is_through_hole=False),
        ],
        category_hint="MCU",
    )
    c_back = ComponentInfo(
        primitive_id="c12",
        designator="C12",
        name="100nF",
        value="100nF",
        footprint="C0402",
        mount_type="SMD",
        layer="BOTTOM",
        current_pose=PoseMm(x_mm=25, y_mm=20, rotation_deg=0),
        body_size_mm=SizeMm(width=1.4, height=0.9),
        pins=[
            PinInfo(pad_number="1", net="+1V2", rel_x_mm=-0.5, rel_y_mm=0.0, abs_x_mm=24.5, abs_y_mm=20.0),
            PinInfo(pad_number="2", net="GND", rel_x_mm=0.5, rel_y_mm=0.0, abs_x_mm=25.5, abs_y_mm=20.0),
        ],
        category_hint="DECOUPLING_CAP",
    )
    ctx_ep = BoardContext(
        project=ProjectMeta(name="ep_test", project_path="x", project_uuid="u", board_name="B", pcb_uuid="p", parsed_at=now),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (50, 0), (50, 40), (0, 40)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=50, max_y=40, width=50, height=40),
        ),
        stackup=StackupInfo(copper_layer_count=4, layers=[]),
        design_rules=DesignRules(rule_config_name="Default", min_clearance_mm=0.15, min_trace_width_mm=0.15, min_via_drill_mm=0.3, min_via_diameter_mm=0.6),
        components=[u1_ep, c_back, j_host],
        nets=[
            NetInfo(name="+1V2", net_type="POWER", pin_refs=["U1.1", "C12.1"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.65", "C12.2"]),
            NetInfo(name="VBUS_HOST_RAW", net_type="POWER", pin_refs=["J1.A4"]),
        ],
    )
    prof = EngineeringProfile()
    plan_ep = LayoutPlan(
        iteration=1,
        design_rationale="4L backside cap under pure SMD EP",
        assembly_policy=AssemblyPolicy(placement_mode="DOUBLE_SIDE_ALLOWED", primary_side="TOP"),
        via_policy=ViaPolicy(ground_pour_layers=["TOP", "INNER_1", "BOTTOM"]),
        zones=[LayoutZone(zone_id="Z1", name="Core", role="MCU_CORE", board_region="CENTER", designators=["U1", "C12", "J1"])],
        edge_locks=[EdgeLock(designator="J1", edge="WEST", order_along_edge=1, facing="OUTWARD", flush_to_edge=True)],
        decoupling_pairings=[
            DecouplingPairing(
                capacitor_designator="C12",
                target_ic_designator="U1",
                target_power_net="+1V2",
                target_pin_numbers=["1"],
                preferred_side="BACKSIDE_UNDER_IC",
                max_distance_mm=3.0,
                priority="P0",
            )
        ],
    )
    leg_ep = DeterministicLegalizer(profile=prof).legalize(ctx_ep, plan_ep)
    assert leg_ep.placements["C12"].layer == "BOTTOM"
    v2_ep = build_v2_geometry_bundle(ctx_ep, leg_ep, plan_ep, compute_power_net_plans(ctx_ep, plan_ep, prof), prof)
    assert all(not ko.name.startswith("_ZP_EP_BACK_NOWIRES_U1") for ko in v2_ep.crystal_keepouts)

    silk_ep = build_silkscreen_plan(ctx_ep, leg_ep, v2_ep, prof)
    assert any(lbl.text == "HOST" and lbl.header_designator == "J1" for lbl in silk_ep.port_labels)
    # No visible silkscreen box may overlap another component's body on the same layer
    u1_body = leg_ep.placements["U1"].body_polygon
    for d in silk_ep.designators:
        if d.visible and d.layer_id == 3 and d.designator != "U1":
            tb = silkscreen_box_polygon(d.x_mm, d.y_mm, d.text, d.font_size_mm, d.rotation_deg)
            assert not tb.intersects(u1_body), f"{d.designator} silkscreen covered by U1 body!"


def test_legalizer_snaps_diff_pair_ac_coupling_twins_side_by_side() -> None:
    now = datetime.now(timezone.utc)
    ctx = BoardContext(
        project=ProjectMeta(name="diff_twin_test", project_path="x", project_uuid="u", board_name="B", pcb_uuid="p", parsed_at=now),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (50, 0), (50, 35), (0, 35)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=50, max_y=35, width=50, height=35),
        ),
        stackup=StackupInfo(copper_layer_count=4, layers=[]),
        design_rules=DesignRules(
            rule_config_name="Default",
            min_clearance_mm=0.15,
            min_trace_width_mm=0.127,
            min_via_drill_mm=0.3,
            min_via_diameter_mm=0.5,
            diff_pairs=[DiffPairSpec(name="P1_SSTX", pos_net="P1_SSTX_P", neg_net="P1_SSTX_N")],
        ),
        components=[
            ComponentInfo(
                primitive_id="u1",
                designator="U1",
                name="HUB",
                footprint="QFN-16",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=25, y_mm=18, rotation_deg=0),
                body_size_mm=SizeMm(width=4.0, height=4.0),
                pins=[
                    PinInfo(pad_number="1", net="P1_SSTX_P_IC", rel_x_mm=2.0, rel_y_mm=0.5, abs_x_mm=27.0, abs_y_mm=18.5),
                    PinInfo(pad_number="2", net="P1_SSTX_N_IC", rel_x_mm=2.0, rel_y_mm=-0.5, abs_x_mm=27.0, abs_y_mm=17.5),
                    PinInfo(pad_number="3", net="GND", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=25.0, abs_y_mm=18.0),
                    PinInfo(pad_number="4", net="+3V3", rel_x_mm=-2.0, rel_y_mm=0.0, abs_x_mm=23.0, abs_y_mm=18.0),
                ],
                category_hint="MCU",
            ),
            ComponentInfo(
                primitive_id="c1",
                designator="C1",
                name="100nF",
                value="100nF",
                footprint="C0402",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=10, y_mm=10, rotation_deg=0),
                body_size_mm=SizeMm(width=1.4, height=0.9),
                pins=[
                    PinInfo(pad_number="1", net="P1_SSTX_P_IC", rel_x_mm=-0.5, rel_y_mm=0.0, abs_x_mm=9.5, abs_y_mm=10.0),
                    PinInfo(pad_number="2", net="P1_SSTX_P", rel_x_mm=0.5, rel_y_mm=0.0, abs_x_mm=10.5, abs_y_mm=10.0),
                ],
                category_hint="PASSIVE",
            ),
            ComponentInfo(
                primitive_id="c2",
                designator="C2",
                name="100nF",
                value="100nF",
                footprint="C0402",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=40, y_mm=30, rotation_deg=0),
                body_size_mm=SizeMm(width=1.4, height=0.9),
                pins=[
                    PinInfo(pad_number="1", net="P1_SSTX_N_IC", rel_x_mm=-0.5, rel_y_mm=0.0, abs_x_mm=39.5, abs_y_mm=30.0),
                    PinInfo(pad_number="2", net="P1_SSTX_N", rel_x_mm=0.5, rel_y_mm=0.0, abs_x_mm=40.5, abs_y_mm=30.0),
                ],
                category_hint="PASSIVE",
            ),
        ],
        nets=[
            NetInfo(name="P1_SSTX_P", net_type="DIFF", pin_refs=["C1.2"]),
            NetInfo(name="P1_SSTX_N", net_type="DIFF", pin_refs=["C2.2"]),
            NetInfo(name="P1_SSTX_P_IC", net_type="DIFF", pin_refs=["U1.1", "C1.1"]),
            NetInfo(name="P1_SSTX_N_IC", net_type="DIFF", pin_refs=["U1.2", "C2.1"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.3"]),
            NetInfo(name="+3V3", net_type="POWER", pin_refs=["U1.4"]),
        ],
    )
    from src.schemas.layout_plan import ProximityGroup

    plan = LayoutPlan(
        iteration=1,
        design_rationale="Verify diff AC coupling caps C1 & C2 snap side-by-side",
        assembly_policy=AssemblyPolicy(placement_mode="SINGLE_SIDE_PREFERRED", primary_side="TOP"),
        via_policy=ViaPolicy(ground_pour_layers=["TOP", "INNER_1", "BOTTOM"]),
        zones=[LayoutZone(zone_id="Z1", name="Core", role="MCU_CORE", board_region="CENTER", designators=["U1", "C1", "C2"])],
        proximity_groups=[ProximityGroup(group_id="PG1", anchor_designator="U1", member_designators=["C1", "C2"], max_radius_mm=10.0, reason="AC caps")],
    )
    leg = DeterministicLegalizer(profile=EngineeringProfile()).legalize(ctx, plan)
    p1, p2 = leg.placements["C1"], leg.placements["C2"]
    dist = math.hypot(p1.x_mm - p2.x_mm, p1.y_mm - p2.y_mm)
    assert p1.layer == p2.layer
    assert dist <= 2.2, f"Expected diff-pair AC-coupling twins C1 & C2 side-by-side (<=2.2mm), got {dist:.2f}mm"
    assert abs((p1.rotation_deg - p2.rotation_deg) % 180.0) < 1e-3


