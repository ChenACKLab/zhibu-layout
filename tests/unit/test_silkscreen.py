"""TDD unit tests for B1 deterministic silkscreen legalizer (0 collisions, 0 upside-down text, header pinouts)."""

from __future__ import annotations

from shapely.geometry import Point, Polygon

from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.engineering_profile import EngineeringProfile
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_silkscreen_legalizer_eliminates_upside_down_and_pad_via_and_text_collisions() -> None:
    from src.engine.silkscreen import build_silkscreen_plan, silkscreen_box_polygon

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    legalized = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    power_plans = compute_power_net_plans(ctx, plan, profile)
    v2_geom = build_v2_geometry_bundle(ctx, legalized, plan, power_plans, profile)

    silk_plan = build_silkscreen_plan(ctx, legalized, v2_geom, profile)

    non_mounting = [c for c in ctx.components if c.category_hint != "MOUNTING"]
    assert len(silk_plan.designators) == len(non_mounting)

    board_poly = Polygon(ctx.board.outline_polygon_mm)
    allowed_rots = set(profile.silkscreen.allowed_rotations_deg)

    # Build obstacle geometry for independent verification
    pad_obs_by_layer: dict[int, list[Polygon]] = {3: [], 4: []}
    comp_map = {c.designator: c for c in ctx.components}
    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp:
            continue
        for pin in comp.pins:
            pt = placed.pin_world_coords.get(pin.pad_number)
            if not pt:
                continue
            rad = max(pin.pad_width_mm or 0.8, pin.pad_height_mm or 0.8) * 0.5 + 0.12
            disk = Point(pt[0], pt[1]).buffer(rad)
            if pin.is_through_hole:
                pad_obs_by_layer[3].append(disk)
                pad_obs_by_layer[4].append(disk)
            else:
                silk_lid = 4 if placed.layer == "BOTTOM" else 3
                pad_obs_by_layer[silk_lid].append(disk)

    hole_obs = [Point(h.x_mm, h.y_mm).buffer(h.drill_diameter_mm * 0.5 + 0.6) for h in ctx.board.mounting_holes]
    via_obs = [
        Point(v.x_mm, v.y_mm).buffer(v.diameter_mm * 0.5 + 0.10)
        for v in (v2_geom.stage1_vias + v2_geom.crystal_fence_vias)
    ]

    placed_boxes: dict[int, list[tuple[str, Polygon]]] = {3: [], 4: []}
    for item in silk_plan.designators:
        assert item.rotation_deg in allowed_rots, f"{item.designator} has forbidden rotation {item.rotation_deg}"
        assert item.font_size_mm == profile.silkscreen.designator_height_mm
        assert item.line_width_mm == profile.silkscreen.designator_line_width_mm
        assert item.layer_id in (3, 4)

        tb = silkscreen_box_polygon(
            item.x_mm, item.y_mm, item.text, item.font_size_mm, item.rotation_deg
        )
        assert board_poly.covers(tb), f"{item.designator} silkscreen protrudes outside board"
        for p_obs in pad_obs_by_layer[item.layer_id]:
            assert not tb.intersects(p_obs), f"{item.designator} silkscreen overlaps a pad"
        for h_obs in hole_obs:
            assert not tb.intersects(h_obs), f"{item.designator} silkscreen overlaps a mounting hole"
        for v_obs in via_obs:
            assert not tb.intersects(v_obs), f"{item.designator} silkscreen overlaps a via"
        for prev_name, prev_box in placed_boxes[item.layer_id]:
            assert not tb.intersects(prev_box), f"{item.designator} silkscreen overlaps {prev_name}"
        placed_boxes[item.layer_id].append((item.designator, tb))


def test_silkscreen_places_bottom_components_on_bottom_silkscreen_mirrored() -> None:
    from src.engine.silkscreen import build_silkscreen_plan

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=4)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    legalized = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    power_plans = compute_power_net_plans(ctx, plan, profile)
    v2_geom = build_v2_geometry_bundle(ctx, legalized, plan, power_plans, profile)

    silk_plan = build_silkscreen_plan(ctx, legalized, v2_geom, profile)
    by_des = {d.designator: d for d in silk_plan.designators}

    bottom_comps = [des for des, p in legalized.placements.items() if p.layer == "BOTTOM"]
    assert bottom_comps, "4-layer baseline sample should place at least one decoupling cap on BOTTOM"
    for des in bottom_comps:
        assert by_des[des].layer_id == 4
        assert by_des[des].mirror is True


