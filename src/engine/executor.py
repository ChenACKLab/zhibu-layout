"""Module 4 V2 executor:
  - Computes strict IPC-2152 + pad-geometry bounded power plans (trace width ladders + local copper pours)
  - Legalizes placement with screw-head keepouts, edge alignment, pin-facing rotation & ordered chains
  - Generates crystal NO_POURS/NO_WIRES + GND Via Fence + decoupling/thermal/stitching vias
  - Executes hardware-first staged locked routing, copper pours, and `.eprj3` writeback
"""

from __future__ import annotations

import inspect
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from shapely.geometry import Polygon

from src.bridge.lceda_cli import (
    EdaCliError,
    LcedaCli,
    parse_project_ref,
    resolve_eprj3_entry,
    sanitize_cloud_project_slug,
)
from src.bridge.units import mm_to_mil
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile, load_engineering_profile
from src.schemas.layout_plan import LayoutPlan

from .impedance_calc import ImpedancePlan, compute_impedance_plan
from .legalizer import DeterministicLegalizer, LegalizedLayout
from .power_calc import PowerNetPlan, compute_power_net_plans
from .silkscreen import SilkscreenPlan, build_silkscreen_plan
from .v2_geometry import V2GeometryBundle, build_v2_geometry_bundle

from src.paths import get_bridge_script_path

APPLY_ROUTE_SCRIPT = get_bridge_script_path("apply_layout_and_route.js")

LAYER_NAME_TO_EDA_ID: dict[str, int] = {
    "TOP": 1,
    "BOTTOM": 2,
    "INNER_1": 15,
    "INNER_2": 16,
    "INNER_3": 17,
    "INNER_4": 18,
    "INNER_5": 19,
    "INNER_6": 20,
    "INNER_7": 21,
    "INNER_8": 22,
}


@dataclass
class EngineExecutionResult:
    output_project_dir: Path
    output_eprj3_file: Path | None
    legalized: LegalizedLayout
    modified_count: int
    initial_ratlines: int
    router_backend: Literal["lceda_builtin", "freerouting_dsn_ses", "placement_only_fallback"]
    routing_state: str
    pour_results: list[dict[str, Any]]
    saved: bool
    engine_latency_sec: float
    warnings: list[str]
    power_plans: list[PowerNetPlan] = field(default_factory=list)
    v2_stats: dict[str, Any] = field(default_factory=dict)
    eda_project_eprj3: Path | None = None
    cloud_project_uuid: str | None = None
    cloud_project_name: str | None = None
    output_epro2_file: Path | None = None


def _build_pour_polygon_mil(context: BoardContext, inset_mm: float = 0.35) -> list[Any]:
    """Build an EasyEDA `TPCB_PolygonSourceArray` polyline inset from the board outline."""
    poly = Polygon(context.board.outline_polygon_mm)
    if not poly.is_valid:
        poly = poly.buffer(0)
    shrunk = poly.buffer(-inset_mm)
    target = shrunk if (not shrunk.is_empty and isinstance(shrunk, Polygon)) else poly
    coords = list(target.exterior.coords)[:-1]
    if len(coords) < 3:
        bx = context.board.bbox_mm
        coords = [
            (bx.min_x + inset_mm, bx.min_y + inset_mm),
            (bx.max_x - inset_mm, bx.min_y + inset_mm),
            (bx.max_x - inset_mm, bx.max_y - inset_mm),
            (bx.min_x + inset_mm, bx.max_y - inset_mm),
        ]
    arr: list[Any] = [mm_to_mil(coords[0][0]), mm_to_mil(coords[0][1]), "L"]
    for x, y in coords[1:]:
        arr.extend([mm_to_mil(x), mm_to_mil(y)])
    arr.extend([mm_to_mil(coords[0][0]), mm_to_mil(coords[0][1])])
    return arr


