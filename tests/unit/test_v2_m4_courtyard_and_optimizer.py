"""TDD tests for V2-M4 layout quality upgrades:
  1. True asymmetric footprint local courtyard extraction from JLCEDA `.elib` / `.elibu` Layer 48 + Silkscreen + Pads
  2. Zero overhang & zero body overlap for asymmetric connectors (e.g. XH2.54-6PWZ, SW-TH_SS-12D11L5)
  3. Multi-start deterministic placement optimizer (untwists IC orientation to minimize weighted HPWL & crossings)
  4. Silkscreen avoids true asymmetric component plastic housings
"""

from __future__ import annotations

import base64
import io
import json
import zipfile

from shapely.geometry import Polygon

from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan, silkscreen_box_polygon
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import ComponentInfo, NetInfo, PinInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import AssemblyPolicy, EdgeLock, LayoutPlan, LayoutZone, ViaPolicy
from tests.unit.test_knowledge_funnel import _make_sample_context


def _make_mock_xh254_elib_bytes() -> bytes:
    """Build a minimal valid JLCEDA `.elib` zip matching real XH2.54-6PWZ Layer-48 + PAD records."""
    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp-xh254"}|',
        '{"type":"LAYER","ticket":2}||{"layerId":48,"layerType":"COMPONENT_SHAPE"}|',
        '{"type":"POLY","ticket":3}||{"layerId":48,"width":2,"path":[-344.49,-288.188,"L",-344.49,-12.598,344.4875,-12.598,344.4875,-288.188,-344.49,-288.188],"polyType":"NORMAL"}|',
        '{"type":"PAD","ticket":4}||{"layerId":12,"num":"1","centerX":-246.067,"centerY":0.0,"defaultPad":{"padType":"RECT","width":60,"height":60}}|',
        '{"type":"PAD","ticket":5}||{"layerId":12,"num":"6","centerX":246.067,"centerY":0.0,"defaultPad":{"padType":"ELLIPSE","width":60,"height":60}}|',
        # Layer 49 pin-1 dot mark or far Layer 13 document note must NOT blow up courtyard bounds
        '{"type":"POLY","ticket":6}||{"layerId":13,"width":2,"path":[-900,-900,"L",900,900]}|',
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ProLib_test.elibu", "\n".join(lines).encode("utf-8"))
        zf.writestr("footprint2.json", json.dumps({"footprints": {"fp-xh254": {}}}).encode("utf-8"))
    return buf.getvalue()


def test_extract_footprint_local_bbox_mm_parses_asymmetric_layer48_and_pads() -> None:
    from src.parser.board_parser import extract_footprint_local_bbox_mm

    elib = _make_mock_xh254_elib_bytes()
    bounds = extract_footprint_local_bbox_mm(elib)
    assert bounds is not None
    min_x, min_y, max_x, max_y = bounds
    # 344.49 mil = 8.750 mm; -288.188 mil = -7.320 mm; pad top = +30 mil = +0.762 mm
    assert abs(min_x - (-8.75)) < 0.08
    assert abs(max_x - 8.75) < 0.08
    assert abs(min_y - (-7.32)) < 0.08
    assert abs(max_y - 0.76) < 0.08


def test_normalize_raw_board_populates_body_bounds_local_mm_from_footprint_files() -> None:
    from src.parser.board_parser import normalize_raw_board

    elib_b64 = base64.b64encode(_make_mock_xh254_elib_bytes()).decode("ascii")
    raw = {
        "project": {"name": "AsymTest", "uuid": "u1", "boardName": "Board1", "pcbUuid": "p1"},
        "canvasOrigin": {"offsetX": 0, "offsetY": 0},
        "copperLayerCount": 2,
        "allLayers": [],
        "outlinePolylines": [{"id": "o1", "polygon": ["R", 0, 2000, 2000, 2000, 0, 0]}],
        "outlineLines": [],
        "footprintFiles": {"fp-xh254": elib_b64},
        "components": [
            {
                "primitiveId": "c_u8",
                "designator": "U8",
                "name": "XH2.54-6P",
                "footprint": "CONN-TH_6P-P2.50_ZX-XH2.54-6PWZ",
                "footprintUuid": "fp-xh254",
                "layer": 1,
                "x": 500.0,
                "y": 500.0,
                "rotation": 0.0,
                "pins": [
                    {"padNumber": "1", "net": "AO1", "x": 254.0, "y": 500.0, "layer": 12, "hole": {"width": 39.4}, "pad": [60, 60]},
                    {"padNumber": "6", "net": "AO2", "x": 746.0, "y": 500.0, "layer": 12, "hole": {"width": 39.4}, "pad": [60, 60]},
                ],
            }
        ],
        "pads": [],
        "keepouts": [],
        "netClasses": [],
        "diffPairs": [],
        "equalLengthGroups": [],
        "schematics": [],
    }
    ctx = normalize_raw_board(raw, project_path="cloud:u1", cli_version="4.1.128", run_mode="ONLINE")
    u8 = next(c for c in ctx.components if c.designator == "U8")
    assert u8.body_bounds_local_mm is not None
    min_x, min_y, max_x, max_y = u8.body_bounds_local_mm
    assert min_y < -6.5 and max_y < 1.2
    assert u8.body_size_mm.width > 17.0
    assert u8.body_size_mm.height > 7.8


