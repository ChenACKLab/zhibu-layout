"""Unit tests for Step 1: split-rate diff coupling ratio, tiered decoupling cap limits, and duplicate silkscreen detection."""

from __future__ import annotations

from datetime import datetime, timezone

from src.bridge.units import mm_to_mil
from src.engine.impedance_calc import classify_diff_pair_speed_band
from src.evaluator.board_evaluator import build_eval_report_from_raw
from src.evaluator.html_report import render_eval_html
from src.evaluator.markdown_report import render_eval_markdown
from src.evaluator.surgical_audit import _measure_pair_tight_coupling
from src.schemas.board_context import ComponentInfo, DiffPairSpec, NetInfo, PinInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import RunTelemetry
from src.schemas.layout_constraints import (
    ConstraintCitation,
    ConstraintsSummary,
    ConstraintTargets,
    LayoutConstraint,
    LayoutConstraints,
    SourceLevelCounts,
)
from tests.unit.test_exoskeleton_v3 import _make_dense_4l_usb3_context


def _telemetry() -> RunTelemetry:
    return RunTelemetry(
        client="audit",
        provider="other",
        model="deterministic-audit",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=1.0,
        total_latency_sec=1.0,
        router_backend="placement_only_fallback",
    )


def test_speed_band_classification_splits_usb3_and_usb2() -> None:
    assert classify_diff_pair_speed_band("UP_SSTX_IC", "UP_SSTX_P", "UP_SSTX_N") == "USB3_HS"
    assert classify_diff_pair_speed_band("P1_SSRX", "P1_SSRX_P", "P1_SSRX_N") == "USB3_HS"
    assert classify_diff_pair_speed_band("UP_TC_RX2", "TC_RX2_P", "TC_RX2_N") == "USB3_HS"
    assert classify_diff_pair_speed_band("UP_TC_TX1", "TC_TX1_P", "TC_TX1_N") == "USB3_HS"
    assert classify_diff_pair_speed_band("UP_USB2", "UP_DP", "UP_DM") == "USB2_LS"
    assert classify_diff_pair_speed_band("P2_USB2", "P2_DP", "P2_DM") == "USB2_LS"
    assert classify_diff_pair_speed_band("HDMI_D0", "TMDS_D0_P", "TMDS_D0_N") == "HS_OTHER"
    assert classify_diff_pair_speed_band("CAN0", "CANH", "CANL") == "BUS_LS"


def test_tight_coupling_geometry_handles_parallel_loose_orthogonal_and_layers() -> None:
    # 5/5 mil target => c-c 0.254 mm, threshold 0.3175 mm
    max_cc = 0.3175
    p_par = [{"layer": 1, "p1": (0.0, 0.0), "p2": (10.0, 0.0), "len_mm": 10.0}]
    n_par = [{"layer": 1, "p1": (0.0, 0.254), "p2": (10.0, 0.254), "len_mm": 10.0}]
    res = _measure_pair_tight_coupling(p_par, n_par, max_cc)
    assert res is not None and res[1] == 100.0

    # Too far apart => 0%
    n_loose = [{"layer": 1, "p1": (0.0, 1.2), "p2": (10.0, 1.2), "len_mm": 10.0}]
    assert _measure_pair_tight_coupling(p_par, n_loose, max_cc) == (0.0, 0.0)

    # Opposite layer => 0%
    n_other_layer = [{"layer": 2, "p1": (0.0, 0.254), "p2": (10.0, 0.254), "len_mm": 10.0}]
    assert _measure_pair_tight_coupling(p_par, n_other_layer, max_cc) == (0.0, 0.0)

    # Orthogonal crossing => 0%
    n_ortho = [{"layer": 1, "p1": (5.0, -5.0), "p2": (5.0, 5.0), "len_mm": 10.0}]
    assert _measure_pair_tight_coupling(p_par, n_ortho, max_cc) == (0.0, 0.0)

    # Half-length coupled => ~50%
    n_half = [
        {"layer": 1, "p1": (0.0, 0.254), "p2": (5.0, 0.254), "len_mm": 5.0},
        {"layer": 1, "p1": (5.0, 2.0), "p2": (10.0, 2.0), "len_mm": 5.0},
    ]
    res_half = _measure_pair_tight_coupling(p_par, n_half, max_cc)
    assert res_half is not None and 48.0 <= res_half[1] <= 52.0


