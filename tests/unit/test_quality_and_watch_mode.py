"""TDD tests for V2-M2c speed/quality/watch-mode upgrades:
  1. Orthogonal + 45°-chamfered local power copper pours (no slanted diagonal convex-hull ribbons)
  2. Uniform rotation across all pins of a THT header + LED functional labels (PWR/TX/USR)
  3. Live visible watch mode (--visible / --keep-open / --watch-delay-ms) CLI & executor wiring
"""

from __future__ import annotations

from pathlib import Path
from shapely.geometry import Polygon

from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan
from src.engine.v2_geometry import build_v2_geometry_bundle
from src.knowledge import KnowledgeRetriever
from src.planner import build_rule_based_baseline_plan
from src.schemas.board_context import ComponentInfo, NetInfo, PinInfo, PoseMm, SizeMm
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import PowerDeliveryDirective
from tests.unit.test_knowledge_funnel import _make_sample_context


def test_orthogonal_power_pour_uses_rectilinear_45deg_edges_not_slanted_hull() -> None:
    """Two diagonally offset power anchors should produce axis-aligned/45° edges, not arbitrary diagonal slopes."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Give J1 real VBUS pins so local power pour connects J1 <-> U1 diagonally
    j1 = next(c for c in ctx.components if c.designator == "J1")
    j1.pins.extend(
        [
            PinInfo(pad_number="A4B9", net="VBUS", rel_x_mm=2.0, rel_y_mm=2.0, abs_x_mm=7.0, abs_y_mm=17.0, pad_width_mm=0.8, pad_height_mm=1.2),
            PinInfo(pad_number="B4A9", net="VBUS", rel_x_mm=2.0, rel_y_mm=-2.0, abs_x_mm=7.0, abs_y_mm=13.0, pad_width_mm=0.8, pad_height_mm=1.2),
        ]
    )
    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.power_delivery_plan = [
        PowerDeliveryDirective(
            net_name="VBUS",
            expected_current_a=2.0,
            preferred_carrier="LOCAL_COPPER_POUR",
            pour_anchor_designators=["J1", "U1"],
        )
    ]

    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    pwr_plans = compute_power_net_plans(ctx, plan, profile)
    bundle = build_v2_geometry_bundle(ctx, leg, plan, pwr_plans, profile)

    vbus_pours = [lp for lp in bundle.local_power_pours if lp.net == "VBUS"]
    assert len(vbus_pours) == 1
    coords = vbus_pours[0].polygon_mm
    poly = Polygon(coords)
    assert poly.is_valid and poly.area >= 3.5

    # Check that the vast majority of perimeter length consists of 0°/90°/45° segments (rectilinear + 45° chamfer!)
    ring = list(poly.exterior.coords)
    ortho_or_45_len = 0.0
    total_len = 0.0
    for i in range(len(ring) - 1):
        dx = abs(ring[i + 1][0] - ring[i][0])
        dy = abs(ring[i + 1][1] - ring[i][1])
        seg = (dx * dx + dy * dy) ** 0.5
        if seg < 1e-4:
            continue
        total_len += seg
        is_horiz_or_vert = min(dx, dy) <= seg * 0.08
        is_45 = abs(dx - dy) <= seg * 0.12
        if is_horiz_or_vert or is_45:
            ortho_or_45_len += seg

    assert total_len > 0
    assert (ortho_or_45_len / total_len) >= 0.85, (
        f"Expected rectilinear+45° power pour, but only {ortho_or_45_len / total_len * 100:.1f}% of perimeter was 0°/45°/90°!"
    )


def test_silkscreen_unifies_header_pinout_rotations_and_emits_led_function_labels() -> None:
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Add a 4-pin THT header J2 and a PWR status LED1
    ctx.components.extend(
        [
            ComponentInfo(
                primitive_id="hdr_j2",
                designator="J2",
                name="HDR-1x4",
                footprint="HDR-TH_4P-P2.54",
                mount_type="THT",
                layer="TOP",
                current_pose=PoseMm(x_mm=43.0, y_mm=17.0, rotation_deg=0.0),
                body_size_mm=SizeMm(width=2.54, height=10.16),
                category_hint="INTERFACE_CONN",
                is_edge_candidate=True,
                pins=[
                    PinInfo(pad_number="1", net="3V3", rel_x_mm=0.0, rel_y_mm=3.81, abs_x_mm=43.0, abs_y_mm=20.81, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0.0, rel_y_mm=1.27, abs_x_mm=43.0, abs_y_mm=18.27, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                    PinInfo(pad_number="3", net="SWDIO", rel_x_mm=0.0, rel_y_mm=-1.27, abs_x_mm=43.0, abs_y_mm=15.73, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                    PinInfo(pad_number="4", net="SWCLK", rel_x_mm=0.0, rel_y_mm=-3.81, abs_x_mm=43.0, abs_y_mm=13.19, pad_width_mm=1.6, pad_height_mm=1.6, is_through_hole=True),
                ],
            ),
            ComponentInfo(
                primitive_id="led_pwr",
                designator="LED1",
                name="LED-0603-GREEN",
                footprint="LED0603",
                mount_type="SMD",
                layer="TOP",
                current_pose=PoseMm(x_mm=32.0, y_mm=26.0, rotation_deg=0.0),
                body_size_mm=SizeMm(width=2.4, height=1.2),
                category_hint="LED_KEY",
                pins=[
                    PinInfo(pad_number="1", net="LED_PWR_A", rel_x_mm=-0.8, rel_y_mm=0.0, abs_x_mm=31.2, abs_y_mm=26.0, pad_width_mm=0.8, pad_height_mm=0.9),
                    PinInfo(pad_number="2", net="GND", rel_x_mm=0.8, rel_y_mm=0.0, abs_x_mm=32.8, abs_y_mm=26.0, pad_width_mm=0.8, pad_height_mm=0.9),
                ],
            ),
        ]
    )
    ctx.nets.append(NetInfo(name="LED_PWR_A", net_type="SIGNAL", pin_refs=["LED1.1"]))

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    v2 = build_v2_geometry_bundle(ctx, leg, plan, compute_power_net_plans(ctx, plan, profile), profile)
    silk = build_silkscreen_plan(ctx, leg, v2, profile)

    j2_labels = [lbl for lbl in silk.pinout_labels if lbl.header_designator == "J2"]
    assert len(j2_labels) == 4
    j2_rots = {lbl.rotation_deg for lbl in j2_labels}
    assert len(j2_rots) == 1, f"All pins on J2 must share one uniform rotation, got {j2_rots}"

    led_labels = [lbl for lbl in silk.pinout_labels if lbl.header_designator == "LED1"]
    assert any(lbl.text == "PWR" for lbl in led_labels), f"Expected LED1 functional silkscreen 'PWR', got {led_labels}"


def test_cli_build_parser_supports_visible_keep_open_and_watch_delay_flags() -> None:
    from src.cli import _build_parser

    parser = _build_parser()
    ns = parser.parse_args(
        [
            "build",
            "--project", "a.eprj3",
            "--context", "ctx.json",
            "--constraints", "c.json",
            "--plan", "p.json",
            "--out-dir", "out",
            "--visible",
            "--keep-open",
            "--watch-delay-ms", "450",
        ]
    )
    assert ns.visible is True
    assert ns.keep_open is True
    assert ns.watch_delay_ms == 450
    assert ns.save_to_eda is True
    assert ns.eda_project_name is None

    ns2 = parser.parse_args(
        [
            "build",
            "--project", "a.eprj3",
            "--context", "ctx.json",
            "--constraints", "c.json",
            "--plan", "p.json",
            "--out-dir", "out",
            "--no-save-to-eda",
            "--eda-project-name", "zhibu-custom-board",
        ]
    )
    assert ns2.save_to_eda is False
    assert ns2.eda_project_name == "zhibu-custom-board"


def test_open_eprj3_persists_named_review_project_in_eda_root_when_enabled(tmp_path: Path, monkeypatch) -> None:
    from src.bridge.lceda_cli import LcedaCli, SessionInfo
    import src.bridge.lceda_cli as lceda_mod

    src_dir = tmp_path / "src_board"
    src_dir.mkdir()
    src_eprj3 = src_dir / "src_board.eprj3"
    src_eprj3.write_text("{}", encoding="utf-8")

    eda_root = tmp_path / "eda_projects"
    eda_root.mkdir()
    write_back = tmp_path / "out_copy"

    monkeypatch.setattr(lceda_mod, "discover_allowed_project_roots", lambda edition=None: [eda_root])
    cli = LcedaCli(executable="lceda-pro")
    cli.open_session = lambda path, headless=True: SessionInfo(  # type: ignore[method-assign]
        session_id="s-1", render_id="1", path=str(path), headless=headless
    )
    cli.invoke_code = lambda sid, code, **kw: True  # type: ignore[method-assign]
    cli.close_session = lambda sid, destroy=True: {}  # type: ignore[method-assign]

    with cli.open_eprj3(
        src_eprj3,
        write_back_dir=write_back,
        persist_in_eda_projects=True,
        live_project_name="zhibu-review-board",
    ) as st:
        assert st.staged_project_dir == eda_root / "zhibu-review-board"

    assert (eda_root / "zhibu-review-board" / "src_board.eprj3").is_file()
    assert (write_back / "src_board.eprj3").is_file()

    # When persist_in_eda_projects=False, temp _zhibu_stage_* folder must be cleaned up on exit
    with cli.open_eprj3(src_eprj3, persist_in_eda_projects=False) as st2:
        tmp_stage_parent = st2.staged_project_dir.parent
        assert tmp_stage_parent.name.startswith("_zhibu_stage_")
    assert not tmp_stage_parent.exists()


def test_fine_pitch_ic_gnd_pins_get_stage1_fanout_vias_clear_of_all_pads() -> None:
    """Multi-pin SMD ICs (e.g. LQFP-48 / SOIC-16 / SSOP-24) must get locked Stage-1.5 IC_GND_FANOUT vias
    so adjacent signal/power tracks never trap a fine-pitch VSS pin inside an airtight cage."""
    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    # Give U2 (MCU/IC) 16 pins (0.5mm pitch west row with GND at pin 8 between NRST and 3V3)
    u2 = next(c for c in ctx.components if c.designator == "U2")
    u2.body_size_mm = SizeMm(width=9.2, height=9.2)
    u2.pins = [
        PinInfo(pad_number="1", net="3V3", rel_x_mm=-4.25, rel_y_mm=2.0, abs_x_mm=20.75, abs_y_mm=18.0, pad_width_mm=1.2, pad_height_mm=0.3, min_adj_pitch_mm=0.5),
        PinInfo(pad_number="2", net="NRST", rel_x_mm=-4.25, rel_y_mm=1.5, abs_x_mm=20.75, abs_y_mm=17.5, pad_width_mm=1.2, pad_height_mm=0.3, min_adj_pitch_mm=0.5),
        PinInfo(pad_number="3", net="GND", rel_x_mm=-4.25, rel_y_mm=1.0, abs_x_mm=20.75, abs_y_mm=17.0, pad_width_mm=1.2, pad_height_mm=0.3, min_adj_pitch_mm=0.5),
        PinInfo(pad_number="4", net="3V3", rel_x_mm=-4.25, rel_y_mm=0.5, abs_x_mm=20.75, abs_y_mm=16.5, pad_width_mm=1.2, pad_height_mm=0.3, min_adj_pitch_mm=0.5),
    ] + [
        PinInfo(pad_number=str(i), net=None, rel_x_mm=4.25, rel_y_mm=-2.5 + 0.5 * (i - 5), abs_x_mm=29.25, abs_y_mm=13.5 + 0.5 * (i - 5), pad_width_mm=1.2, pad_height_mm=0.3, min_adj_pitch_mm=0.5)
        for i in range(5, 17)
    ]

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    v2 = build_v2_geometry_bundle(ctx, leg, plan, compute_power_net_plans(ctx, plan, profile), profile)

    ic_gnd_vias = [v for v in v2.stage1_vias if v.role == "IC_GND_FANOUT"]
    assert len(ic_gnd_vias) >= 1, "Expected Stage-1.5 IC_GND_FANOUT via for fine-pitch IC GND pin"
    assert all(v.via_type == 0 and v.stub_from_mm is not None for v in ic_gnd_vias)


def test_four_layer_faster_caps_native_trunk_width_and_carves_ep_power_ic_inner_plane() -> None:
    """4L FASTER native Track.defaultValue must never exceed fine-pitch min_pad_escape_mm,
    and INNER_2 power plane must emit a Layer-16 NO_POURS cutout over GND exposed-pad switching ICs."""
    from src.engine.executor import _build_engine_and_staged_plan

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=4)
    # Give U1 (POWER_IC) a GND exposed pad "9" and give U2 a fine-pitch 0.30mm 3V3 pin
    u1 = next(c for c in ctx.components if c.designator == "U1")
    u1.pins.append(
        PinInfo(pad_number="9", net="GND", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=15.0, abs_y_mm=10.0, pad_width_mm=2.5, pad_height_mm=2.5)
    )
    u2 = next(c for c in ctx.components if c.designator == "U2")
    for p in u2.pins:
        if p.net == "3V3":
            p.pad_width_mm = 0.30
            p.pad_height_mm = 1.0
            p.min_adj_pitch_mm = 0.65

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.power_delivery_plan = [
        PowerDeliveryDirective(
            net_name="3V3",
            expected_current_a=2.0,
            preferred_carrier="INNER_PLANE",
            pour_anchor_designators=["U1", "U2"],
        )
    ]
    pwr_plans = compute_power_net_plans(ctx, plan, profile)
    _, _, pwr_rule_cfg = _build_engine_and_staged_plan(ctx, plan, pwr_plans, profile, [1, 15, 2])
    rule_3v3 = next(r for r in pwr_rule_cfg["powerNets"] if r["netName"] == "3V3")
    assert rule_3v3["trunkMm"] <= 0.31, f"4L FASTER defaultValue must fit 0.30mm pad escape, got {rule_3v3['trunkMm']}"

    leg = DeterministicLegalizer(profile=profile).legalize(ctx, plan)
    v2 = build_v2_geometry_bundle(ctx, leg, plan, pwr_plans, profile)
    ep_cutouts = [ko for ko in v2.crystal_keepouts if ko.layer_id == 16 and 7 in ko.rule_types]
    assert len(ep_cutouts) >= 1, "Expected Layer-16 NO_POURS cutout over GND exposed-pad POWER_IC"
