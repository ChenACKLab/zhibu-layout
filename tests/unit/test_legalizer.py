"""Unit tests for Module 4 DeterministicLegalizer (single-side, double-side, THT cross-side, keepouts)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.engine import DeterministicLegalizer
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentInfo,
    DesignRules,
    EdaMeta,
    KeepoutRegion,
    MountingHole,
    NetInfo,
    PinInfo,
    PoseMm,
    ProjectMeta,
    SizeMm,
    StackupInfo,
)


def test_legalizer_zero_collisions_and_decoupling_snap_on_real_case1_context() -> None:
    case1_ctx_path = Path(__file__).resolve().parents[2] / "runs" / "case1_board_context.json"
    if not case1_ctx_path.exists():
        pytest.skip("runs/case1_board_context.json not present in fresh checkout")

    ctx = BoardContext.model_validate_json(case1_ctx_path.read_text(encoding="utf-8"))
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)

    layout = DeterministicLegalizer().legalize(ctx, plan)
    d = layout.diagnostics

    assert len(layout.placements) == len(ctx.components)
    assert d.overlap_count == 0
    assert d.out_of_board_count == 0
    assert d.hole_violation_count == 0
    assert d.keepout_violation_count == 0
    # Edge locks honored for J1 & J2
    assert d.edge_lock_checks.get("J1") is True
    assert d.edge_lock_checks.get("J2") is True
    # Decoupling caps snapped close to target pins
    assert d.decoupling_distances_mm
    assert all(dist <= 5.5 for dist in d.decoupling_distances_mm.values()), d.decoupling_distances_mm


def test_legalizer_supports_double_sided_backside_decoupling_and_tht_cross_side_avoidance() -> None:
    now = datetime.now(timezone.utc)
    ctx = BoardContext(
        project=ProjectMeta(
            name="double_side_4l_test",
            project_path="E:/test/ds4l.eprj3",
            project_uuid="p1",
            board_name="Board1",
            pcb_uuid="pcb1",
            parsed_at=now,
        ),
        eda_meta=EdaMeta(cli_version="4.1.128", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (36, 0), (36, 28), (0, 28)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=36, max_y=28, width=36, height=28),
            mounting_holes=[
                MountingHole(id="H1", x_mm=3.0, y_mm=3.0, drill_diameter_mm=3.0, keepout_radius_mm=2.7),
                MountingHole(id="H2", x_mm=33.0, y_mm=25.0, drill_diameter_mm=3.0, keepout_radius_mm=2.7),
            ],
            keepout_regions=[
                KeepoutRegion(
                    id="KO1",
                    layer="ALL",
                    rule_type="NO_COMPONENT",
                    polygon_mm=[(14, 22), (22, 22), (22, 27), (14, 27)],
                )
            ],
        ),
        stackup=StackupInfo(copper_layer_count=4, layers=[]),
        design_rules=DesignRules(
            rule_config_name="Default",
            min_clearance_mm=0.15,
            min_trace_width_mm=0.15,
            min_via_drill_mm=0.3,
            min_via_diameter_mm=0.6,
        ),
        components=[
            ComponentInfo(
                primitive_id="u1",
                designator="U1",
                name="STM32F103C8T6",
                lcsc_part="C8734",
                footprint="LQFP-48",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=18, y_mm=14, rotation_deg=0),
                body_size_mm=SizeMm(width=9.2, height=9.2),
                pins=[
                    PinInfo(pad_number="24", net="3V3", rel_x_mm=4.2, rel_y_mm=0.0, abs_x_mm=22.2, abs_y_mm=14.0),
                    PinInfo(pad_number="23", net="GND", rel_x_mm=4.2, rel_y_mm=-1.0, abs_x_mm=22.2, abs_y_mm=13.0),
                ],
                category_hint="MCU",
            ),
            ComponentInfo(
                primitive_id="c1",
                designator="C1",
                name="100nF",
                lcsc_part="C14663",
                footprint="C0603",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=5, y_mm=5, rotation_deg=0),
                body_size_mm=SizeMm(width=2.0, height=1.2),
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=-0.8, rel_y_mm=0, abs_x_mm=4.2, abs_y_mm=5),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0.8, rel_y_mm=0, abs_x_mm=5.8, abs_y_mm=5),
                ],
                category_hint="DECOUPLING_CAP",
            ),
            ComponentInfo(
                primitive_id="j1",
                designator="J1",
                name="HDR-1x4",
                lcsc_part="C54620387",
                footprint="HDR-2.54-1x4",
                mount_type="THT",
                layer="TOP",
                current_pose=PoseMm(x_mm=30, y_mm=14, rotation_deg=0),
                body_size_mm=SizeMm(width=2.5, height=10.2),
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=0, rel_y_mm=-3.81, abs_x_mm=30, abs_y_mm=10.19, is_through_hole=True),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0, rel_y_mm=-1.27, abs_x_mm=30, abs_y_mm=12.73, is_through_hole=True),
                ],
                category_hint="INTERFACE_CONN",
                is_edge_candidate=True,
            ),
        ],
        nets=[
            NetInfo(name="3V3", net_type="POWER", pin_refs=["U1.24", "C1.1", "J1.1"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.23", "C1.2", "J1.2"]),
        ],
    )

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    assert plan.assembly_policy.placement_mode == "DOUBLE_SIDE_ALLOWED"

    layout = DeterministicLegalizer().legalize(ctx, plan)
    d = layout.diagnostics
    assert d.overlap_count == 0
    assert d.out_of_board_count == 0
    assert d.hole_violation_count == 0
    assert d.keepout_violation_count == 0
    # C1 placed on BOTTOM directly underneath SMD U1.24 power pin -> ultra-short decoupling distance!
    assert layout.placements["U1"].layer == "TOP"
    assert layout.placements["C1"].layer == "BOTTOM"
    assert d.decoupling_distances_mm["U1:C1"] <= 2.0