def test_eval_report_splits_usb3_usb2_coupling_tiers_bulk_caps_and_detects_dup_pwr() -> None:
    ctx = _make_dense_4l_usb3_context()
    ctx.design_rules.diff_pairs = [
        DiffPairSpec(name="UP_USB2", pos_net="UP_DP", neg_net="UP_DM"),
        DiffPairSpec(name="P1_SSTX", pos_net="P1_SSTX_P", neg_net="P1_SSTX_N"),
    ]
    # Add a 10uF bulk cap (C_BULK at 12.5mm from U1.+5V) and a 100nF HF cap (C_HF at 3.2mm from U1.+5V)
    # Replace C1/C2 in ctx cleanly:
    ctx.components = [c for c in ctx.components if c.designator not in ("C1", "C2")]
    ctx.components.extend(
        [
            ComponentInfo(
                primitive_id="c1",
                designator="C1",
                name="10uF",
                value="10uF",
                footprint="C0805",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=23.5, y_mm=20.0, rotation_deg=0.0),
                body_size_mm=SizeMm(width=2.0, height=1.2),
                pins=[
                    PinInfo(pad_number="1", net="+5V", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=23.5, abs_y_mm=20.0),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=-0.8, rel_y_mm=0.0, abs_x_mm=22.7, abs_y_mm=20.0),
                ],
                category_hint="DECOUPLING_CAP",
            ),
            ComponentInfo(
                primitive_id="c2",
                designator="C2",
                name="100nF",
                value="100nF",
                footprint="C0402",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=33.0, y_mm=20.0, rotation_deg=0.0),
                body_size_mm=SizeMm(width=1.0, height=0.6),
                pins=[
                    PinInfo(pad_number="1", net="+5V", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=33.0, abs_y_mm=20.0),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=-0.4, rel_y_mm=0.0, abs_x_mm=32.6, abs_y_mm=20.0),
                ],
                category_hint="DECOUPLING_CAP",
            ),
        ]
    )
    ctx.nets.extend(
        [
            NetInfo(name="P1_SSTX_P", net_type="DIFF", pin_refs=[]),
            NetInfo(name="P1_SSTX_N", net_type="DIFF", pin_refs=[]),
        ]
    )
    constraints = LayoutConstraints(
        project_name="USB3_Hub_Test",
        generated_at=datetime.now(timezone.utc),
        summary=ConstraintsSummary(
            total_constraints=2,
            by_source_level=SourceLevelCounts(L1_LOCAL=1, L2_DATASHEET=1),
            needs_human_review_count=0,
        ),
        constraints=[
            LayoutConstraint(
                constraint_id="C-001",
                priority="P0",
                title="decoupling",
                source_level="L1_LOCAL",
                category="DECOUPLING",
                description="dec",
                targets=ConstraintTargets(designators=["U1"], nets=["+5V"]),
                params={"max_distance_mm": 3.5},
                citation=ConstraintCitation(source_id="test#1", location="1", excerpt="test"),
            ),
            LayoutConstraint(
                constraint_id="C-002",
                priority="P1",
                title="thermal power loop",
                source_level="L2_DATASHEET",
                category="THERMAL_POWER_LOOP",
                description="pwr loop",
                targets=ConstraintTargets(designators=["U1"], nets=["+5V"]),
                params={"max_distance_mm": 3.5},
                citation=ConstraintCitation(source_id="test#2", location="2", excerpt="test"),
            ),
        ],
    )
    raw = {
        "copperLayerCount": 4,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 2,
        "vias": [{"id": "v1", "net": "GND", "x": mm_to_mil(32.0), "y": mm_to_mil(20.0), "drill": 10, "diameter": 18, "viaType": 0}],
        "lines": [
            # USB3 tightly coupled 100%
            {"net": "P1_SSTX_P", "layer": 1, "x1": mm_to_mil(10.0), "y1": mm_to_mil(10.0), "x2": mm_to_mil(20.0), "y2": mm_to_mil(10.0), "width": 5.0},
            {"net": "P1_SSTX_N", "layer": 1, "x1": mm_to_mil(10.0), "y1": mm_to_mil(10.254), "x2": mm_to_mil(20.0), "y2": mm_to_mil(10.254), "width": 5.0},
            # USB2 loosely routed 0%
            {"net": "UP_DP", "layer": 1, "x1": mm_to_mil(10.0), "y1": mm_to_mil(15.0), "x2": mm_to_mil(20.0), "y2": mm_to_mil(15.0), "width": 5.0},
            {"net": "UP_DM", "layer": 1, "x1": mm_to_mil(10.0), "y1": mm_to_mil(17.0), "x2": mm_to_mil(20.0), "y2": mm_to_mil(17.0), "width": 5.0},
            {"net": "+5V", "layer": 1, "x1": mm_to_mil(33.0), "y1": mm_to_mil(20.0), "x2": mm_to_mil(36.0), "y2": mm_to_mil(20.0), "width": 20.0},
        ],
        "pours": [
            {"name": "GND_L1", "net": "GND", "layer": 1, "hasPolygon": True},
            {"name": "GND_L15", "net": "GND", "layer": 15, "hasPolygon": True},
            {"name": "PWR_5V", "net": "+5V", "layer": 2, "hasPolygon": True},
        ],
        "diffPairs": [
            {"name": "UP_USB2", "positiveNet": "UP_DP", "negativeNet": "UP_DM"},
            {"name": "P1_SSTX", "positiveNet": "P1_SSTX_P", "negativeNet": "P1_SSTX_N"},
        ],
        "silkscreens": [
            {"kind": "string", "text": "PWR", "layer": 3, "x": mm_to_mil(10.0), "y": mm_to_mil(35.0), "fontSize": 30, "rotation": 0, "visible": True},
            {"kind": "string", "text": "PWR", "layer": 3, "x": mm_to_mil(13.5), "y": mm_to_mil(35.0), "fontSize": 30, "rotation": 0, "visible": True},
            # Far away (>10mm) same text must NOT be flagged
            {"kind": "string", "text": "PWR", "layer": 3, "x": mm_to_mil(65.0), "y": mm_to_mil(35.0), "fontSize": 30, "rotation": 0, "visible": True},
        ],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(40.0), "y": mm_to_mil(20.0), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "+5V", "x": mm_to_mil(36.0), "y": mm_to_mil(20.0), "layer": 1, "hole": None, "pad": ["RECT", 10, 24]}],
            },
            {
                "primitiveId": "c1", "designator": "C1", "layer": 1,
                "x": mm_to_mil(23.5), "y": mm_to_mil(20.0), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "+5V", "x": mm_to_mil(23.5), "y": mm_to_mil(20.0), "layer": 1, "hole": None, "pad": ["RECT", 30, 40]}],
            },
            {
                "primitiveId": "c2", "designator": "C2", "layer": 1,
                "x": mm_to_mil(33.0), "y": mm_to_mil(20.0), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "+5V", "x": mm_to_mil(33.0), "y": mm_to_mil(20.0), "layer": 1, "hole": None, "pad": ["RECT", 20, 24]}],
            },
        ],
    }

    report = build_eval_report_from_raw(
        raw,
        run_id="step1-test",
        iteration=1,
        eprj3_path="cloud:deadbeef1234",
        session_id="sess-1",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=None,
        telemetry=_telemetry(),
        initial_ratlines=0,
        profile=EngineeringProfile(),
    )
    eng = report.metrics.engineering_metrics
    assert eng is not None
    assert eng.diff_usb3_pair_count == 1 and eng.diff_usb3_coupled_ratio_pct == 100.0
    assert eng.diff_usb2_pair_count == 1 and eng.diff_usb2_coupled_ratio_pct == 0.0
    assert eng.diff_pair_coupled_ratio_pct == 50.0
    assert eng.silkscreen_duplicate_count == 1
    assert report.pass_status.overall_pass is False
    assert any("重复" in r for r in report.pass_status.blocking_reasons)

    by_cid = {c.constraint_id: c for c in report.constraint_checks}
    assert by_cid["C-001"].passed is True, by_cid["C-001"].detail
    assert "高频小容" in by_cid["C-001"].detail and "储能大容" in by_cid["C-001"].detail
    assert by_cid["C-002"].passed is True, by_cid["C-002"].detail

    md = render_eval_markdown(report)
    html = render_eval_html(report)
    assert "USB3 高速差分紧耦合率" in md
    assert "USB2 低速差分紧耦合率" in md
    assert "丝印重复功能字" in md
    assert "USB3 / USB2 紧耦合率" in html
    assert "紧耦合率" in html


