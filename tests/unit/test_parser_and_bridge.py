"""Unit tests for Module 1 (board parser) and CLI bridge helpers."""

from __future__ import annotations

import math
from pathlib import Path

from src.bridge.lceda_cli import resolve_eprj3_entry
from src.bridge.units import MIL_TO_MM, mil_to_mm, mm_to_mil
from src.parser.board_parser import normalize_raw_board


def test_mil_mm_roundtrip_precision() -> None:
    assert math.isclose(mil_to_mm(1000.0), 25.4, rel_tol=1e-6)
    assert math.isclose(mm_to_mil(25.4), 1000.0, rel_tol=1e-4)
    assert math.isclose(mil_to_mm(mm_to_mil(12.345)), 12.345, abs_tol=0.002)
    assert MIL_TO_MM == 0.0254


def test_normalize_raw_board_handles_multilayer_outline_holes_and_clusters() -> None:
    # 50mm x 40mm outline in mil -> 1968.504 mil x 1574.803 mil
    w_mil = mm_to_mil(50.0)
    h_mil = mm_to_mil(40.0)
    raw = {
        "project": {
            "name": "demo_4layer_board",
            "uuid": "proj-uuid-1",
            "boardName": "Board1",
            "pcbUuid": "pcb-uuid-1",
            "pcbName": "PCB1",
        },
        "canvasOrigin": {"offsetX": 0.0, "offsetY": 0.0},
        "copperLayerCount": 4,
        "allLayers": [
            {"id": 1, "name": "TopLayer", "type": "SIGNAL"},
            {"id": 15, "name": "InnerLayer1", "type": "PLANE"},
            {"id": 16, "name": "InnerLayer2", "type": "PLANE"},
            {"id": 2, "name": "BottomLayer", "type": "SIGNAL"},
            {"id": 3, "name": "TopSilkLayer", "type": "SILKSCREEN"},
        ],
        "rules": {
            "configName": "JLC_4L",
            "config": {"clearance": 6.0, "trackWidth": 6.0, "viaDrill": 12.0, "viaDiameter": 24.0},
            "netClasses": [],
            "diffPairs": [{"name": "USB_DIFF", "positiveNet": "USB_DP", "negativeNet": "USB_DM"}],
            "eqGroups": [],
        },
        "outlinePolylines": [],
        "outlineLines": [
            {"id": "l1", "x1": 0, "y1": 0, "x2": w_mil, "y2": 0},
            {"id": "l2", "x1": w_mil, "y1": 0, "x2": w_mil, "y2": h_mil},
            {"id": "l3", "x1": w_mil, "y1": h_mil, "x2": 0, "y2": h_mil},
            {"id": "l4", "x1": 0, "y1": h_mil, "x2": 0, "y2": 0},
        ],
        "keepoutRegions": [],
        "components": [
            {
                "primitiveId": "e1",
                "designator": "U1",
                "name": "STM32F103C8T6",
                "supplierId": "C8734",
                "manufacturer": "ST",
                "manufacturerId": "STM32F103C8T6",
                "footprint": "LQFP-48",
                "layer": 1,
                "x": mm_to_mil(25.0),
                "y": mm_to_mil(20.0),
                "rotation": 0,
                "locked": False,
                "pins": [
                    {"padId": "p1", "padNumber": "1", "net": "3V3", "layer": 1, "x": mm_to_mil(21.0), "y": mm_to_mil(20.0), "pad": ["RECT", 16, 40], "hole": None},
                    {"padId": "p2", "padNumber": "2", "net": "GND", "layer": 1, "x": mm_to_mil(29.0), "y": mm_to_mil(20.0), "pad": ["RECT", 16, 40], "hole": None},
                    {"padId": "p3", "padNumber": "32", "net": "USB_DM", "layer": 1, "x": mm_to_mil(25.0), "y": mm_to_mil(16.0), "pad": ["RECT", 16, 40], "hole": None},
                    {"padId": "p4", "padNumber": "33", "net": "USB_DP", "layer": 1, "x": mm_to_mil(25.0), "y": mm_to_mil(24.0), "pad": ["RECT", 16, 40], "hole": None},
                ],
            },
            {
                "primitiveId": "e2",
                "designator": "C1",
                "name": "100nF",
                "supplierId": "C14663",
                "footprint": "C0603",
                "layer": 2,
                "x": mm_to_mil(22.0),
                "y": mm_to_mil(18.0),
                "rotation": 90,
                "locked": False,
                "pins": [
                    {"padId": "p5", "padNumber": "1", "net": "3V3", "layer": 2, "x": mm_to_mil(22.0), "y": mm_to_mil(17.2), "pad": ["RECT", 32, 36], "hole": None},
                    {"padId": "p6", "padNumber": "2", "net": "GND", "layer": 2, "x": mm_to_mil(22.0), "y": mm_to_mil(18.8), "pad": ["RECT", 32, 36], "hole": None},
                ],
            },
            {
                "primitiveId": "e3",
                "designator": "J1",
                "name": "TYPE-C-16P",
                "supplierId": "C165948",
                "footprint": "USB-C-SMD",
                "layer": 1,
                "x": mm_to_mil(4.0),
                "y": mm_to_mil(20.0),
                "rotation": 0,
                "locked": False,
                "pins": [
                    {"padId": "p7", "padNumber": "A6", "net": "USB_DP", "layer": 1, "x": mm_to_mil(5.0), "y": mm_to_mil(20.5), "pad": ["RECT", 14, 40], "hole": None},
                    {"padId": "p8", "padNumber": "A7", "net": "USB_DM", "layer": 1, "x": mm_to_mil(5.0), "y": mm_to_mil(19.5), "pad": ["RECT", 14, 40], "hole": None},
                    {"padId": "p9", "padNumber": "S1", "net": "GND", "layer": 12, "x": mm_to_mil(4.0), "y": mm_to_mil(24.0), "pad": ["ROUND", 70], "hole": ["ROUND", 40]},
                ],
            },
        ],
        "standalonePads": [
            {"id": "mh1", "padNumber": "", "net": "GND", "layer": 12, "x": mm_to_mil(3.5), "y": mm_to_mil(3.5), "pad": ["ROUND", 200], "hole": ["ROUND", mm_to_mil(3.2)]},
        ],
        "schematicComponents": [
            {"sheetName": "P1", "designator": "U1", "name": "STM32F103C8T6", "x": 100, "y": 100},
            {"sheetName": "P1", "designator": "C1", "name": "100nF", "x": 160, "y": 120},
            {"sheetName": "P1", "designator": "J1", "name": "TYPE-C", "x": 800, "y": 100},
        ],
    }

    ctx = normalize_raw_board(raw, project_path="E:/demo/demo.eprj3", cli_version="4.1.128.eafc08c8", run_mode="ONLINE")

    assert ctx.stackup.copper_layer_count == 4
    assert math.isclose(ctx.board.bbox_mm.width, 50.0, abs_tol=0.05)
    assert math.isclose(ctx.board.bbox_mm.height, 40.0, abs_tol=0.05)
    assert len(ctx.board.mounting_holes) == 1
    assert math.isclose(ctx.board.mounting_holes[0].drill_diameter_mm, 3.2, abs_tol=0.05)

    comp_map = {c.designator: c for c in ctx.components}
    assert comp_map["U1"].category_hint == "MCU"
    assert comp_map["U1"].lcsc_part == "C8734"
    assert comp_map["C1"].category_hint == "DECOUPLING_CAP"
    assert comp_map["C1"].layer == "BOTTOM"
    assert comp_map["J1"].category_hint == "INTERFACE_CONN"
    assert comp_map["J1"].is_edge_candidate is True
    assert comp_map["J1"].mount_type == "MIXED"

    net_map = {n.name: n for n in ctx.nets}
    assert net_map["3V3"].net_type == "POWER"
    assert net_map["GND"].net_type == "GROUND"
    assert net_map["USB_DP"].net_type == "DIFF"

    # Schematic clustering separates (U1, C1) from J1
    assert len(ctx.schematic_clusters) == 2


