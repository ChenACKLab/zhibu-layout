"""Unit tests for ZonePilot V2-M1: IPC+Pad power calculator, EngineeringProfile, Legalizer V2, and V2 geometry."""

from __future__ import annotations

from datetime import datetime, timezone

from shapely.geometry import Point

from src.engine import (
    DeterministicLegalizer,
    build_v2_geometry_bundle,
    compute_ipc_trace_width_mm,
    compute_pad_safe_escape_mm,
    compute_power_net_plans,
)
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas import EngineeringProfile, load_engineering_profile
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentInfo,
    DesignRules,
    EdaMeta,
    MountingHole,
    NetInfo,
    PinInfo,
    PoseMm,
    ProjectMeta,
    SizeMm,
    StackupInfo,
    StackupLayer,
)
from src.schemas.layout_plan import (
    AssemblyPolicy,
    EdgeLock,
    LayoutPlan,
    LayoutZone,
    PowerDeliveryDirective,
    ViaPolicy,
)
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_ipc_trace_width_scales_with_current_oz_and_layer() -> None:
    w_05 = compute_ipc_trace_width_mm(0.5, copper_oz=1.0, temp_rise_c=10.0, is_internal=False)
    w_15 = compute_ipc_trace_width_mm(1.5, copper_oz=1.0, temp_rise_c=10.0, is_internal=False)
    w_30 = compute_ipc_trace_width_mm(3.0, copper_oz=1.0, temp_rise_c=10.0, is_internal=False)
    w_15_2oz = compute_ipc_trace_width_mm(1.5, copper_oz=2.0, temp_rise_c=10.0, is_internal=False)
    w_15_inner = compute_ipc_trace_width_mm(1.5, copper_oz=1.0, temp_rise_c=10.0, is_internal=True)

    assert 0.10 < w_05 < w_15 < w_30
    assert 0.45 < w_15 < 0.65
    assert w_30 > 1.2
    assert abs(w_15_2oz - w_15 / 2.0) < 0.01
    assert w_15_inner > w_15 * 2.0


def test_pad_safe_escape_and_user_profile_pad_connection_modes() -> None:
    lqfp_pin = PinInfo(
        pad_number="9", net="3V3", rel_x_mm=0, rel_y_mm=0, abs_x_mm=0, abs_y_mm=0,
        pad_width_mm=0.30, pad_height_mm=1.20, min_adj_pitch_mm=0.50,
    )
    sot223_pin = PinInfo(
        pad_number="3", net="VBUS", rel_x_mm=0, rel_y_mm=0, abs_x_mm=0, abs_y_mm=0,
        pad_width_mm=1.15, pad_height_mm=1.60, min_adj_pitch_mm=2.30,
    )
    _, esc_lqfp = compute_pad_safe_escape_mm(lqfp_pin, min_clearance_mm=0.152, min_trace_width_mm=0.152)
    _, esc_sot = compute_pad_safe_escape_mm(sot223_pin, min_clearance_mm=0.152, min_trace_width_mm=0.152)
    assert abs(esc_lqfp - 0.30) < 0.01
    assert abs(esc_sot - 1.15) < 0.01

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.power_delivery_plan = [
        PowerDeliveryDirective(
            net_name="VBUS",
            expected_current_a=2.5,
            preferred_carrier="AUTO",
            pour_anchor_designators=["J1", "U1"],
        )
    ]

    # Auto mode: 2.5A >= 2.0A threshold -> DIRECT_CONNECT + LOCAL_COPPER_POUR
    prof_auto = load_engineering_profile()
    plans_auto = {p.net_name: p for p in compute_power_net_plans(ctx, plan, prof_auto)}
    assert plans_auto["VBUS"].delivery_mode == "LOCAL_COPPER_POUR"
    assert plans_auto["VBUS"].pad_connection_mode == "DIRECT_CONNECT"
    assert plans_auto["VBUS"].trunk_width_mm >= 0.8

    # Engineer overrides to thermal_relief globally -> strictly honored!
    prof_th = EngineeringProfile()
    prof_th.electrical.power_pad_connection = "thermal_relief"
    plans_th = {p.net_name: p for p in compute_power_net_plans(ctx, plan, prof_th)}
    assert plans_th["VBUS"].pad_connection_mode == "THERMAL_RELIEF"