def test_legalizer_keeps_asymmetric_north_edge_connector_inside_board_with_zero_overlap() -> None:
    """Asymmetric XH2.54-6P locked on NORTH edge must sit 100% inside board outline (zero overhang!)
    and leave zero overlap with nearby interior components."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Add asymmetric XH2.54-6P connector U8 with real local bounds (-8.75, -7.32, +8.75, +0.76)
    ctx.components.append(
        ComponentInfo(
            primitive_id="c_u8",
            designator="U8",
            name="XH2.54-6P",
            footprint="CONN-TH_6P-P2.50_ZX-XH2.54-6PWZ",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=28.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=17.5, height=8.08),
            body_bounds_local_mm=(-8.75, -7.32, 8.75, 0.76),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
            pins=[
                PinInfo(pad_number="1", net="3V3", rel_x_mm=-6.25, rel_y_mm=0.0, abs_x_mm=18.75, abs_y_mm=28.0, is_through_hole=True),
                PinInfo(pad_number="2", net="GND", rel_x_mm=6.25, rel_y_mm=0.0, abs_x_mm=31.25, abs_y_mm=28.0, is_through_hole=True),
            ],
        )
    )
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    # Add U8 to a NORTH zone and lock U8 flush on NORTH edge
    plan.zones.append(LayoutZone(zone_id="Z_CONN_N", name="North Motor Header", role="INTERFACE", board_region="NORTH", designators=["U8"]))
    plan.edge_locks.append(EdgeLock(designator="U8", edge="NORTH", facing="OUTWARD", flush_to_edge=True, order_along_edge=1))

    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    assert leg.diagnostics.out_of_board_count == 0
    assert leg.diagnostics.overlap_count == 0

    u8_pl = leg.placements["U8"]
    board_poly = Polygon(ctx.board.outline_polygon_mm)
    assert board_poly.buffer(0.01).covers(u8_pl.body_polygon), (
        f"U8 asymmetric body sticks outside board outline! body={u8_pl.body_polygon.bounds}, board={board_poly.bounds}"
    )
    # Shroud should face NORTH (rot=180) so pins sit inward and plug faces outward!
    assert round(u8_pl.rotation_deg) % 360 == 180

    # Silkscreen of other parts must NOT land inside U8's true plastic shroud!
    v2 = build_v2_geometry_bundle(ctx, leg, plan, compute_power_net_plans(ctx, plan, profile), profile)
    silk = build_silkscreen_plan(ctx, leg, v2, profile)
    for spec in silk.designators:
        if spec.designator == "U8":
            continue
        tb = silkscreen_box_polygon(spec.x_mm, spec.y_mm, spec.text, spec.font_size_mm, spec.rotation_deg)
        assert not tb.intersects(u8_pl.body_polygon), (
            f"Designator {spec.designator} landed inside U8's true plastic housing!"
        )


def test_multistart_legalizer_untwists_core_ic_orientation_to_minimize_hpwl_and_crossings() -> None:
    """When an IC has NORTH-bound nets on its default -Y edge and SOUTH-bound nets on its default +Y edge,
    the multi-start deterministic optimizer must rotate the IC by 180° to untwist the bus."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)

    # Clear extra parts and build a clean 3-part NORTH-IC-SOUTH bus test on the same 50x34mm board
    ctx.components = [
        ComponentInfo(
            primitive_id="c_north",
            designator="J_N",
            name="HDR-2P-N",
            footprint="HDR-2P",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=30.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=6.0, height=3.0),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
            pins=[
                PinInfo(pad_number="1", net="MOT_A", rel_x_mm=-1.27, rel_y_mm=0.0, abs_x_mm=23.73, abs_y_mm=30.0, is_through_hole=True),
                PinInfo(pad_number="2", net="MOT_B", rel_x_mm=1.27, rel_y_mm=0.0, abs_x_mm=26.27, abs_y_mm=30.0, is_through_hole=True),
            ],
        ),
        ComponentInfo(
            primitive_id="c_south",
            designator="J_S",
            name="HDR-2P-S",
            footprint="HDR-2P",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=4.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=6.0, height=3.0),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
            pins=[
                PinInfo(pad_number="1", net="PWM_A", rel_x_mm=-1.27, rel_y_mm=0.0, abs_x_mm=23.73, abs_y_mm=4.0, is_through_hole=True),
                PinInfo(pad_number="2", net="PWM_B", rel_x_mm=1.27, rel_y_mm=0.0, abs_x_mm=26.27, abs_y_mm=4.0, is_through_hole=True),
            ],
        ),
        # Core IC U_DRV: at rot=0°, MOT_A/MOT_B are on -Y (SOUTH) and PWM_A/PWM_B are on +Y (NORTH) -> TWISTED!
        # Rotating 180° aligns MOT_A/MOT_B to +Y (NORTH) and PWM_A/PWM_B to -Y (SOUTH)!
        ComponentInfo(
            primitive_id="c_drv",
            designator="U_DRV",
            name="TB6612FNG",
            footprint="SSOP-24",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=25.0, y_mm=17.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=8.6, height=7.6),
            category_hint="MCU",
            pins=[
                PinInfo(pad_number="1", net="MOT_A", rel_x_mm=2.0, rel_y_mm=-3.5, abs_x_mm=27.0, abs_y_mm=13.5),
                PinInfo(pad_number="2", net="MOT_B", rel_x_mm=-2.0, rel_y_mm=-3.5, abs_x_mm=23.0, abs_y_mm=13.5),
                PinInfo(pad_number="3", net="PWM_A", rel_x_mm=2.0, rel_y_mm=3.5, abs_x_mm=27.0, abs_y_mm=20.5),
                PinInfo(pad_number="4", net="PWM_B", rel_x_mm=-2.0, rel_y_mm=3.5, abs_x_mm=23.0, abs_y_mm=20.5),
            ],
        ),
    ]
    ctx.nets = [
        NetInfo(name="MOT_A", net_type="POWER", pin_refs=["J_N.1", "U_DRV.1"]),
        NetInfo(name="MOT_B", net_type="POWER", pin_refs=["J_N.2", "U_DRV.2"]),
        NetInfo(name="PWM_A", net_type="SIGNAL", pin_refs=["J_S.1", "U_DRV.3"]),
        NetInfo(name="PWM_B", net_type="SIGNAL", pin_refs=["J_S.2", "U_DRV.4"]),
    ]

    plan = LayoutPlan(
        iteration=1,
        design_rationale="Test multi-start IC untwisting",
        assembly_policy=AssemblyPolicy(placement_mode="SINGLE_SIDE_PREFERRED", primary_side="TOP"),
        via_policy=ViaPolicy(minimize_vias=True, ground_pour_layers=["TOP", "BOTTOM"]),
        zones=[
            LayoutZone(zone_id="Z_N", name="North Motor", role="INTERFACE", board_region="NORTH", designators=["J_N"]),
            LayoutZone(zone_id="Z_S", name="South PWM", role="INTERFACE", board_region="SOUTH", designators=["J_S"]),
            LayoutZone(zone_id="Z_C", name="Driver Core", role="MCU_CORE", board_region="CENTER", designators=["U_DRV"]),
        ],
        edge_locks=[
            EdgeLock(designator="J_N", edge="NORTH", facing="OUTWARD", flush_to_edge=True, order_along_edge=1),
            EdgeLock(designator="J_S", edge="SOUTH", facing="OUTWARD", flush_to_edge=True, order_along_edge=1),
        ],
    )

    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    assert leg.diagnostics.selected_candidate_index is not None
    assert leg.diagnostics.selected_hpwl_mm is not None
    # U_DRV MUST pick rot=180° so MOT_A/B pins sit at +Y (NORTH) and PWM_A/B sit at -Y (SOUTH)!
    u_pl = leg.placements["U_DRV"]
    assert u_pl.pin_world_coords["1"][1] > u_pl.pin_world_coords["3"][1]
    assert round(u_pl.rotation_deg) % 360 == 180