def _compute_connector_shell_keepouts_mil(
    context: BoardContext,
    legalized: LegalizedLayout,
) -> list[dict[str, Any]]:
    """Derive temporary NO_WIRES keepout zones over MIXED-mount edge connector metal shells."""
    keepouts: list[dict[str, Any]] = []
    comp_map = {c.designator: c for c in context.components}
    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp or comp.category_hint != "INTERFACE_CONN" or comp.mount_type != "MIXED":
            continue
        smd_pts = [
            placed.pin_world_coords[p.pad_number]
            for p in comp.pins
            if not p.is_through_hole and p.pad_number in placed.pin_world_coords
        ]
        tht_pts = [
            placed.pin_world_coords[p.pad_number]
            for p in comp.pins
            if p.is_through_hole and p.pad_number in placed.pin_world_coords
        ]
        if not smd_pts or not tht_pts:
            continue

        smd_xs = [pt[0] for pt in smd_pts]
        smd_ys = [pt[1] for pt in smd_pts]
        tht_xs = [pt[0] for pt in tht_pts]
        tht_ys = [pt[1] for pt in tht_pts]
        smd_cx = sum(smd_xs) / len(smd_xs)
        smd_cy = sum(smd_ys) / len(smd_ys)
        tht_cx = sum(tht_xs) / len(tht_xs)
        tht_cy = sum(tht_ys) / len(tht_ys)

        margin = 0.55
        if abs(smd_cx - tht_cx) >= abs(smd_cy - tht_cy):
            y0, y1 = min(smd_ys) - 1.2, max(smd_ys) + 1.2
            if smd_cx > tht_cx:
                x0, x1 = min(tht_xs) + 0.2, min(smd_xs) - margin
            else:
                x0, x1 = max(smd_xs) + margin, max(tht_xs) - 0.2
        else:
            x0, x1 = min(smd_xs) - 1.2, max(smd_xs) + 1.2
            if smd_cy > tht_cy:
                y0, y1 = min(tht_ys) + 0.2, min(smd_ys) - margin
            else:
                y0, y1 = max(smd_ys) + margin, max(tht_ys) - 0.2

        # Guard: NEVER cover any SMD pad (e.g. 24-pin dual-row Type-C whose SMD rows sit between THT shield legs!)
        if any(
            (x0 - 0.25) <= sx <= (x1 + 0.25) and (y0 - 0.25) <= sy <= (y1 + 0.25)
            for sx, sy in smd_pts
        ):
            continue

        if (x1 - x0) >= 0.8 and (y1 - y0) >= 0.8:
            keepouts.append(
                {
                    "name": f"_ZP_SHELL_KO_{des}",
                    "layerId": 12,  # EPCB_LayerId.MULTI
                    "polygonMil": [
                        "R",
                        mm_to_mil(x0),
                        mm_to_mil(y1),
                        mm_to_mil(x1 - x0),
                        mm_to_mil(y1 - y0),
                        0,
                        0,
                    ],
                }
            )
    return keepouts