def test_legalizer_v2_keeps_elongated_pin_header_parallel_to_east_edge() -> None:
    # 1x4P pin header whose unrotated local footprint is horizontal (width=10.2mm > height=2.6mm)
    j2_pins = [
        PinInfo(pad_number=str(i + 1), net=f"SIG{i+1}", rel_x_mm=-3.81 + i * 2.54, rel_y_mm=0.0,
                abs_x_mm=10.0 + i * 2.54, abs_y_mm=15.0, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True)
        for i in range(4)
    ]
    ctx = BoardContext(
        project=ProjectMeta(
            name="header_orient_test", project_path="E:/t.eprj3", project_uuid="p1",
            board_name="B1", pcb_uuid="pcb1", parsed_at=datetime.now(timezone.utc),
        ),
        eda_meta=EdaMeta(cli_version="4.1.128", run_mode="ONLINE", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (46, 0), (46, 34), (0, 34)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=46, max_y=34, width=46, height=34),
            mounting_holes=[
                MountingHole(id="H1", x_mm=3.5, y_mm=3.5, drill_diameter_mm=3.2, keepout_radius_mm=2.8),
                MountingHole(id="H2", x_mm=42.5, y_mm=3.5, drill_diameter_mm=3.2, keepout_radius_mm=2.8),
                MountingHole(id="H3", x_mm=42.5, y_mm=30.5, drill_diameter_mm=3.2, keepout_radius_mm=2.8),
                MountingHole(id="H4", x_mm=3.5, y_mm=30.5, drill_diameter_mm=3.2, keepout_radius_mm=2.8),
            ],
        ),
        stackup=StackupInfo(copper_layer_count=2, layers=[StackupLayer(layer_id=1, name="TOP", type="SIGNAL")]),
        design_rules=DesignRules(
            rule_config_name="Default", min_clearance_mm=0.152, min_trace_width_mm=0.152,
            min_via_drill_mm=0.3, min_via_diameter_mm=0.6,
        ),
        components=[
            ComponentInfo(
                primitive_id="j2", designator="J2", name="HDR_1x4", footprint="HDR-TH_4P-P2.54",
                mount_type="THT", layer="TOP", current_pose=PoseMm(x_mm=20, y_mm=17, rotation_deg=0),
                body_size_mm=SizeMm(width=10.2, height=2.6), pins=j2_pins,
                category_hint="INTERFACE_CONN", is_edge_candidate=True,
            ),
        ],
        nets=[NetInfo(name=f"SIG{i+1}", net_type="SIGNAL", pin_refs=[f"J2.{i+1}"]) for i in range(4)],
    )
    plan = LayoutPlan(
        iteration=1,
        design_rationale="Verify J2 long axis stays parallel to EAST edge.",
        assembly_policy=AssemblyPolicy(placement_mode="SINGLE_SIDE_PREFERRED", primary_side="TOP"),
        via_policy=ViaPolicy(ground_pour_layers=["TOP", "BOTTOM"]),
        zones=[LayoutZone(zone_id="Z1", name="IO", role="INTERFACE", board_region="EAST", designators=["J2"])],
        edge_locks=[EdgeLock(designator="J2", edge="EAST", order_along_edge=1, facing="OUTWARD", flush_to_edge=True)],
    )
    leg = DeterministicLegalizer(profile=load_engineering_profile()).legalize(ctx, plan)
    j2_poly = leg.placements["J2"].body_polygon
    minx, miny, maxx, maxy = j2_poly.bounds
    assert (maxy - miny) > (maxx - minx) * 2.0, "J2 pin header on EAST edge must stand vertically parallel to edge!"
    assert (46.0 - maxx) <= 1.2, "J2 must be flush to EAST edge!"


