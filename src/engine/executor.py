"""Module 4 executor: Legalize placement, write back to `.eprj3`, autoroute (builtin / Freerouting), pour GND, and save."""

from __future__ import annotations

import base64
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from shapely.geometry import Polygon

from src.bridge.lceda_cli import LcedaCli, resolve_eprj3_entry
from src.bridge.units import mm_to_mil
from src.schemas.board_context import BoardContext
from src.schemas.layout_plan import LayoutPlan

from .legalizer import DeterministicLegalizer, LegalizedLayout

APPLY_ROUTE_SCRIPT = Path(__file__).resolve().parents[1] / "bridge" / "scripts" / "apply_layout_and_route.js"
IMPORT_SES_SCRIPT = Path(__file__).resolve().parents[1] / "bridge" / "scripts" / "import_ses_and_pour.js"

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
    output_eprj3_file: Path
    legalized: LegalizedLayout
    modified_count: int
    initial_ratlines: int
    router_backend: Literal["lceda_builtin", "freerouting_dsn_ses", "placement_only_fallback"]
    routing_state: str
    pour_results: list[dict[str, Any]]
    saved: bool
    engine_latency_sec: float
    warnings: list[str]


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
    # Format: [x0, y0, 'L', x1, y1, x2, y2, ..., x0, y0]
    arr: list[Any] = [mm_to_mil(coords[0][0]), mm_to_mil(coords[0][1]), "L"]
    for x, y in coords[1:]:
        arr.extend([mm_to_mil(x), mm_to_mil(y)])
    arr.extend([mm_to_mil(coords[0][0]), mm_to_mil(coords[0][1])])
    return arr