def test_silkscreen_header_pinout_labels_abbreviate_cleanly_and_skip_fine_pitch_usb() -> None:
    from src.engine.silkscreen import abbreviate_pin_net_label, build_silkscreen_plan

    assert abbreviate_pin_net_label("UART_TXD") == "TX"
    assert abbreviate_pin_net_label("UART_RXD") == "RX"
    assert abbreviate_pin_net_label("SWDIO") == "DIO"
    assert abbreviate_pin_net_label("SWCLK") == "CLK"
    assert abbreviate_pin_net_label("VBUS") == "5V"
    assert abbreviate_pin_net_label("VBUS_PROT") == "5V"
    assert abbreviate_pin_net_label("3V3") == "3V3"
    assert abbreviate_pin_net_label("GND") == "GND"

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    legalized = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    power_plans = compute_power_net_plans(ctx, plan, profile)
    v2_geom = build_v2_geometry_bundle(ctx, legalized, plan, power_plans, profile)

    silk_plan = build_silkscreen_plan(ctx, legalized, v2_geom, profile)
    # J1 in sample context is MIXED USB-C (should NOT receive pinout spam)
    assert all(lbl.header_designator != "J1" for lbl in silk_plan.pinout_labels)
    # Every emitted pinout label must respect allowed rotations
    for lbl in silk_plan.pinout_labels:
        assert lbl.rotation_deg in profile.silkscreen.allowed_rotations_deg


def test_silkscreen_emits_collision_free_tht_header_pinouts_and_honors_disable_flag() -> None:
    from src.engine.silkscreen import build_silkscreen_plan, silkscreen_box_polygon
    from src.schemas.board_context import ComponentInfo, PinInfo, PoseMm, SizeMm

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Add a 2.54mm 4-pin THT UART header J2
    ctx.components.append(
        ComponentInfo(
            primitive_id="hdr_j2",
            designator="J2",
            name="HDR-1x4",
            footprint="HDR-TH_4P-P2.54",
            mount_type="THT",
            layer="TOP",
            current_pose=PoseMm(x_mm=34.0, y_mm=15.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=2.54, height=10.16),
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
            pins=[
                PinInfo(pad_number="1", net="VBUS", rel_x_mm=0.0, rel_y_mm=3.81, abs_x_mm=34.0, abs_y_mm=18.81, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                PinInfo(pad_number="2", net="GND", rel_x_mm=0.0, rel_y_mm=1.27, abs_x_mm=34.0, abs_y_mm=16.27, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                PinInfo(pad_number="3", net="UART_TXD", rel_x_mm=0.0, rel_y_mm=-1.27, abs_x_mm=34.0, abs_y_mm=13.73, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                PinInfo(pad_number="4", net="UART_RXD", rel_x_mm=0.0, rel_y_mm=-3.81, abs_x_mm=34.0, abs_y_mm=11.19, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
            ],
        )
    )
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    legalized = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    power_plans = compute_power_net_plans(ctx, plan, profile)
    v2_geom = build_v2_geometry_bundle(ctx, legalized, plan, power_plans, profile)

    silk_plan = build_silkscreen_plan(ctx, legalized, v2_geom, profile)
    j2_labels = {lbl.text for lbl in silk_plan.pinout_labels if lbl.header_designator == "J2"}
    assert {"5V", "GND", "TX", "RX"}.issubset(j2_labels), f"Expected all 4 UART pinout labels, got {j2_labels}"

    # Verify pinout labels do not overlap designators or each other
    all_boxes = [
        silkscreen_box_polygon(d.x_mm, d.y_mm, d.text, d.font_size_mm, d.rotation_deg)
        for d in silk_plan.designators
        if d.layer_id == 3
    ] + [
        silkscreen_box_polygon(p.x_mm, p.y_mm, p.text, p.font_size_mm, p.rotation_deg)
        for p in silk_plan.pinout_labels
        if p.layer_id == 3
    ]
    for i in range(len(all_boxes)):
        for j in range(i + 1, len(all_boxes)):
            assert not all_boxes[i].intersects(all_boxes[j])

    # Verify enable_legalizer=False cleanly disables silkscreen plan
    disabled_profile = EngineeringProfile()
    disabled_profile.silkscreen.enable_legalizer = False
    disabled_plan = build_silkscreen_plan(ctx, legalized, v2_geom, disabled_profile)
    assert disabled_plan.enabled is False
    assert disabled_plan.designators == []
    assert disabled_plan.pinout_labels == []