def test_resolve_eprj3_entry_accepts_file_or_dir(tmp_path: Path) -> None:
    proj_dir = tmp_path / "my_board"
    proj_dir.mkdir()
    manifest = proj_dir / "my_board.eprj3"
    manifest.write_text("{}", encoding="utf-8")

    d1, f1 = resolve_eprj3_entry(manifest)
    d2, f2 = resolve_eprj3_entry(proj_dir)
    assert d1 == proj_dir.resolve() and f1 == manifest.resolve()
    assert d2 == proj_dir.resolve() and f2 == manifest.resolve()


def test_extract_polygon_handles_easyeda_rect_command() -> None:
    from src.parser.board_parser import _extract_polygon_points_mil

    pts = _extract_polygon_points_mil(["R", 100, 500, 1000, 400, 0, 0])
    assert pts == [(100.0, 500.0), (1100.0, 500.0), (1100.0, 100.0), (100.0, 100.0)]


def test_parser_resolves_template_names_and_active_copper_layers_only() -> None:
    raw = {
        "project": {"name": "two_layer_test", "uuid": "p1", "boardName": "Board1", "pcbUuid": "pcb1"},
        "canvasOrigin": {"offsetX": 0, "offsetY": 0},
        "copperLayerCount": 2,
        "allLayers": [
            {"id": 1, "name": "TopLayer", "type": "SIGNAL"},
            {"id": 2, "name": "BottomLayer", "type": "SIGNAL"},
            {"id": 15, "name": "InnerLayer1", "type": "PLANE"},
            {"id": 16, "name": "InnerLayer2", "type": "PLANE"},
        ],
        "rules": {"configName": "Default", "config": {}, "netClasses": [], "diffPairs": [], "eqGroups": []},
        "outlinePolylines": [{"id": "o1", "polygon": ["R", 0, 1000, 1000, 1000, 0, 0]}],
        "outlineLines": [],
        "keepoutRegions": [],
        "components": [
            {
                "primitiveId": "c1",
                "designator": "C1",
                "name": "={Value}",
                "supplierId": "C15850",
                "manufacturerId": "CL21A106",
                "otherProperty": {"Value": "10uF"},
                "footprint": "C0805",
                "layer": 1,
                "x": 500,
                "y": 500,
                "rotation": 0,
                "pins": [
                    {"padId": "p1", "padNumber": "1", "net": "LED_PWR_A", "layer": 1, "x": 460, "y": 500},
                    {"padId": "p2", "padNumber": "2", "net": "GND", "layer": 1, "x": 540, "y": 500},
                ],
            }
        ],
        "standalonePads": [],
        "schematicComponents": [],
    }
    ctx = normalize_raw_board(raw, project_path="E:/x/x.eprj3", cli_version="4.1.128")
    assert ctx.stackup.copper_layer_count == 2
    assert [l.layer_id for l in ctx.stackup.layers] == [1, 2]
    assert ctx.components[0].name == "10uF"
    net_map = {n.name: n.net_type for n in ctx.nets}
    assert net_map["LED_PWR_A"] == "SIGNAL"