def _build_engine_and_staged_plan(
    context: BoardContext,
    plan: LayoutPlan,
    power_plans: list[PowerNetPlan],
    profile: EngineeringProfile,
    pour_layer_ids: list[int],
    impedance_plan: ImpedancePlan | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Build ULTRA_FAST engineConfig, stagedPlan, and native PCB_Drc powerRuleConfig with stackup impedance rules."""
    imp = impedance_plan or compute_impedance_plan(context, profile)
    min_clr_mil = imp.effective_clearance_mil
    sig_w_mil = imp.effective_signal_width_mil
    neck_mil = imp.effective_neck_mil
    clock_w_mil = imp.single_ended_clock_width_mil
    if imp.is_fine_pitch_board and context.stackup.copper_layer_count >= 4:
        # JLCPCB 4L free-tier compact 18/12 mil via fits cleanly between 0.40mm QFN & Type-C pads
        via_drill_mil = 12.0
        via_dia_mil = 18.0
    else:
        via_drill_mil = round(max(12.0, mm_to_mil(profile.routing_and_vias.via_drill_mm)), 1)
        via_dia_mil = round(max(24.0, mm_to_mil(profile.routing_and_vias.via_diameter_mm)), 1)
    base_via_cost = 25 if plan.via_policy.minimize_vias else 10

    # Partition nets strictly by electrical role
    diff_nets: set[str] = set()
    for dp in context.design_rules.diff_pairs:
        diff_nets.add(dp.pos_net)
        diff_nets.add(dp.neg_net)

    planned_power_names = {p.net_name for p in power_plans}
    inner_plane_nets: list[str] = [
        p.net_name
        for p in power_plans
        if p.delivery_mode == "INNER_PLANE" and context.stackup.copper_layer_count >= 4
    ]
    inner_plane_set = set(inner_plane_nets)
    stage1_nets: list[str] = []
    power_nets: list[str] = []
    signal_nets: list[str] = []
    all_non_gnd: list[str] = []

    for n in context.nets:
        if n.net_type == "GROUND" or n.name.upper() == "GND":
            continue
        all_non_gnd.append(n.name)
        if n.name in inner_plane_set:
            # Plane-carried power rails (e.g. +5V on INNER_2) are connected via vertical plane-drop vias!
            continue
        if n.name in diff_nets or n.net_type in {"DIFF", "CLOCK", "ANALOG"}:
            stage1_nets.append(n.name)
        elif n.net_type == "POWER" or n.name in planned_power_names:
            power_nets.append(n.name)
        else:
            signal_nets.append(n.name)

    # Group Stage-1 high-speed nets into compact logical batches (XTAL + 2-4 diff pairs per batch)
    # so JLCEDA ULTRA_FAST routes coupled 90Ω/100Ω diff pairs cleanly in 1-3s per batch without stalling!
    stage1_batches: list[dict[str, Any]] = []
    clk_nets_all = [n.name for n in context.nets if n.net_type == "CLOCK"]
    if clk_nets_all:
        stage1_batches.append({"name": "00_XTAL", "nets": clk_nets_all, "pairs": [], "layers": [1]})
    if context.design_rules.diff_pairs:
        dp_groups: dict[str, list[Any]] = {}
        for dp in context.design_rules.diff_pairs:
            u = dp.name.upper()
            if u.startswith("UP_TC_"):
                gk = "01_UP_TC"
            elif u.startswith("UP_"):
                gk = "02_UP_CORE"
            elif u.startswith("TC_"):
                gk = "03_P4_TC"
            elif u.startswith("P4_"):
                gk = "04_P4_CORE"
            elif u.startswith("P1_"):
                gk = "05_P1"
            elif u.startswith("P2_"):
                gk = "06_P2"
            elif u.startswith("P3_"):
                gk = "07_P3"
            else:
                parts = u.split("_")
                gk = f"08_{parts[0]}" if parts else "08_DIFF"
            dp_groups.setdefault(gk, []).append(dp)
        for gk in sorted(dp_groups.keys()):
            dps_in_g = dp_groups[gk]
            # Keep every batch <= 4 diff pairs (8 nets)
            for chunk_idx in range(0, len(dps_in_g), 4):
                chunk = dps_in_g[chunk_idx : chunk_idx + 4]
                c_nets: list[str] = []
                for dp in chunk:
                    c_nets.extend([dp.pos_net, dp.neg_net])
                suffix = f"_{chunk_idx // 4}" if chunk_idx > 0 else ""
                stage1_batches.append(
                    {
                        "name": f"{gk}{suffix}",
                        "nets": c_nets,
                        "pairs": [{"name": dp.name, "p": dp.pos_net, "n": dp.neg_net} for dp in chunk],
                        "layers": [1, 2],
                    }
                )

    # On 4-layer boards (TOP / INNER_1=GND / INNER_2=POWER+LOW_SPEED / BOTTOM):
    # - High-speed diff pairs & clocks stay strictly on outer signal layers [1, 2] over unbroken INNER_1 GND!
    # - Low-speed signals & secondary power rails can use [1, 2, 16] (NEVER 15 = INNER_1 solid GND!)
    is_4l_plane_stackup = context.stackup.copper_layer_count == 4
    route_layers_4l_sig = [1, 2, 16] if (is_4l_plane_stackup and len(context.design_rules.diff_pairs) >= 6) else [1, 2]

    # Strictly calculated per-power-net classes (pad-bounded + IPC-2152!)
    power_classes: list[dict[str, Any]] = []
    power_rule_nets: list[dict[str, Any]] = []
    pad_connections: dict[str, str] = {}
    for idx, pspec in enumerate(power_plans):
        p_cls: dict[str, Any] = {
            "name": f"ZP_PWR_{pspec.net_name}",
            "nets": [pspec.net_name],
            "widths": pspec.widths_mil,
            "neck": pspec.neck_mil,
            "priority": max(70, 100 - idx * 5),
            "viaCost": max(10, base_via_cost - 6),
        }
        if is_4l_plane_stackup:
            p_cls["layers"] = route_layers_4l_sig
        power_classes.append(p_cls)
        # On 4+ layer boards, cap native Track.defaultValue at <= 92% of min_pad_escape_mm so
        # native DRC & fallback FASTER never deadlock on fine-pitch 0.5-0.65mm IC pins.
        native_trunk_mm = pspec.trunk_width_mm
        if context.stackup.copper_layer_count >= 4:
            safe_4l_default = max(pspec.neck_mm, round(pspec.min_pad_escape_mm * 0.92, 4))
            native_trunk_mm = min(pspec.trunk_width_mm, safe_4l_default)
        power_rule_nets.append(
            {
                "netName": pspec.net_name,
                "trunkMm": native_trunk_mm,
                "neckMm": pspec.neck_mm,
            }
        )
        pad_connections[pspec.net_name] = pspec.pad_connection_mode

    stage1_classes: list[dict[str, Any]] = []
    clk_nets = [n.name for n in context.nets if n.net_type == "CLOCK"]
    analog_nets = [n.name for n in context.nets if n.net_type == "ANALOG"]
    if clk_nets:
        stage1_classes.append(
            {
                "name": "ZP_CLOCK",
                "nets": clk_nets,
                "width": clock_w_mil,
                "neck": neck_mil,
                "priority": 100,
                "viaCost": 500,
                "layers": [1],
            }
        )
    if analog_nets:
        stage1_classes.append(
            {
                "name": "ZP_ANALOG",
                "nets": analog_nets,
                "width": sig_w_mil,
                "neck": neck_mil,
                "priority": 95,
                "viaCost": 300,
                "layers": [1],
            }
        )
    if not stage1_classes and stage1_nets:
        default_hs_w = imp.diff_rules[0].width_mil if imp.diff_rules else sig_w_mil
        stage1_classes.append(
            {
                "name": "ZP_HS_DEFAULT",
                "nets": stage1_nets,
                "width": default_hs_w,
                "neck": neck_mil,
                "priority": 95,
                "viaCost": 300,
                "layers": [1, 2],
            }
        )

    sig_cls: dict[str, Any] = {
        "name": "ZP_SIGNAL",
        "nets": ["*"],
        "width": sig_w_mil,
        "neck": neck_mil,
        "priority": 50,
        "viaCost": base_via_cost,
    }
    if is_4l_plane_stackup:
        sig_cls["layers"] = route_layers_4l_sig
    signal_classes = [sig_cls]

    extra_pairs: list[dict[str, str]] = []
    pair_classes: list[dict[str, Any]] = []
    if context.design_rules.diff_pairs:
        for dp in context.design_rules.diff_pairs:
            extra_pairs.append({"name": dp.name, "p": dp.pos_net, "n": dp.neg_net})
        for drule in imp.diff_rules:
            pair_classes.append(
                {
                    "name": drule.group_name,
                    "pairs": list(drule.pair_names),
                    "width": drule.width_mil,
                    "gap": drule.gap_mil,
                    "guard": drule.guard_mil,
                    "viaCost": drule.via_cost,
                    "layers": list(drule.layers),
                }
            )

    rules_dict: dict[str, Any] = {
        "clearance": round(min_clr_mil, 2),
        "padClearance": round(min_clr_mil, 2),
        "edge": 12.0,
        "width": sig_w_mil,
        "via": {"d": via_dia_mil, "h": via_drill_mil},
    }
    if profile.routing_and_vias.forbid_via_in_smd_pad:
        rules_dict["viaInPadMin"] = 9999.0  # Disables via-in-pad in ULTRA_FAST!
        rules_dict["viaPadGap"] = round(min_clr_mil, 2)

    engine_cfg: dict[str, Any] = {
        "rules": rules_dict,
        "classes": power_classes + stage1_classes + signal_classes,
    }
    if extra_pairs:
        engine_cfg["extraPairs"] = extra_pairs
        engine_cfg["pairClasses"] = pair_classes

    # Resolve signal vs power order from plan (explicit override) or engineer profile (default authority)
    profile_order = (
        "AFTER_SIGNALS"
        if profile.routing_and_vias.power_routing_order == "after_signals"
        else "JOINT_WITH_CLASS_RULES"
    )
    effective_order = plan.power_routing_order if plan.power_routing_order is not None else profile_order

    staged_plan: dict[str, Any] = {
        "enabled": context.stackup.copper_layer_count <= 4,
        "powerRoutingOrder": effective_order,
        "allNonGndNets": all_non_gnd,
        "innerPlaneNets": inner_plane_nets,
        "stage1Nets": stage1_nets,
        "stage1Batches": stage1_batches,
        "signalNets": signal_nets,
        "powerNets": power_nets,
        "stage1Classes": stage1_classes,
        "signalClasses": signal_classes,
        "powerClasses": power_classes,
    }

    diff_rule_mm: dict[str, float] | None = None
    if imp.diff_rules:
        # Use primary high-speed diff pair geometry (e.g. 90Ω USB 5mil/5mil) for native JLCEDA Differential Pair rule
        r0 = imp.diff_rules[0]
        diff_rule_mm = {
            "widthMm": r0.width_mm,
            "gapMm": r0.gap_mm,
            "targetOhm": r0.target_impedance_ohm,
        }

    power_rule_config: dict[str, Any] = {
        "thermalSpokeWidthMm": profile.electrical.thermal_spoke_width_mm,
        "padConnections": pad_connections,
        "powerNets": power_rule_nets,
        "signalTrackMm": round(sig_w_mil * 0.0254, 4),
        "minTrackMm": round(neck_mil * 0.0254, 4),
        "diffPairRule": diff_rule_mm,
    }

    return engine_cfg, staged_plan, power_rule_config


class LayoutEngineExecutor:
    """Executes deterministic V2 legalization, IPC/pad power calc, staged locked routing, active vias, and copper pours."""

    def __init__(
        self,
        *,
        cli: LcedaCli | None = None,
        profile: EngineeringProfile | None = None,
        legalizer: DeterministicLegalizer | None = None,
    ) -> None:
        self.cli = cli or LcedaCli()
        self.profile = profile or load_engineering_profile()
        self.legalizer = legalizer or DeterministicLegalizer(profile=self.profile)

    def execute(
        self,
        *,
        project_path: str | Path,
        context: BoardContext,
        plan: LayoutPlan,
        output_project_dir: str | Path,
        router_preference: Literal["builtin", "none"] = "builtin",
        autoroute_timeout_sec: int = 120,
        headless: bool = True,
        keep_open: bool = False,
        watch_delay_ms: int = 350,
        save_to_eda_projects: bool = True,
        eda_project_name: str | None = None,
        save_target: Literal["auto", "cloud", "local"] = "auto",
        cloud_team: str | None = None,
        cloud_folder_uuid: str | None = None,
        cloud_in_place: bool = False,
    ) -> EngineExecutionResult:
        t0 = time.perf_counter()
        warnings: list[str] = []

        # 1. Deterministic IPC-2152 + Pad-Bounded Power Calculation & Stackup Impedance Plan
        power_plans = compute_power_net_plans(context, plan, self.profile)
        impedance_plan = compute_impedance_plan(context, self.profile)

        # 2. Deterministic V2 Legalization (zero LLM coordinates)
        legalized = self.legalizer.legalize(context, plan)
        warnings.extend(legalized.diagnostics.warnings)

        # 3. Deterministic V2 Geometry (Crystal Keepout + Via Fence + Decoupling/Thermal Vias + Local Power Pours + Stitch Vias)
        v2_geom: V2GeometryBundle = build_v2_geometry_bundle(
            context, legalized, plan, power_plans, self.profile
        )

        # 3.5 Deterministic Silkscreen Legalizer (0 collisions, 0 upside-down text, optional THT header pinout labels)
        silk_plan: SilkscreenPlan = build_silkscreen_plan(
            context, legalized, v2_geom, self.profile
        )

        # Build EDA writeback payload (mm -> mil), tagged with category for live watch choreography
        cat_by_des = {c.designator: c.category_hint for c in context.components}
        placements_payload = [
            {
                "primitiveId": p.primitive_id,
                "designator": p.designator,
                "category": cat_by_des.get(p.designator, "OTHER"),
                "layerId": LAYER_NAME_TO_EDA_ID.get(p.layer, 1),
                "xMil": mm_to_mil(p.x_mm),
                "yMil": mm_to_mil(p.y_mm),
                "rotationDeg": round(p.rotation_deg % 360.0, 2),
            }
            for p in sorted(legalized.placements.values(), key=lambda x: x.designator)
        ]

        pour_layer_ids = [
            LAYER_NAME_TO_EDA_ID[lyr]
            for lyr in plan.via_policy.ground_pour_layers
            if lyr in LAYER_NAME_TO_EDA_ID
        ]
        if not pour_layer_ids:
            pour_layer_ids = [1, 2]
        pour_poly_mil = _build_pour_polygon_mil(context, inset_mm=self.profile.mechanical.pour_board_inset_mm)

        engine_config, staged_plan, power_rule_config = _build_engine_and_staged_plan(
            context, plan, power_plans, self.profile, pour_layer_ids, impedance_plan=impedance_plan
        )
        shell_keepouts = _compute_connector_shell_keepouts_mil(context, legalized)

        # Pure JLCEDA-native routing (zero external Java/FreeRouting dependencies):
        # - 2L boards & sparse 4L boards: native JLCEDA ULTRA_FAST (2) staged pipeline
        # - Dense 4L+ boards: native JLCEDA ULTRA_FAST joint on [1, 2, 16] keeping INNER_1 GND unbroken
        #   (for dense 4L+ high-speed boards, prefer the V3 4-command exoskeleton + official easyeda-cli workflow!)
        has_bottom_smd = any(
            p.layer == "BOTTOM" and cat_by_des.get(p.designator) != "MOUNTING"
            for p in legalized.placements.values()
        )
        is_dense_4l_plus = (
            context.stackup.copper_layer_count >= 6
            or (
                context.stackup.copper_layer_count == 4
                and (has_bottom_smd or len(context.design_rules.diff_pairs) >= 8)
            )
        )

        effective_router_mode = "none" if router_preference == "none" else "builtin"
        route_optimization = 0 if context.stackup.copper_layer_count >= 6 else 2
        if is_dense_4l_plus:
            staged_plan["enabled"] = False

        out_dir = Path(output_project_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        proj_ref = parse_project_ref(project_path)

        # Resolve execution target: JLCEDA Cloud (ONLINE mode) vs local `.eprj3`
        try:
            detected_run_mode = str(self.cli.mode_query() or "").upper()
        except Exception:
            detected_run_mode = "HALF_OFFLINE"

        if save_target == "local":
            if proj_ref.kind != "eprj3":
                raise EdaCliError(
                    f"`--save-target local` requires a local `.eprj3` project input, got: {project_path}",
                    code="LOCAL_REQUIRES_EPRJ3",
                )
            use_cloud = False
        elif save_target == "cloud" or proj_ref.kind in {"cloud", "epro"}:
            if detected_run_mode != "ONLINE":
                raise EdaCliError(
                    f"JLCEDA Cloud execution requires the desktop client to be in ONLINE mode "
                    f"(current mode: '{detected_run_mode}'). Switch JLCEDA Pro to 全在线模式 and sign in, "
                    "or pass `--save-target local` for local `.eprj3` builds.",
                    code="CLOUD_REQUIRES_ONLINE_MODE",
                )
            if proj_ref.kind == "eprj3":
                raise EdaCliError(
                    "Opening a local `.eprj3` folder via CLI in JLCEDA Pro v4.1.x silently downgrades the running "
                    "bridge from ONLINE to HALF_OFFLINE until restart. In ONLINE mode, pass a JLCEDA Cloud project "
                    "(`cloud:<uuid>`, discoverable via `zhibu-layout cloud list`) or a `.epro2`/`.epro` archive.",
                    code="EPRJ3_IN_ONLINE_MODE",
                )
            use_cloud = True
        else:
            # save_target == "auto" with local `.eprj3`:
            # Protect the user's live ONLINE bridge from silent downgrade if they pass a local `.eprj3`!
            if detected_run_mode == "ONLINE" and save_to_eda_projects:
                raise EdaCliError(
                    "JLCEDA Pro is currently in ONLINE (Cloud) mode. Opening a local `.eprj3` folder via CLI "
                    "would downgrade the running bridge to HALF_OFFLINE until restart. Pass a cloud project "
                    "(`cloud:<uuid>`, see `zhibu-layout cloud list`) or `.epro2`/`.epro` archive to build natively "
                    "in JLCEDA Cloud, or pass `--save-target local` to explicitly run a local `.eprj3` build.",
                    code="EPRJ3_IN_ONLINE_MODE",
                )
            use_cloud = False

        invoke_args = {
            "boardName": context.project.board_name,
            "placements": placements_payload,
            "pourLayers": pour_layer_ids,
            "pourPolygonMil": pour_poly_mil,
            "routerMode": effective_router_mode,
            "routeOptimization": route_optimization,
            "engineConfig": engine_config,
            "stagedPlan": staged_plan,
            "powerRuleConfig": power_rule_config,
            "shellKeepouts": shell_keepouts,
            "crystalKeepouts": [ck.to_eda_mil() for ck in v2_geom.crystal_keepouts],
            "crystalGndBridges": v2_geom.crystal_gnd_bridges,
            "stage1Vias": [v.to_eda_mil() for v in v2_geom.stage1_vias],
            "crystalFenceVias": [v.to_eda_mil() for v in v2_geom.crystal_fence_vias],
            "stitchingViaCandidates": [v.to_eda_mil() for v in v2_geom.stitching_via_candidates],
            "localPowerPours": [lp.to_eda_mil() for lp in v2_geom.local_power_pours],
            "silkscreenPlan": silk_plan.to_eda_mil(),
            "watchMode": not headless,
            "watchDelayMs": int(watch_delay_ms) if not headless else 0,
            "autoRouteTimeoutMs": autoroute_timeout_sec * 1000,
        }
        invoke_timeout_ms = max(420000, (autoroute_timeout_sec + 240) * 1000)

        def _run_session_pipeline(session_id: str) -> tuple[dict[str, Any], Literal["lceda_builtin", "placement_only_fallback"], str, list[dict[str, Any]], bool]:
            res_local = self.cli.invoke_file(
                session_id,
                APPLY_ROUTE_SCRIPT,
                args=invoke_args,
                timeout_ms=invoke_timeout_ms,
            )
            r_info = res_local.get("routingInfo") or {}
            p_res = list(res_local.get("pourResults") or [])
            sv = bool(res_local.get("saved", False))
            r_backend: Literal["lceda_builtin", "placement_only_fallback"] = (
                "lceda_builtin" if r_info.get("backend") == "lceda_builtin" else "placement_only_fallback"
            )
            r_state = str(r_info.get("state") or "unknown")

            if res_local.get("applyErrors"):
                warnings.extend([str(e) for e in res_local["applyErrors"]])
            if r_info.get("error"):
                warnings.append(f"Routing detail: {r_info['error']}")
            return res_local, r_backend, r_state, p_res, sv

        live_session_id: str | None = None
        live_eprj3_path: str | None = None
        eda_project_eprj3: Path | None = None
        out_eprj3: Path | None = None
        cloud_project_uuid: str | None = None
        cloud_project_name: str | None = None
        output_epro2_file: Path | None = None

        if use_cloud:
            target_friendly = eda_project_name or f"智布-{context.project.name}"
            ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
            cloud_slug = f"{sanitize_cloud_project_slug(target_friendly)}-{ts_slug}"
            backup_epro2 = out_dir / f"{sanitize_cloud_project_slug(target_friendly)}.epro2"

            # Always close the build session on exit in Cloud mode (`keep_open=False`) so JLCEDA Cloud
            # releases its exclusive document edit lock before FreshSessionEvaluator reopens the project!
            # (`run_build` reopens the verified Cloud board visibly after DRC verification if `--keep-open`.)
            open_sig = inspect.signature(self.cli.open_cloud_project)
            supports_single_session = "clone_from_uuid" in open_sig.parameters

            if supports_single_session and proj_ref.kind == "cloud" and proj_ref.cloud_uuid and not cloud_in_place:
                open_cm = self.cli.open_cloud_project(
                    None,
                    headless=headless,
                    keep_open=False,
                    export_epro2_path=backup_epro2,
                    clone_from_uuid=proj_ref.cloud_uuid,
                    friendly_name=target_friendly,
                    project_name=cloud_slug,
                    team_hint=cloud_team,
                    folder_uuid=cloud_folder_uuid,
                )
            elif supports_single_session and proj_ref.kind == "epro" and proj_ref.path is not None:
                open_cm = self.cli.open_cloud_project(
                    None,
                    headless=headless,
                    keep_open=False,
                    export_epro2_path=backup_epro2,
                    import_epro2_path=proj_ref.path,
                    friendly_name=target_friendly,
                    project_name=cloud_slug,
                    description=f"智布 Layout (zhibu-layout) 全在线云端自动布局布线工程 | {context.project.name}",
                    team_hint=cloud_team,
                    folder_uuid=cloud_folder_uuid,
                )
            else:
                if proj_ref.kind == "cloud" and proj_ref.cloud_uuid:
                    if cloud_in_place:
                        cloud_project_uuid = proj_ref.cloud_uuid
                        cloud_project_name = target_friendly
                    else:
                        cloned = self.cli.clone_cloud_project(
                            proj_ref.cloud_uuid,
                            friendly_name=target_friendly,
                            project_name=cloud_slug,
                            team_hint=cloud_team,
                            folder_uuid=cloud_folder_uuid,
                        )
                        cloud_project_uuid = cloned.uuid
                        cloud_project_name = cloned.friendly_name
                elif proj_ref.kind == "epro" and proj_ref.path is not None:
                    imported = self.cli.import_epro2_to_cloud(
                        proj_ref.path,
                        friendly_name=target_friendly,
                        project_name=cloud_slug,
                        description=f"智布 Layout (zhibu-layout) 全在线云端自动布局布线工程 | {context.project.name}",
                        team_hint=cloud_team,
                        folder_uuid=cloud_folder_uuid,
                    )
                    cloud_project_uuid = imported.uuid
                    cloud_project_name = imported.friendly_name
                open_cm = self.cli.open_cloud_project(
                    cloud_project_uuid,
                    headless=headless,
                    keep_open=False,
                    export_epro2_path=backup_epro2,
                )

            with open_cm as cloud_sess:
                cloud_project_uuid = cloud_sess.project_uuid
                cloud_project_name = target_friendly or cloud_sess.friendly_name
                res, router_backend, routing_state, pour_results, saved = _run_session_pipeline(
                    cloud_sess.session.session_id
                )

            if backup_epro2.is_file() and backup_epro2.stat().st_size > 0:
                output_epro2_file = backup_epro2
        else:
            _, src_eprj3 = resolve_eprj3_entry(project_path)
            target_eda_name = eda_project_name or f"zhibu-{context.project.name}"
            with self.cli.open_eprj3(
                src_eprj3,
                write_back_dir=out_dir,
                headless=headless,
                force_stage_copy=True,
                keep_open=bool(keep_open and not headless),
                persist_in_eda_projects=bool(save_to_eda_projects),
                live_project_name=target_eda_name,
            ) as staged:
                if save_to_eda_projects or (keep_open and not headless):
                    eda_project_eprj3 = staged.staged_eprj3_file.resolve()
                    live_eprj3_path = str(eda_project_eprj3).replace("\\", "/")
                if keep_open and not headless:
                    live_session_id = staged.session.session_id
                res, router_backend, routing_state, pour_results, saved = _run_session_pipeline(
                    staged.session.session_id
                )

            _, out_eprj3 = resolve_eprj3_entry(out_dir)
            pcb_files = list((out_dir / "pcb").glob("*.epcb2"))
            if not pcb_files or pcb_files[0].stat().st_size == 0:
                raise RuntimeError(f"Writeback verification failed: no non-empty .epcb2 under {out_dir / 'pcb'}")

        routing_info = res.get("routingInfo") or {}
        latency = round(time.perf_counter() - t0, 3)
        v2_stats = {
            "profile": self.profile.profile_name,
            "ruleApplyInfo": res.get("ruleApplyInfo"),
            "stages": routing_info.get("stages") or [],
            "stageTimingsMs": res.get("stageTimingsMs") or {},
            "diffTuneResults": res.get("diffTuneResults") or [],
            "crystalKeepoutCount": res.get("crystalKeepoutCount", 0),
            "viaStats": res.get("viaStats") or {},
            "localPowerPours": [lp.name for lp in v2_geom.local_power_pours],
            "silkscreen": {
                "enabled": silk_plan.enabled,
                "plannedDesignators": len(silk_plan.designators),
                "plannedPinoutLabels": len(silk_plan.pinout_labels),
                "plannedPortLabels": len(silk_plan.port_labels),
                "plannedHiddenCrowded": silk_plan.hidden_crowded_count,
                "plannedFallbackCount": silk_plan.fallback_count,
                **(res.get("silkscreenStats") or {}),
            },
            "impedancePlan": impedance_plan.to_traceable_dict(),
            "liveWatch": {
                "enabled": not headless,
                "keepOpen": bool(keep_open and not headless),
                "liveSessionId": live_session_id,
                "liveProjectEprj3": live_eprj3_path,
            },
            "cloud": {
                "enabled": use_cloud,
                "projectUuid": cloud_project_uuid,
                "friendlyName": cloud_project_name,
                "inPlace": bool(use_cloud and proj_ref.kind == "cloud" and cloud_in_place),
                "outputEpro2": str(output_epro2_file).replace("\\", "/") if output_epro2_file else None,
            },
            "powerCalcTable": [p.to_traceable_dict() for p in power_plans],
        }
        return EngineExecutionResult(
            output_project_dir=out_dir,
            output_eprj3_file=out_eprj3,
            legalized=legalized,
            modified_count=int(res.get("modifiedCount", 0)),
            initial_ratlines=int(res.get("initialRatlines", 0)),
            router_backend=router_backend,
            routing_state=routing_state,
            pour_results=pour_results,
            saved=saved,
            engine_latency_sec=latency,
            warnings=warnings,
            power_plans=power_plans,
            v2_stats=v2_stats,
            eda_project_eprj3=eda_project_eprj3,
            cloud_project_uuid=cloud_project_uuid,
            cloud_project_name=cloud_project_name,
            output_epro2_file=output_epro2_file,
        )