def test_v2_geometry_crystal_keepout_via_fence_and_zero_via_in_pad() -> None:
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Add crystal Y1 + load caps C6/C7
    ctx.components.extend(
        [
            ComponentInfo(
                primitive_id="y1", designator="Y1", name="16MHz", footprint="SMD-3225_4P",
                mount_type="SMD", layer="TOP", current_pose=PoseMm(x_mm=20, y_mm=24, rotation_deg=0),
                body_size_mm=SizeMm(width=3.4, height=2.7),
                pins=[
                    PinInfo(pad_number="1", net="OSC_IN", rel_x_mm=-1.1, rel_y_mm=-0.8, abs_x_mm=18.9, abs_y_mm=23.2, pad_width_mm=1.0, pad_height_mm=0.9),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=1.1, rel_y_mm=-0.8, abs_x_mm=21.1, abs_y_mm=23.2, pad_width_mm=1.0, pad_height_mm=0.9),
                    PinInfo(pad_number="3", net="OSC_OUT", rel_x_mm=1.1, rel_y_mm=0.8, abs_x_mm=21.1, abs_y_mm=24.8, pad_width_mm=1.0, pad_height_mm=0.9),
                    PinInfo(pad_number="4", net="GND", rel_x_mm=-1.1, rel_y_mm=0.8, abs_x_mm=18.9, abs_y_mm=24.8, pad_width_mm=1.0, pad_height_mm=0.9),
                ],
                category_hint="CRYSTAL",
            ),
            ComponentInfo(
                primitive_id="c6", designator="C6", name="22pF", footprint="C0603",
                mount_type="SMD", layer="TOP", current_pose=PoseMm(x_mm=16, y_mm=24, rotation_deg=0),
                body_size_mm=SizeMm(width=2.2, height=1.2),
                pins=[
                    PinInfo(pad_number="1", net="OSC_IN", rel_x_mm=-0.8, rel_y_mm=0.0, abs_x_mm=15.2, abs_y_mm=24.0, pad_width_mm=0.8, pad_height_mm=0.9),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0.8, rel_y_mm=0.0, abs_x_mm=16.8, abs_y_mm=24.0, pad_width_mm=0.8, pad_height_mm=0.9),
                ],
                category_hint="PASSIVE",
            ),
        ]
    )
    ctx.nets.extend(
        [
            NetInfo(name="OSC_IN", net_type="CLOCK", pin_refs=["Y1.1", "C6.1"]),
            NetInfo(name="OSC_OUT", net_type="CLOCK", pin_refs=["Y1.3"]),
        ]
    )

    profile = load_engineering_profile()
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    pwr_plans = compute_power_net_plans(ctx, plan, profile)
    bundle = build_v2_geometry_bundle(ctx, leg, plan, pwr_plans, profile)

    # Crystal TOP NO_POURS (7) + BOTTOM NO_WIRES (5) must both be generated
    assert any(k.layer_id == 1 and 7 in k.rule_types for k in bundle.crystal_keepouts)
    assert any(k.layer_id == 2 and 5 in k.rule_types for k in bundle.crystal_keepouts)

    # Crystal GND Via Fence & Decoupling GND return vias must exist
    assert len(bundle.crystal_fence_vias) >= 4
    roles = [v.role for v in bundle.stage1_vias]
    assert roles.count("DECOUPLING_GND") >= 1
    assert len(bundle.stitching_via_candidates) >= 4

    # Strict zero via-in-SMD-pad check across ALL generated vias
    comp_map = {c.designator: c for c in ctx.components}
    all_vias = bundle.stage1_vias + bundle.crystal_fence_vias + bundle.stitching_via_candidates
    for v in all_vias:
        vdisk = Point(v.x_mm, v.y_mm).buffer(v.diameter_mm * 0.5)
        for des, pl in leg.placements.items():
            for pin in comp_map[des].pins:
                pt = pl.pin_world_coords.get(pin.pad_number)
                if not pt:
                    continue
                prad = max(pin.pad_width_mm or 0.6, pin.pad_height_mm or 0.6) * 0.5
                assert not vdisk.intersects(Point(pt[0], pt[1]).buffer(prad)), (
                    f"Via ({v.role}) collided with pad {des}.{pin.pad_number}!"
                )