def _compute_connector_shell_keepouts_mil(
    context: BoardContext,
    legalized: LegalizedLayout,
) -> list[dict[str, Any]]:
    """Derive temporary NO_WIRES keepout zones over MIXED-mount edge connector metal shells.

    Prevents autorouters from taking shortcuts underneath USB-C / shielded connector housings
    and colliding with NPTH plastic alignment slots.
    """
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

        # Determine which axis separates SMD pin row from the connector shell body
        smd_xs = [pt[0] for pt in smd_pts]
        smd_ys = [pt[1] for pt in smd_pts]
        tht_xs = [pt[0] for pt in tht_pts]
        tht_ys = [pt[1] for pt in tht_pts]
        smd_cx = sum(smd_xs) / len(smd_xs)
        smd_cy = sum(smd_ys) / len(smd_ys)
        tht_cx = sum(tht_xs) / len(tht_xs)
        tht_cy = sum(tht_ys) / len(tht_ys)

        # Keepout spans between outer shell pins and 0.55 mm shy of the SMD pin row;
        # use layer 12 (MULTI) because NPTH alignment slots cut through ALL PCB layers!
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

        if (x1 - x0) >= 0.8 and (y1 - y0) >= 0.8:
            # EasyEDA rect: ['R', x_left, y_top, width, height, 0, 0]
            keepouts.append(
                {
                    "name": f"_ZHIBU_SHELL_KO_{des}",
                    "layerId": 12,  # EPCB_LayerId.MULTI (blocks TOP/BOTTOM/INNER through-board slot zone)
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


def _build_engine_config(
    context: BoardContext,
    plan: LayoutPlan,
    pour_layer_ids: list[int],
) -> dict[str, Any]:
    """Translate high-level `LayoutPlan` routing/via/pour policies into JLCEDA ULTRA_FAST `engineConfig` (mil)."""
    min_clr_mil = max(6.5, mm_to_mil(context.design_rules.min_clearance_mm) + 1.0)
    min_w_mil = max(6.0, mm_to_mil(context.design_rules.min_trace_width_mm))
    via_drill_mil = max(12.0, mm_to_mil(context.design_rules.min_via_drill_mm))
    via_dia_mil = max(24.0, mm_to_mil(context.design_rules.min_via_diameter_mm))

    base_via_cost = 25 if plan.via_policy.minimize_vias else 10

    classes: list[dict[str, Any]] = []
    # Power nets get wider widths and higher priority
    power_nets = [n.name for n in context.nets if n.net_type == "POWER"]
    if power_nets:
        classes.append(
            {
                "name": "ZHIBU_POWER",
                "nets": power_nets,
                "widths": [16.0, 12.0, 8.0],
                "neck": 6.0,
                "priority": 90,
                "viaCost": max(10, base_via_cost - 8),
            }
        )
    clock_nets = [n.name for n in context.nets if n.net_type == "CLOCK"]
    if clock_nets:
        classes.append(
            {
                "name": "ZHIBU_CLOCK",
                "nets": clock_nets,
                "width": max(8.0, min_w_mil),
                "priority": 95,
                "viaCost": base_via_cost + 20,
                "layers": [1],
            }
        )
    classes.append(
        {
            "name": "ZHIBU_DEFAULT",
            "nets": ["*"],
            "width": max(8.0, min_w_mil),
            "neck": 6.0,
            "priority": 50,
            "viaCost": base_via_cost,
        }
    )

    # Explicit stackup layer strategy (crucial for 4+ layer boards: SIG / GND / PWR / SIG)
    layer_options: list[dict[str, Any]] = []
    pours_decl: list[dict[str, Any]] = []
    if context.stackup.copper_layer_count >= 4:
        # Pick primary power rail (most pins) for Inner2 if present, else GND
        pwr_sorted = sorted(
            [n for n in context.nets if n.net_type == "POWER"],
            key=lambda n: -len(n.pin_refs),
        )
        inner2_net = pwr_sorted[0].name if pwr_sorted else "GND"
        layer_options = [
            {"id": 1, "use": "signal"},
            {"id": 15, "use": "none"},
            {"id": 16, "use": "none"},
            {"id": 2, "use": "signal"},
        ]
        # Additional inner layers on 6+/8+ layer boards default to signal
        for lid in range(17, 15 + max(0, context.stackup.copper_layer_count - 2)):
            layer_options.append({"id": lid, "use": "signal"})
        pours_decl = [
            {"layer": 1, "net": "GND"},
            {"layer": 15, "net": "GND"},
            {"layer": 16, "net": inner2_net},
            {"layer": 2, "net": "GND"},
        ]
    else:
        pours_decl = [{"layer": lid, "net": "GND"} for lid in pour_layer_ids if lid in {1, 2}]

    extra_pairs: list[dict[str, str]] = []
    pair_classes: list[dict[str, Any]] = []
    if context.design_rules.diff_pairs:
        pair_names: list[str] = []
        for dp in context.design_rules.diff_pairs:
            extra_pairs.append({"name": dp.name, "p": dp.pos_net, "n": dp.neg_net})
            pair_names.append(dp.name)
        pair_classes.append(
            {
                "name": "ZHIBU_DIFF",
                "pairs": pair_names,
                "width": 8.0,
                "gap": 6.0,
                "guard": 8.0,
                "viaCost": base_via_cost + 25,
                "layers": [1, 2],
            }
        )

    cfg: dict[str, Any] = {
        "rules": {
            "clearance": round(min_clr_mil, 2),
            "padClearance": round(min_clr_mil, 2),
            "edge": 12.0,
            "width": round(max(8.0, min_w_mil), 2),
            "via": {"d": round(via_dia_mil, 2), "h": round(via_drill_mil, 2)},
        },
        "classes": classes,
        "pours": pours_decl,
    }
    if layer_options:
        cfg["layers"] = layer_options
    if extra_pairs:
        cfg["extraPairs"] = extra_pairs
        cfg["pairClasses"] = pair_classes
    return cfg


class LayoutEngineExecutor:
    """Executes deterministic legalization + native JLCEDA Pro writeback, routing, and copper pour."""

    def __init__(
        self,
        *,
        cli: LcedaCli | None = None,
        legalizer: DeterministicLegalizer | None = None,
    ) -> None:
        self.cli = cli or LcedaCli()
        self.legalizer = legalizer or DeterministicLegalizer()

    def execute(
        self,
        *,
        project_path: str | Path,
        context: BoardContext,
        plan: LayoutPlan,
        output_project_dir: str | Path,
        router_preference: Literal["builtin", "freerouting", "none"] = "builtin",
        autoroute_timeout_sec: int = 120,
        headless: bool = True,
    ) -> EngineExecutionResult:
        t0 = time.perf_counter()
        warnings: list[str] = []

        # 1. Deterministic legalization (zero LLM coordinates)
        legalized = self.legalizer.legalize(context, plan)
        warnings.extend(legalized.diagnostics.warnings)

        # Build EDA writeback payload (mm -> mil)
        placements_payload = []
        for p in sorted(legalized.placements.values(), key=lambda x: x.designator):
            placements_payload.append(
                {
                    "primitiveId": p.primitive_id,
                    "designator": p.designator,
                    "layerId": LAYER_NAME_TO_EDA_ID.get(p.layer, 1),
                    "xMil": mm_to_mil(p.x_mm),
                    "yMil": mm_to_mil(p.y_mm),
                    "rotationDeg": round(p.rotation_deg % 360.0, 2),
                }
            )

        pour_layer_ids = [
            LAYER_NAME_TO_EDA_ID[lyr]
            for lyr in plan.via_policy.ground_pour_layers
            if lyr in LAYER_NAME_TO_EDA_ID
        ]
        if not pour_layer_ids:
            pour_layer_ids = [1, 2]
        pour_poly_mil = _build_pour_polygon_mil(context, inset_mm=0.35)
        engine_config = _build_engine_config(context, plan, pour_layer_ids)
        shell_keepouts = _compute_connector_shell_keepouts_mil(context, legalized)

        freerouting_jar = os.environ.get("FREEROUTING_JAR_PATH", "").strip()
        java_bin = os.environ.get("JAVA_BIN", "java").strip() or "java"

        use_freerouting = router_preference == "freerouting" and bool(freerouting_jar and Path(freerouting_jar).exists())
        if router_preference == "freerouting" and not use_freerouting:
            warnings.append(
                "FREEROUTING_JAR_PATH 未配置或文件不存在，自动降级回嘉立创内置异步自动布线通道 (lceda_builtin)。"
            )

        effective_router_mode = "export_dsn" if use_freerouting else ("none" if router_preference == "none" else "builtin")
        # JLCEDA Pro v4.1.128 ULTRA_FAST (2) sorts 4-layer IDs [1,2,15,16] numerically and mis-maps
        # bottom pads onto Inner2 (16). Use native stackup-aware FASTER (0) on 4+ layer boards,
        # and blazing-fast ULTRA_FAST (2) on 1-2 layer boards.
        route_optimization = 0 if context.stackup.copper_layer_count >= 4 else 2

        out_dir = Path(output_project_dir).resolve()
        _, src_eprj3 = resolve_eprj3_entry(project_path)

        # 2. Apply placement, route & pour inside isolated staged session, then sync back to out_dir
        with self.cli.open_eprj3(
            src_eprj3,
            write_back_dir=out_dir,
            headless=headless,
            force_stage_copy=True,
        ) as staged:
            res = self.cli.invoke_file(
                staged.session.session_id,
                APPLY_ROUTE_SCRIPT,
                args={
                    "boardName": context.project.board_name,
                    "placements": placements_payload,
                    "pourLayers": pour_layer_ids,
                    "pourPolygonMil": pour_poly_mil,
                    "routerMode": effective_router_mode,
                    "routeOptimization": route_optimization,
                    "engineConfig": engine_config,
                    "shellKeepouts": shell_keepouts,
                    "autoRouteTimeoutMs": autoroute_timeout_sec * 1000,
                },
                timeout_ms=max(120000, (autoroute_timeout_sec + 60) * 1000),
            )

            routing_info = res.get("routingInfo") or {}
            pour_results = list(res.get("pourResults") or [])
            saved = bool(res.get("saved", False))
            router_backend: Literal["lceda_builtin", "freerouting_dsn_ses", "placement_only_fallback"] = (
                routing_info.get("backend")
                if routing_info.get("backend") in {"lceda_builtin", "freerouting_dsn_ses", "placement_only_fallback"}
                else "placement_only_fallback"
            )
            routing_state = str(routing_info.get("state") or "unknown")

            # Optional external Freerouting DSN -> SES -> import pass
            if use_freerouting and routing_info.get("dsnBase64"):
                work_dsn_dir = out_dir.parent / "_freerouting_tmp"
                work_dsn_dir.mkdir(parents=True, exist_ok=True)
                dsn_file = work_dsn_dir / "board.dsn"
                ses_file = work_dsn_dir / "board.ses"
                dsn_file.write_bytes(base64.b64decode(routing_info["dsnBase64"]))
                proc = subprocess.run(
                    [java_bin, "-jar", freerouting_jar, "-de", str(dsn_file), "-do", str(ses_file), "-mp", "20"],
                    capture_output=True,
                    text=True,
                    timeout=autoroute_timeout_sec,
                )
                if proc.returncode == 0 and ses_file.exists():
                    ses_b64 = base64.b64encode(ses_file.read_bytes()).decode("ascii")
                    imp_res = self.cli.invoke_file(
                        staged.session.session_id,
                        IMPORT_SES_SCRIPT,
                        args={
                            "boardName": context.project.board_name,
                            "sesBase64": ses_b64,
                            "pourLayers": pour_layer_ids,
                            "pourPolygonMil": pour_poly_mil,
                        },
                        timeout_ms=90000,
                    )
                    router_backend = "freerouting_dsn_ses"
                    routing_state = "completed" if imp_res.get("imported") else "ses_import_failed"
                    pour_results = list(imp_res.get("pourResults") or [])
                    saved = bool(imp_res.get("saved", False))
                else:
                    warnings.append(f"Freerouting 执行失败 (rc={proc.returncode}): {proc.stderr[:200]}")
                    router_backend = "placement_only_fallback"
                    routing_state = "failed"

            if res.get("applyErrors"):
                warnings.extend([str(e) for e in res["applyErrors"]])
            if routing_info.get("error"):
                warnings.append(f"Routing detail: {routing_info['error']}")

        # Verify output .eprj3 actually landed on disk
        _, out_eprj3 = resolve_eprj3_entry(out_dir)
        pcb_files = list((out_dir / "pcb").glob("*.epcb2"))
        if not pcb_files or pcb_files[0].stat().st_size == 0:
            raise RuntimeError(f"Writeback verification failed: no non-empty .epcb2 under {out_dir / 'pcb'}")

        latency = round(time.perf_counter() - t0, 3)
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
        )
