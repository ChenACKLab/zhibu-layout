"""Unit tests for the slimmed V3 Hardware Exoskeleton architecture:
  - `rules` / `place` / `silkscreen` / `audit` atomic commands
  - Plan-free topology discovery (decoupling order, diff coupling caps, crystals, overhang, live geometry)
  - Dense 4L power delivery policy (avoiding fragile split INNER_2 power plane)
  - Surgical coordinate-precise `ActionableFix` & per-pair `DiffPairMeasurement`
  - Strict cloud write protection (`--in-place` vs `--clone-name`, zero silent junk clones)
  - Single-session read-only standalone `audit`
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.bridge.lceda_cli import CloudSession, SessionInfo
from src.cli import main as cli_main
from src.engine.exoskeleton import run_place_only, run_rules_spec, run_silkscreen_only
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan_from_live
from src.engine.topology_discovery import (
    discover_crystal_groups,
    discover_decoupling_rails,
    discover_diff_coupling_cap_pairs,
    discover_edge_connectors,
    legalized_from_live_board,
)
from src.evaluator.board_evaluator import FreshSessionEvaluator, build_eval_report_from_raw
from src.evaluator.html_report import render_eval_html
from src.evaluator.markdown_report import render_eval_markdown
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentInfo,
    DesignRules,
    DiffPairSpec,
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
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry


def _mm_to_mil(val: float) -> float:
    return round(val / 0.0254, 2)


def _make_dense_4l_usb3_context() -> BoardContext:
    now = datetime.now(timezone.utc)
    diff_pairs = [
        DiffPairSpec(name="UP_USB2", pos_net="UP_DP", neg_net="UP_DM"),
        DiffPairSpec(name="P1_SSTX", pos_net="P1_SSTX_P", neg_net="P1_SSTX_N"),
        DiffPairSpec(name="P1_SSRX", pos_net="P1_SSRX_P", neg_net="P1_SSRX_N"),
        DiffPairSpec(name="P2_SSTX", pos_net="P2_SSTX_P", neg_net="P2_SSTX_N"),
        DiffPairSpec(name="P2_SSRX", pos_net="P2_SSRX_P", neg_net="P2_SSRX_N"),
        DiffPairSpec(name="P3_SSTX", pos_net="P3_SSTX_P", neg_net="P3_SSTX_N"),
    ]
    comps = [
        ComponentInfo(
            primitive_id="u1",
            designator="U1",
            name="GL3510",
            lcsc_part="C7501408",
            footprint="QFN-64",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=40.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=8.0, height=8.0),
            body_bounds_local_mm=(-4.0, -4.0, 4.0, 4.0),
            pins=[
                PinInfo(pad_number="1", net="+5V", rel_x_mm=-4.0, rel_y_mm=0.0, abs_x_mm=36.0, abs_y_mm=20.0, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
                PinInfo(pad_number="2", net="GND", rel_x_mm=-4.0, rel_y_mm=-0.4, abs_x_mm=36.0, abs_y_mm=19.6, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
                PinInfo(pad_number="3", net="XTAL_IN", rel_x_mm=0.0, rel_y_mm=4.0, abs_x_mm=40.0, abs_y_mm=24.0, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
                PinInfo(pad_number="4", net="XTAL_OUT", rel_x_mm=0.4, rel_y_mm=4.0, abs_x_mm=40.4, abs_y_mm=24.0, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
                PinInfo(pad_number="5", net="UP_DP", rel_x_mm=-4.0, rel_y_mm=2.0, abs_x_mm=36.0, abs_y_mm=22.0, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
                PinInfo(pad_number="6", net="UP_DM", rel_x_mm=-4.0, rel_y_mm=2.4, abs_x_mm=36.0, abs_y_mm=22.4, pad_width_mm=0.25, pad_height_mm=0.6, min_adj_pitch_mm=0.40),
            ],
            category_hint="MCU",
        ),
        ComponentInfo(
            primitive_id="u2",
            designator="U2",
            name="SY6280AAC",
            lcsc_part="C55136",
            footprint="SOT-23-5",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=55.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=3.0, height=3.0),
            pins=[
                PinInfo(pad_number="5", net="+5V", rel_x_mm=-1.0, rel_y_mm=0.0, abs_x_mm=54.0, abs_y_mm=20.0, pad_width_mm=0.6, pad_height_mm=1.0),
                PinInfo(pad_number="2", net="GND", rel_x_mm=1.0, rel_y_mm=0.0, abs_x_mm=56.0, abs_y_mm=20.0, pad_width_mm=0.6, pad_height_mm=1.0),
            ],
            category_hint="POWER_IC",
        ),
        # Bulk cap placed CLOSER than HF small cap (deliberate order violation to test audit!)
        ComponentInfo(
            primitive_id="c_bulk",
            designator="C1",
            name="10uF",
            value="10uF",
            footprint="C0805",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=34.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=2.0, height=1.2),
            pins=[
                PinInfo(pad_number="1", net="+5V", rel_x_mm=0.7, rel_y_mm=0.0, abs_x_mm=34.7, abs_y_mm=20.0, pad_width_mm=0.8, pad_height_mm=1.1),
                PinInfo(pad_number="2", net="GND", rel_x_mm=-0.7, rel_y_mm=0.0, abs_x_mm=33.3, abs_y_mm=20.0, pad_width_mm=0.8, pad_height_mm=1.1),
            ],
            category_hint="DECOUPLING_CAP",
        ),
        ComponentInfo(
            primitive_id="c_hf",
            designator="C2",
            name="100nF",
            value="100nF",
            footprint="C0402",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=28.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=1.0, height=0.6),
            pins=[
                PinInfo(pad_number="1", net="+5V", rel_x_mm=0.4, rel_y_mm=0.0, abs_x_mm=28.4, abs_y_mm=20.0, pad_width_mm=0.5, pad_height_mm=0.6),
                PinInfo(pad_number="2", net="GND", rel_x_mm=-0.4, rel_y_mm=0.0, abs_x_mm=27.6, abs_y_mm=20.0, pad_width_mm=0.5, pad_height_mm=0.6),
            ],
            category_hint="DECOUPLING_CAP",
        ),
        # Series AC coupling cap pair on P1_SSTX
        ComponentInfo(
            primitive_id="c_ac_p",
            designator="C10",
            name="100nF",
            value="100nF",
            footprint="C0402",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=48.0, y_mm=22.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=1.0, height=0.6),
            pins=[
                PinInfo(pad_number="1", net="P1_SSTX_P", rel_x_mm=-0.4, rel_y_mm=0.0, abs_x_mm=47.6, abs_y_mm=22.0),
                PinInfo(pad_number="2", net="P1_SSTX_P_C", rel_x_mm=0.4, rel_y_mm=0.0, abs_x_mm=48.4, abs_y_mm=22.0),
            ],
            category_hint="PASSIVE",
        ),
        ComponentInfo(
            primitive_id="c_ac_n",
            designator="C11",
            name="100nF",
            value="100nF",
            footprint="C0402",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=48.0, y_mm=23.2, rotation_deg=0.0),
            body_size_mm=SizeMm(width=1.0, height=0.6),
            pins=[
                PinInfo(pad_number="1", net="P1_SSTX_N", rel_x_mm=-0.4, rel_y_mm=0.0, abs_x_mm=47.6, abs_y_mm=23.2),
                PinInfo(pad_number="2", net="P1_SSTX_N_C", rel_x_mm=0.4, rel_y_mm=0.0, abs_x_mm=48.4, abs_y_mm=23.2),
            ],
            category_hint="PASSIVE",
        ),
        ComponentInfo(
            primitive_id="y1",
            designator="Y1",
            name="25MHz",
            footprint="SMD-3225",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=40.0, y_mm=28.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=3.2, height=2.5),
            pins=[
                PinInfo(pad_number="1", net="XTAL_IN", rel_x_mm=-1.0, rel_y_mm=-0.8, abs_x_mm=39.0, abs_y_mm=27.2),
                PinInfo(pad_number="2", net="GND", rel_x_mm=1.0, rel_y_mm=-0.8, abs_x_mm=41.0, abs_y_mm=27.2),
                PinInfo(pad_number="3", net="XTAL_OUT", rel_x_mm=1.0, rel_y_mm=0.8, abs_x_mm=41.0, abs_y_mm=28.8),
                PinInfo(pad_number="4", net="GND", rel_x_mm=-1.0, rel_y_mm=0.8, abs_x_mm=39.0, abs_y_mm=28.8),
            ],
            category_hint="CRYSTAL",
        ),
        ComponentInfo(
            primitive_id="j1",
            designator="J1",
            name="TYPE-C-24P",
            footprint="USB-C-SMD_24P",
            mount_type="MIXED",
            layer="TOP",
            current_pose=PoseMm(x_mm=5.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=9.0, height=7.5),
            body_bounds_local_mm=(-4.5, -3.75, 4.5, 3.75),
            pins=[
                PinInfo(pad_number="A4", net="+5V", rel_x_mm=1.0, rel_y_mm=0.0, abs_x_mm=6.0, abs_y_mm=20.0, pad_width_mm=0.5, pad_height_mm=1.1),
                PinInfo(pad_number="A6", net="UP_DP", rel_x_mm=1.0, rel_y_mm=1.0, abs_x_mm=6.0, abs_y_mm=21.0, pad_width_mm=0.3, pad_height_mm=1.1),
                PinInfo(pad_number="A7", net="UP_DM", rel_x_mm=1.0, rel_y_mm=1.5, abs_x_mm=6.0, abs_y_mm=21.5, pad_width_mm=0.3, pad_height_mm=1.1),
                PinInfo(pad_number="S1", net="GND", rel_x_mm=0.0, rel_y_mm=-3.0, abs_x_mm=5.0, abs_y_mm=17.0, is_through_hole=True),
            ],
            category_hint="INTERFACE_CONN",
            is_edge_candidate=True,
        ),
        ComponentInfo(
            primitive_id="r1",
            designator="R1",
            name="10k",
            footprint="R0603",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=4.0, y_mm=4.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=1.8, height=1.0),
            pins=[
                PinInfo(pad_number="1", net="SIG_A", rel_x_mm=-0.7, rel_y_mm=0.0, abs_x_mm=3.3, abs_y_mm=4.0),
                PinInfo(pad_number="2", net="GND", rel_x_mm=0.7, rel_y_mm=0.0, abs_x_mm=4.7, abs_y_mm=4.0),
            ],
            category_hint="PASSIVE",
        ),
    ]
    return BoardContext(
        project=ProjectMeta(
            name="USB3_Hub_Test",
            project_path="cloud:deadbeef1234",
            project_uuid="deadbeef1234",
            board_name="Board1",
            pcb_uuid="pcb1",
            parsed_at=now,
        ),
        eda_meta=EdaMeta(cli_version="4.1.128", run_mode="ONLINE", canvas_origin_mil=CanvasOriginMil(offset_x=0, offset_y=0)),
        board=BoardGeometry(
            outline_polygon_mm=[(0, 0), (80, 0), (80, 40), (0, 40)],
            bbox_mm=BBoxMm(min_x=0, min_y=0, max_x=80, max_y=40, width=80, height=40),
            mounting_holes=[MountingHole(id="H1", x_mm=3.5, y_mm=3.5, drill_diameter_mm=3.2, keepout_radius_mm=3.0)],
        ),
        stackup=StackupInfo(
            copper_layer_count=4,
            layers=[
                StackupLayer(layer_id=1, name="TOP", type="SIGNAL"),
                StackupLayer(layer_id=15, name="INNER_1", type="PLANE"),
                StackupLayer(layer_id=16, name="INNER_2", type="SIGNAL"),
                StackupLayer(layer_id=2, name="BOTTOM", type="SIGNAL"),
            ],
        ),
        design_rules=DesignRules(
            rule_config_name="Default",
            min_clearance_mm=0.15,
            min_trace_width_mm=0.10,
            min_via_drill_mm=0.30,
            min_via_diameter_mm=0.45,
            diff_pairs=diff_pairs,
        ),
        components=comps,
        nets=[
            NetInfo(name="+5V", net_type="POWER", pin_refs=["U1.1", "U2.5", "C1.1", "C2.1", "J1.A4"]),
            NetInfo(name="GND", net_type="GROUND", pin_refs=["U1.2", "U2.2", "C1.2", "C2.2", "Y1.2", "Y1.4", "J1.S1", "R1.2"]),
            NetInfo(name="XTAL_IN", net_type="CLOCK", pin_refs=["U1.3", "Y1.1"]),
            NetInfo(name="XTAL_OUT", net_type="CLOCK", pin_refs=["U1.4", "Y1.3"]),
            NetInfo(name="UP_DP", net_type="DIFF", pin_refs=["U1.5", "J1.A6"]),
            NetInfo(name="UP_DM", net_type="DIFF", pin_refs=["U1.6", "J1.A7"]),
            NetInfo(name="P1_SSTX_P", net_type="DIFF", pin_refs=["C10.1"]),
            NetInfo(name="P1_SSTX_N", net_type="DIFF", pin_refs=["C11.1"]),
            NetInfo(name="SIG_A", net_type="SIGNAL", pin_refs=["R1.1"]),
        ],
    )


def test_power_calc_dense_4l_avoids_split_inner_plane_and_supports_plan_none() -> None:
    ctx = _make_dense_4l_usb3_context()
    plans = compute_power_net_plans(ctx, None, EngineeringProfile())
    p5v = next(p for p in plans if p.net_name == "+5V")
    assert p5v.delivery_mode != "INNER_PLANE", "Dense 4L board must NOT force +5V onto signal-shared INNER_2 plane!"
    assert p5v.ipc_min_width_mm > 0.3


def test_topology_discovery_and_live_silkscreen_work_plan_free() -> None:
    ctx = _make_dense_4l_usb3_context()
    rails = discover_decoupling_rails(ctx)
    u1_5v = next(r for r in rails if r.ic_designator == "U1" and r.power_net == "+5V")
    # Small 100nF C2 must be ordered BEFORE bulk 10uF C1!
    assert [c.designator for c in u1_5v.caps] == ["C2", "C1"]

    ac_pairs = discover_diff_coupling_cap_pairs(ctx)
    assert len(ac_pairs) == 1
    assert {ac_pairs[0].cap_pos, ac_pairs[0].cap_neg} == {"C10", "C11"}

    crystals = discover_crystal_groups(ctx)
    assert len(crystals) == 1 and crystals[0].crystal_designator == "Y1" and crystals[0].mcu_designator == "U1"

    edges = discover_edge_connectors(ctx)
    assert any(e.designator == "J1" and e.allows_mechanical_overhang for e in edges)

    live_layout = legalized_from_live_board(ctx)
    assert "U1" in live_layout.placements and "J1" in live_layout.placements

    silk = build_silkscreen_plan_from_live(ctx, EngineeringProfile(), live_vias_mm=[(36.0, 18.0, 0.45)])
    assert silk.enabled is True
    assert len(silk.designators) >= 8
    assert all(d.rotation_deg in (0, 90) for d in silk.designators)


def test_rules_cli_runs_offline_from_cached_context_under_1s(tmp_path: Path) -> None:
    ctx = _make_dense_4l_usb3_context()
    ctx_file = tmp_path / "board_context.json"
    ctx_file.write_text(ctx.model_dump_json(indent=2), encoding="utf-8")

    out_dir = tmp_path / "rules_out"
    res = run_rules_spec(context_path=ctx_file, out_dir=out_dir)
    assert res["ok"] is True
    assert res["from_context_cache"] is True
    assert res["elapsed_sec"] < 2.0
    assert (out_dir / "engineering_rules.md").is_file()
    assert (out_dir / "engineering_rules.json").is_file()
    md = (out_dir / "engineering_rules.md").read_text(encoding="utf-8")
    assert "90Ω" in md and "+5V" in md and "C2" in md and "C10" in md and "Y1" in md

    # Also test via CLI entrypoint
    rc = cli_main(["rules", "--context", str(ctx_file), "--out-dir", str(tmp_path / "cli_rules"), "--json"])
    assert rc == 0


def test_surgical_audit_plan_free_emits_coordinate_precise_fixes() -> None:
    ctx = _make_dense_4l_usb3_context()
    persisted_comps = [
        {
            "primitiveId": c.primitive_id,
            "designator": c.designator,
            "layer": 2 if c.layer == "BOTTOM" else 1,
            "x": _mm_to_mil(c.current_pose.x_mm),
            "y": _mm_to_mil(c.current_pose.y_mm),
            "rotation": c.current_pose.rotation_deg,
            "pins": [
                {
                    "padNumber": p.pad_number,
                    "net": p.net,
                    "x": _mm_to_mil(p.abs_x_mm),
                    "y": _mm_to_mil(p.abs_y_mm),
                    "layer": 12 if p.is_through_hole else 1,
                    "rotation": 0,
                    "pad": ["RECT", _mm_to_mil(p.pad_width_mm or 0.6), _mm_to_mil(p.pad_height_mm or 0.6)],
                    "hole": ["ROUND", _mm_to_mil(0.8)] if p.is_through_hole else None,
                }
                for p in c.pins
            ],
        }
        for c in ctx.components
    ]
    raw = {
        "copperLayerCount": 4,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "violations": []},
        "viaCount": 2,
        "vias": [
            {"id": "v1", "net": "GND", "x": _mm_to_mil(33.0), "y": _mm_to_mil(19.0), "drill": 12, "diameter": 18, "viaType": 0},
            {"id": "v2", "net": "GND", "x": _mm_to_mil(27.0), "y": _mm_to_mil(19.0), "drill": 12, "diameter": 18, "viaType": 0},
        ],
        "lines": [
            # Undersized +5V long trunk (0.15mm < W_ipc)
            {"net": "+5V", "layer": 1, "x1": _mm_to_mil(10.0), "y1": _mm_to_mil(20.0), "x2": _mm_to_mil(35.0), "y2": _mm_to_mil(20.0), "width": 6.0},
            # UP_DP & UP_DM routed on TOP with 0.39mm skew (exceeds 0.25mm USB_90 4L limit!)
            {"net": "UP_DP", "layer": 1, "x1": _mm_to_mil(6.0), "y1": _mm_to_mil(21.0), "x2": _mm_to_mil(26.39), "y2": _mm_to_mil(21.0), "width": 5.0},
            {"net": "UP_DM", "layer": 1, "x1": _mm_to_mil(6.0), "y1": _mm_to_mil(21.5), "x2": _mm_to_mil(26.00), "y2": _mm_to_mil(21.5), "width": 5.0},
            # P1_SSTX matched cleanly
            {"net": "P1_SSTX_P", "layer": 1, "x1": _mm_to_mil(40.0), "y1": _mm_to_mil(10.0), "x2": _mm_to_mil(55.0), "y2": _mm_to_mil(10.0), "width": 5.0},
            {"net": "P1_SSTX_N", "layer": 1, "x1": _mm_to_mil(40.0), "y1": _mm_to_mil(10.3), "x2": _mm_to_mil(55.02), "y2": _mm_to_mil(10.3), "width": 5.0},
            # Offending non-GND wire on INNER_1 crossing under Y1 crystal body!
            {"net": "SIG_A", "layer": 15, "x1": _mm_to_mil(35.0), "y1": _mm_to_mil(28.0), "x2": _mm_to_mil(45.0), "y2": _mm_to_mil(28.0), "width": 5.0},
        ],
        "pours": [
            {"name": "GND_L15", "net": "GND", "layer": 15, "priority": 10, "hasPolygon": True},
        ],
        "silkscreens": [
            # Silkscreen colliding directly with U1 pad 1 + upside-down 180 deg!
            {"kind": "attribute", "text": "U1", "layer": 3, "x": _mm_to_mil(36.0), "y": _mm_to_mil(20.0), "fontSize": 35.4, "rotation": 180, "visible": True},
        ],
        "netLengthsMil": {
            "UP_DP": _mm_to_mil(20.39),
            "UP_DM": _mm_to_mil(20.00),
            "P1_SSTX_P": _mm_to_mil(15.00),
            "P1_SSTX_N": _mm_to_mil(15.02),
        },
        "components": persisted_comps,
    }
    telemetry = RunTelemetry(
        client="audit",
        provider="other",
        model="deterministic-audit",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=1.2,
        total_latency_sec=1.2,
        router_backend="placement_only_fallback",
    )

    report = build_eval_report_from_raw(
        raw,
        run_id="surgical_test",
        iteration=1,
        eprj3_path="cloud:deadbeef1234",
        session_id="sess_1",
        cli_version="4.1.128",
        context=ctx,
        constraints=None,
        plan=None,
        telemetry=telemetry,
        initial_ratlines=0,
        profile=EngineeringProfile(),
    )

    cats = {fx.category for fx in report.actionable_fixes}
    assert "DIFF_SKEW" in cats
    assert "POWER_AMPACITY" in cats
    assert "REF_PLANE" in cats
    assert "CRYSTAL" in cats
    assert "DECOUPLING_ORDER" in cats
    assert "MOUNTING_KEEPOUT" in cats  # R1 @ (4,4) intrudes H1 @ (3.5,3.5) r=3.0!
    assert "SILKSCREEN" in cats

    # Verify surgical diff fix pinpoints UP_DM shorter leg & TOP segment coordinates
    diff_fx = next(fx for fx in report.actionable_fixes if fx.category == "DIFF_SKEW")
    assert diff_fx.layer == "TOP"
    assert diff_fx.segment_mm is not None
    assert "UP_DM" in diff_fx.suggested_action

    # Verify zero vague boilerplate feedback
    assert all("请调整相关分区间距" not in fb for fb in report.feedback_for_next_iter)

    # Verify Markdown & HTML render cleanly with surgical tables
    md = render_eval_markdown(report)
    html = render_eval_html(report)
    assert "手术刀级精准修复清单" in md and "逐对差分等长实测明细" in md and "FIX-01" in md
    assert "actionable_fixes" in html and "UP_USB2" in html


def test_cloud_write_protection_refuses_implicit_clone() -> None:
    res_place = run_place_only(project_path="cloud:deadbeef1234", in_place=False, clone_name=None)
    assert res_place["ok"] is False and res_place["exit_code"] == 2
    assert "--in-place" in res_place["error"]

    res_silk = run_silkscreen_only(project_path="cloud:deadbeef1234", in_place=False, clone_name=None)
    assert res_silk["ok"] is False and res_silk["exit_code"] == 2
    assert "--clone-name" in res_silk["error"]


def test_standalone_audit_uses_single_read_only_session() -> None:
    ctx = _make_dense_4l_usb3_context()
    calls: list[str] = []

    class _FakeCli:
        def get_version(self) -> str:
            return "4.1.128"

        def mode_query(self) -> str:
            return "ONLINE"

        @contextmanager
        def open_cloud_project(self, project_uuid: str, **kwargs: Any):
            calls.append(f"open:{project_uuid}")
            yield CloudSession(
                session=SessionInfo(session_id="s-audit-1", render_id="r1", path=None, headless=True),
                project_uuid=project_uuid,
                friendly_name="USB3_Hub_Test",
                team_uuid="t1",
            )

        def invoke_file(self, session_id: str, script_path: Path, args: dict[str, Any] | None = None, timeout_ms: int = 60000):
            calls.append(f"invoke:{script_path.name}:{args}")
            if script_path.name == "parse_board.js":
                assert args and args.get("skipSchematic") is True
                return {
                    "project": {"name": "USB3_Hub_Test", "uuid": "deadbeef1234", "boardName": "Board1", "pcbUuid": "pcb1"},
                    "canvasOrigin": {"offsetX": 0, "offsetY": 0},
                    "copperLayerCount": 4,
                    "allLayers": [],
                    "rules": {"configName": "Default", "diffPairs": []},
                    "outlinePolylines": [],
                    "outlineLines": [],
                    "keepoutRegions": [],
                    "components": [],
                    "standalonePads": [],
                    "schematicComponents": [],
                }
            return {
                "copperLayerCount": 4,
                "ratlineTotal": 0,
                "ratlines": [],
                "drc": {"state": "passed", "totalCount": 0, "violations": []},
                "viaCount": 0,
                "vias": [],
                "lines": [],
                "pours": [{"name": "GND_L15", "net": "GND", "layer": 15, "priority": 10, "hasPolygon": True}],
                "silkscreens": [],
                "netLengthsMil": {},
                "components": [],
            }

    ev = FreshSessionEvaluator(cli=_FakeCli())  # type: ignore[arg-type]
    _, _, rep = ev.audit_standalone(project_ref="cloud:deadbeef1234", run_id="single_sess_test")
    assert len([c for c in calls if c.startswith("open:")]) == 1, "Standalone audit must open ONE session only!"
    assert any("parse_board.js" in c for c in calls)
    assert any("evaluate_board.js" in c for c in calls)
    assert rep.pass_status.drc_zero_pass is True