def test_protection_devices_usblc6_and_ptc_fuse_never_misclassify_as_edge_connector() -> None:
    from src.parser.board_parser import _classify_component

    cat_d1, edge_d1 = _classify_component("D1", "USBLC6-2SC6", "SOT-23-6L", [], {})
    cat_f1, edge_f1 = _classify_component("F1", "BSMD1206-200-12V", "F1206", [], {})
    assert (cat_d1, edge_d1) == ("PROTECTION", False)
    assert (cat_f1, edge_f1) == ("PROTECTION", False)


def test_invoke_file_inlines_large_args_into_code_file_to_avoid_windows_32kb_limit(tmp_path: Path) -> None:
    from src.bridge.lceda_cli import LcedaCli

    script = tmp_path / "dummy.js"
    script.write_text("const a = __CLI__.args; return { len: a.blob.length };\n", encoding="utf-8")

    captured_cmds: list[list[str]] = []
    captured_code_contents: list[str] = []

    cli = LcedaCli(executable="lceda-pro")

    def fake_run_json(cmd_args: list[str], timeout_sec: float = 60.0) -> dict:
        captured_cmds.append(list(cmd_args))
        cf_idx = cmd_args.index("--code-file") + 1
        captured_code_contents.append(Path(cmd_args[cf_idx]).read_text(encoding="utf-8"))
        return {"ok": True, "value": {"ok": True}}

    cli._run_json = fake_run_json  # type: ignore[method-assign]

    huge_args = {"blob": "X" * 40000}
    res = cli.invoke_file("sess-1", script, args=huge_args, timeout_ms=30000)
    assert res == {"ok": True}
    assert len(captured_cmds) == 1
    assert "--args" not in captured_cmds[0], "Large args (>12KB) must NOT be passed via CLI --args (Windows WinError 206)"
    assert "return await (async (__CLI__) => {" in captured_code_contents[0]
    assert "X" * 100 in captured_code_contents[0]