def test_asymmetric_slide_switch_on_east_edge_points_toggle_lever_outward_east() -> None:
    """SW-TH_SS-12D11L5 has its toggle lever protruding to +Y (+11.13mm vs -5.85mm).
    When locked on EAST edge, legalizer must orient +Y outward EAST (rot=270°) with zero overhang."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    ctx.components.append(
        ComponentInfo(
            primitive_id="c_sw2",
            designator="SW2",
            name="SS-12D11",
            footprint="SW-TH_SS-12D11L5",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=40.0, y_mm=17.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=15.8, height=16.98),
            body_bounds_local_mm=(-7.9, -5.85, 7.9, 11.13),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
            pins=[
                PinInfo(pad_number="1", net="VIN", rel_x_mm=-4.7, rel_y_mm=0.0, abs_x_mm=35.3, abs_y_mm=17.0, is_through_hole=True),
                PinInfo(pad_number="2", net="VBUS", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=40.0, abs_y_mm=17.0, is_through_hole=True),
            ],
        )
    )
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.zones.append(LayoutZone(zone_id="Z_SW", name="Power Switch", role="INTERFACE", board_region="EAST", designators=["SW2"]))
    plan.edge_locks.append(EdgeLock(designator="SW2", edge="EAST", facing="OUTWARD", flush_to_edge=True, order_along_edge=1))

    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    sw_pl = leg.placements["SW2"]
    board_poly = Polygon(ctx.board.outline_polygon_mm)
    assert board_poly.buffer(0.01).covers(sw_pl.body_polygon)
    # +Y toggle lever rotated by 270° points straight EAST (+X)!
    assert round(sw_pl.rotation_deg) % 360 == 270


def test_hbridge_ain1_ain2_stay_signal_not_analog_when_paired_with_bin_pwm() -> None:
    from src.parser.board_parser import normalize_raw_board

    raw = {
        "project": {"name": "MotorTest", "uuid": "u1", "boardName": "Board1", "pcbUuid": "p1"},
        "canvasOrigin": {"offsetX": 0, "offsetY": 0},
        "copperLayerCount": 4,
        "allLayers": [],
        "outlinePolylines": [{"id": "o1", "polygon": ["R", 0, 1000, 1000, 1000, 0, 0]}],
        "outlineLines": [],
        "components": [
            {
                "primitiveId": "u1",
                "designator": "U1",
                "name": "TB6612FNG",
                "footprint": "SSOP-24",
                "layer": 1,
                "x": 500.0,
                "y": 500.0,
                "rotation": 0.0,
                "pins": [
                    {"padNumber": "1", "net": "AIN1", "x": 450.0, "y": 500.0, "layer": 1},
                    {"padNumber": "2", "net": "AIN2", "x": 470.0, "y": 500.0, "layer": 1},
                    {"padNumber": "3", "net": "BIN1", "x": 490.0, "y": 500.0, "layer": 1},
                    {"padNumber": "4", "net": "PWMA", "x": 510.0, "y": 500.0, "layer": 1},
                    {"padNumber": "5", "net": "ADC_IN0", "x": 530.0, "y": 500.0, "layer": 1},
                ],
            }
        ],
        "pads": [],
        "keepouts": [],
        "netClasses": [],
        "diffPairs": [],
        "equalLengthGroups": [],
        "schematics": [],
    }
    ctx = normalize_raw_board(raw, project_path="cloud:u1", cli_version="4.1.128", run_mode="ONLINE")
    net_map = {n.name: n.net_type for n in ctx.nets}
    assert net_map["AIN1"] == "SIGNAL"
    assert net_map["AIN2"] == "SIGNAL"
    assert net_map["ADC_IN0"] == "ANALOG"


def test_evaluator_measures_edge_distance_from_true_rotated_housing_not_pin_origin() -> None:
    from src.evaluator.board_evaluator import _component_edge_distance_mm

    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Board bbox is [0..50] x [0..34]; asymmetric U8 on NORTH at y=26.08, rot=180 has outer edge at 26.08+7.32=33.40 -> 0.60mm from NORTH edge (34.0)!
    u8 = ComponentInfo(
        primitive_id="c_u8",
        designator="U8",
        name="XH2.54-6P",
        footprint="CONN-TH_6P-P2.50_ZX-XH2.54-6PWZ",
        mount_type="THT",
        layer="TOP",
        current_pose=PoseMm(x_mm=25.0, y_mm=26.08, rotation_deg=180.0),
        body_size_mm=SizeMm(width=17.5, height=8.07),
        body_bounds_local_mm=(-8.75, -7.32, 8.75, 0.75),
        category_hint="INTERFACE_CONN",
        is_edge_candidate=True,
    )
    comp_raw = {"x": 25.0 / 0.0254, "y": 26.08 / 0.0254, "rotation": 180.0}
    dist = _component_edge_distance_mm(comp_raw, u8, "NORTH", ctx)
    assert dist <= 0.70, f"Expected ~0.60mm from true outer housing edge, got {dist}mm"