def test_hf_cap_still_fails_when_far_from_ic() -> None:
    ctx = _make_dense_4l_usb3_context()
    ctx.components = [c for c in ctx.components if c.designator not in ("C1", "C2")]
    ctx.components.append(
        ComponentInfo(
            primitive_id="c2",
            designator="C2",
            name="100nF",
            value="100nF",
            footprint="C0402",
            mount_type="SMD",
            layer="TOP",
            current_pose=PoseMm(x_mm=28.0, y_mm=20.0, rotation_deg=0.0),
            body_size_mm=SizeMm(width=1.0, height=0.6),
            pins=[
                PinInfo(pad_number="1", net="+5V", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=28.0, abs_y_mm=20.0),
                PinInfo(pad_number="2", net="GND", rel_x_mm=-0.4, rel_y_mm=0.0, abs_x_mm=27.6, abs_y_mm=20.0),
            ],
            category_hint="DECOUPLING_CAP",
        )
    )
    constraints = LayoutConstraints(
        project_name="USB3_Hub_Test",
        generated_at=datetime.now(timezone.utc),
        summary=ConstraintsSummary(
            total_constraints=1,
            by_source_level=SourceLevelCounts(L1_LOCAL=1),
            needs_human_review_count=0,
        ),
        constraints=[
            LayoutConstraint(
                constraint_id="C-001",
                priority="P0",
                title="decoupling",
                source_level="L1_LOCAL",
                category="DECOUPLING",
                description="dec",
                targets=ConstraintTargets(designators=["U1"], nets=["+5V"]),
                params={"max_distance_mm": 3.5},
                citation=ConstraintCitation(source_id="test#1", location="1", excerpt="test"),
            ),
        ],
    )
    raw = {
        "copperLayerCount": 4,
        "ratlineTotal": 0,
        "ratlines": [],
        "drc": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []},
        "viaCount": 0,
        "vias": [],
        "lines": [],
        "pours": [],
        "components": [
            {
                "primitiveId": "u1", "designator": "U1", "layer": 1,
                "x": mm_to_mil(40.0), "y": mm_to_mil(20.0), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "+5V", "x": mm_to_mil(36.0), "y": mm_to_mil(20.0), "layer": 1, "hole": None, "pad": ["RECT", 10, 24]}],
            },
            {
                "primitiveId": "c2", "designator": "C2", "layer": 1,
                "x": mm_to_mil(28.0), "y": mm_to_mil(20.0), "rotation": 0,
                "pins": [{"padNumber": "1", "net": "+5V", "x": mm_to_mil(28.0), "y": mm_to_mil(20.0), "layer": 1, "hole": None, "pad": ["RECT", 20, 24]}],
            },
        ],
    }
    report = build_eval_report_from_raw(
        raw,
        run_id="step1-hf-fail",
        iteration=1,
        eprj3_path="cloud:deadbeef1234",
        session_id="sess-2",
        cli_version="4.1.128",
        context=ctx,
        constraints=constraints,
        plan=None,
        telemetry=_telemetry(),
        initial_ratlines=0,
        profile=EngineeringProfile(),
    )
    ck = report.constraint_checks[0]
    assert ck.passed is False and ck.measured_value == 8.0 and ck.threshold_value == 5.5