def test_oshwhub_real_world_designators_and_power_nets_classify_accurately() -> None:
    """Real public OSHWHub schematics commonly use H1..H7 for pin headers, U* for screw terminals/XH/TVS/MOSFETs,
    and IN+/OUT+/VM for power buses. None of these may be misclassified."""
    from src.parser.board_parser import _classify_component, _classify_net
    from src.schemas.board_context import PinInfo

    two_pins = [
        PinInfo(pad_number="1", net="IN+", rel_x_mm=0.0, rel_y_mm=-1.27, abs_x_mm=0.0, abs_y_mm=-1.27, is_through_hole=True),
        PinInfo(pad_number="2", net="IN+", rel_x_mm=0.0, rel_y_mm=1.27, abs_x_mm=0.0, abs_y_mm=1.27, is_through_hole=True),
    ]
    one_hole = [
        PinInfo(pad_number="1", net="GND", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=0.0, abs_y_mm=0.0, is_through_hole=True),
    ]

    # Power nets from OSHWHub MP1584EN & TB6612 modules
    assert _classify_net("IN+", set()) == "POWER"
    assert _classify_net("OUT+", set()) == "POWER"
    assert _classify_net("VM", set()) == "POWER"
    assert _classify_net("3.3V", set()) == "POWER"
    assert _classify_net("SW", set()) == "SIGNAL"

    # Multi-pin H1..H7 headers -> INTERFACE_CONN (NOT MOUNTING!); 1-pad M3 hole H1 -> MOUNTING
    assert _classify_component("H1", "HDR-TH_2P-P2.54", "HDR-TH_2P-P2.54", two_pins, {"IN+": "POWER"}) == ("INTERFACE_CONN", True)
    assert _classify_component("H5", "DS1023-2*6P", "HDR-TH_12P-P2.54-2X6", two_pins, {}) == ("INTERFACE_CONN", True)
    assert _classify_component("H1", "M3_HOLE", "MOUNTING_M3", one_hole, {"GND": "GROUND"}) == ("MOUNTING", False)
    assert _classify_component("MH1", "", "", two_pins, {}) == ("MOUNTING", False)

    # U* screw terminals, XH2.54 connectors, TVS diodes, buck ICs, PMOS from OSHWHub TB6612
    assert _classify_component("U6", "DB301V-3.5-2P", "CONN-TH_2P-P3.50", two_pins, {}) == ("INTERFACE_CONN", True)
    assert _classify_component("U8", "XH2.54-6P", "CONN-TH_6P-P2.54_XH", two_pins, {}) == ("INTERFACE_CONN", True)
    assert _classify_component("U4", "SMBJ3.3A", "SMB_L4.5-W3.6", two_pins, {}) == ("PROTECTION", False)
    assert _classify_component("U2", "RT8289GSP", "SOP-8_EP", two_pins, {}) == ("POWER_IC", False)
    assert _classify_component("U5", "SI2393DS-T1-GE3", "SOT-23-3", two_pins, {}) == ("OTHER", False)


def test_power_calc_honors_explicit_high_current_non_power_nets_like_buck_sw_and_motor_phases() -> None:
    """When layout_plan.power_delivery_plan explicitly targets a switching node (SW) or motor phase (AO1),
    compute_power_net_plans must compute IPC-2152 width & local copper pour for it even if net_type == SIGNAL."""
    from src.engine.power_calc import compute_power_net_plans
    from src.knowledge import KnowledgeRetriever
    from src.planner import build_rule_based_baseline_plan
    from src.schemas.board_context import NetInfo, PinInfo
    from src.schemas.engineering_profile import EngineeringProfile
    from src.schemas.layout_plan import PowerDeliveryDirective
    from tests.unit.test_knowledge_funnel import _make_sample_context

    profile = EngineeringProfile()
    ctx = _make_sample_context(include_unknown_ic=False, copper_layers=2)
    u1 = next(c for c in ctx.components if c.designator == "U1")
    c1 = next(c for c in ctx.components if c.designator == "C3")
    u1.pins.append(PinInfo(pad_number="99", net="SW", rel_x_mm=1.0, rel_y_mm=0.0, abs_x_mm=16.0, abs_y_mm=10.0, pad_width_mm=1.2, pad_height_mm=1.2))
    c1.pins.append(PinInfo(pad_number="99", net="SW", rel_x_mm=0.0, rel_y_mm=0.0, abs_x_mm=20.0, abs_y_mm=10.0, pad_width_mm=1.2, pad_height_mm=1.2))
    ctx.nets.append(NetInfo(name="SW", net_type="SIGNAL", pin_refs=["U1.99", "C3.99"]))

    constraints = KnowledgeRetriever().retrieve(ctx)
    plan = build_rule_based_baseline_plan(ctx, constraints, iteration=1)
    plan.power_delivery_plan.append(
        PowerDeliveryDirective(
            net_name="SW",
            expected_current_a=3.0,
            preferred_carrier="LOCAL_COPPER_POUR",
            pour_anchor_designators=["U1", "C3"],
        )
    )
    plans = compute_power_net_plans(ctx, plan, profile)
    sw_plans = [p for p in plans if p.net_name == "SW"]
    assert len(sw_plans) == 1
    assert sw_plans[0].delivery_mode == "LOCAL_COPPER_POUR"
    assert sw_plans[0].pad_connection_mode == "DIRECT_CONNECT"
    assert sw_plans[0].ipc_min_width_mm > 1.0




