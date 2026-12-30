"""Module 5: Independent fresh-session native PCB evaluator producing `EvalReport`."""

from __future__ import annotations

import base64
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, MultiPoint, Point, Polygon

from src.bridge.lceda_cli import (
    LcedaCli,
    extract_cloud_uuid,
    is_cloud_project_ref,
    resolve_eprj3_entry,
)
from src.bridge.units import mil_to_mm, point_mil_to_mm
from src.engine.impedance_calc import compute_impedance_plan
from src.engine.power_calc import compute_ipc_trace_width_mm, compute_power_net_plans
from src.engine.silkscreen import silkscreen_box_polygon
from src.engine.topology_discovery import discover_decoupling_rails
from src.evaluator.surgical_audit import (
    compute_diff_pair_measurements,
    finalize_actionable_fixes,
    layer_id_to_name,
    resolve_drc_fixes,
    resolve_mounting_hole_fixes,
    resolve_power_ampacity_fixes,
    resolve_ref_plane_audit,
    resolve_silkscreen_fixes,
    resolve_unrouted_fixes,
)
from src.parser.board_parser import PARSE_SCRIPT, _extract_hole_diameter_mm, normalize_raw_board, parse_capacitance_farads
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile, load_engineering_profile
from src.schemas.eval_report import (
    ActionableFix,
    ConstraintCheckResult,
    DrcViolationItem,
    EvalMetrics,
    EvalReport,
    PassStatus,
    PhysicalEngineeringMetrics,
    PowerNetVerification,
    RunTelemetry,
    SideDistribution,
    UnroutedNetItem,
    VerificationSession,
)
from src.schemas.layout_constraints import LayoutConstraints
from src.schemas.layout_plan import LayoutPlan

from src.paths import get_bridge_script_path

EVAL_SCRIPT = get_bridge_script_path("evaluate_board.js")


_BULK_CAP_MIN_FARADS = 9.5e-6  # float-safe >= 10uF (parse_capacitance_farads('10uF') == 9.999999999999999e-6)
_HF_CAP_MAX_FARADS = 1.05e-6    # float-safe <= 1uF
_BULK_CAP_MAX_DISTANCE_MM = 14.0
_DUP_FUNC_LABEL_DIST_MM = 10.0


def _is_bulk_cap(cap_ctx: Any) -> bool:
    if cap_ctx is None:
        return False
    cap_f = parse_capacitance_farads(f"{getattr(cap_ctx, 'value', None) or ''} {getattr(cap_ctx, 'name', '')}")
    return cap_f is not None and cap_f >= _BULK_CAP_MIN_FARADS


def _split_decoupling_cap_distances(
    dec_targets: list[tuple[str, str, str, list[str], float]],
    persisted_by_des: dict[str, dict[str, Any]],
    ctx_by_des: dict[str, Any],
    *,
    cap_filter: Any = None,
) -> tuple[list[float], list[float]]:
    """Return `(hf_small_dists_mm, bulk_dists_mm)` so 10uF-100uF bulk caps are never judged under 100nF ceramic limits."""
    hf_dists: list[float] = []
    bulk_dists: list[float] = []
    for cap_des, ic_des, pnet, pnums, _md in dec_targets:
        if cap_filter is not None and not cap_filter(cap_des, ic_des):
            continue
        cap_c = persisted_by_des.get(cap_des)
        ic_c = persisted_by_des.get(ic_des)
        if not cap_c or not ic_c:
            continue
        d = _measure_decoupling_distance_mm(cap_c, ic_c, pnet, pnums)
        if d is None:
            continue
        if _is_bulk_cap(ctx_by_des.get(cap_des)):
            bulk_dists.append(d)
        else:
            hf_dists.append(d)
    return (hf_dists, bulk_dists)


def _format_tiered_cap_check(
    hf_dists: list[float],
    bulk_dists: list[float],
    hf_thresh: float,
    bulk_thresh: float = _BULK_CAP_MAX_DISTANCE_MM,
    *,
    hf_label: str = "高频小容(≤1uF)",
    bulk_label: str = "储能大容(≥10uF)",
) -> tuple[bool, float | None, float, str]:
    max_hf = max(hf_dists) if hf_dists else None
    max_bulk = max(bulk_dists) if bulk_dists else None
    if max_hf is None and max_bulk is None:
        return (False, None, hf_thresh, "未匹配到对应去耦配对")
    hf_ok = (max_hf is None) or (max_hf <= hf_thresh)
    bulk_ok = (max_bulk is None) or (max_bulk <= bulk_thresh)
    parts: list[str] = []
    if max_hf is not None:
        parts.append(f"{hf_label}最大={max_hf}mm(≤{hf_thresh}mm)")
    if max_bulk is not None:
        parts.append(f"{bulk_label}最大={max_bulk}mm(≤{bulk_thresh}mm)")
    if max_hf is not None:
        return (hf_ok and bulk_ok, max_hf, hf_thresh, "; ".join(parts))
    return (bulk_ok, max_bulk, bulk_thresh, "; ".join(parts))


def _measure_decoupling_distance_mm(
    cap_comp: dict[str, Any],
    ic_comp: dict[str, Any],
    power_net: str,
    target_pins: list[str],
) -> float | None:
    cap_pts = [
        point_mil_to_mm(p["x"], p["y"])
        for p in cap_comp.get("pins") or []
        if p.get("net") == power_net
    ]
    ic_pts = [
        point_mil_to_mm(p["x"], p["y"])
        for p in ic_comp.get("pins") or []
        if (target_pins and str(p.get("padNumber")) in target_pins)
        or (not target_pins and p.get("net") == power_net)
    ]
    if cap_pts and ic_pts:
        return round(min(math.hypot(cx - ix, cy - iy) for cx, cy in cap_pts for ix, iy in ic_pts), 3)
    cx, cy = point_mil_to_mm(cap_comp.get("x", 0.0), cap_comp.get("y", 0.0))
    ix, iy = point_mil_to_mm(ic_comp.get("x", 0.0), ic_comp.get("y", 0.0))
    return round(math.hypot(cx - ix, cy - iy), 3)


def _distance_to_edge_mm(x_mm: float, y_mm: float, edge: str, context: BoardContext) -> float:
    bx = context.board.bbox_mm
    if edge == "WEST":
        return abs(x_mm - bx.min_x)
    if edge == "EAST":
        return abs(bx.max_x - x_mm)
    if edge == "SOUTH":
        return abs(y_mm - bx.min_y)
    return abs(bx.max_y - y_mm)


def _component_edge_distance_mm(
    comp_raw: dict[str, Any],
    ctx_comp: Any,
    edge: str,
    context: BoardContext,
) -> float:
    """Measure distance from a component's true rotated outer housing edge to the locked board edge.

    Falls back to component origin `(x, y)` when `body_bounds_local_mm` is not populated.
    """
    x_mm, y_mm = point_mil_to_mm(comp_raw.get("x", 0.0), comp_raw.get("y", 0.0))
    bounds = getattr(ctx_comp, "body_bounds_local_mm", None) if ctx_comp is not None else None
    if bounds is not None and len(bounds) == 4:
        bminx, bminy, bmaxx, bmaxy = bounds
        rot = float(comp_raw.get("rotation", 0.0))
        rad = math.radians(rot)
        ca, sa = math.cos(rad), math.sin(rad)
        corners = [
            (bminx, bminy),
            (bmaxx, bminy),
            (bmaxx, bmaxy),
            (bminx, bmaxy),
        ]
        xs = [x_mm + cx * ca - cy * sa for cx, cy in corners]
        ys = [y_mm + cx * sa + cy * ca for cx, cy in corners]
        bx = context.board.bbox_mm
        if edge == "WEST":
            return max(0.0, min(xs) - bx.min_x)
        if edge == "EAST":
            return max(0.0, bx.max_x - max(xs))
        if edge == "SOUTH":
            return max(0.0, min(ys) - bx.min_y)
        return max(0.0, bx.max_y - max(ys))
    return _distance_to_edge_mm(x_mm, y_mm, edge, context)


def _pad_polygon_mm(pin_raw: dict[str, Any]) -> Polygon:
    px, py = point_mil_to_mm(pin_raw.get("x", 0.0), pin_raw.get("y", 0.0))
    pad_geom = pin_raw.get("pad")
    w_mm, h_mm = 0.7, 0.7
    if isinstance(pad_geom, list):
        nums = [float(v) for v in pad_geom if isinstance(v, (int, float)) and float(v) > 0]
        if len(nums) >= 2:
            w_mm, h_mm = mil_to_mm(nums[0]), mil_to_mm(nums[1])
        elif len(nums) == 1:
            w_mm = h_mm = mil_to_mm(nums[0])
    rot = float(pin_raw.get("rotation", 0.0))
    return _rotated_body_box_mm(px, py, max(0.30, w_mm - 0.04), max(0.30, h_mm - 0.04), rot)


def _is_through_hole_pin_raw(pin_raw: dict[str, Any]) -> bool:
    if int(pin_raw.get("layer", 1)) == 12:
        return True
    return _extract_hole_diameter_mm(pin_raw.get("hole")) > 0.05


def _rotated_body_box_mm(
    x_mm: float, y_mm: float, width_mm: float, height_mm: float, rotation_deg: float
) -> Polygon:
    hw, hh = width_mm * 0.5, height_mm * 0.5
    rad = math.radians(rotation_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    return Polygon([(x_mm + cx * ca - cy * sa, y_mm + cx * sa + cy * ca) for cx, cy in corners])


def _effective_decoupling_targets(
    context: BoardContext,
    plan: LayoutPlan | None,
) -> list[tuple[str, str, str, list[str], float]]:
    """Return `(cap_des, ic_des, power_net, ic_pin_numbers, max_dist_mm)` from plan or auto-discovery."""
    if plan is not None and plan.decoupling_pairings:
        return [
            (
                dp.capacitor_designator,
                dp.target_ic_designator,
                dp.target_power_net,
                list(dp.target_pin_numbers),
                float(dp.max_distance_mm),
            )
            for dp in plan.decoupling_pairings
        ]
    out: list[tuple[str, str, str, list[str], float]] = []
    for rail in discover_decoupling_rails(context):
        for cap in rail.caps:
            out.append((cap.designator, rail.ic_designator, rail.power_net, list(rail.ic_pin_numbers), 4.5))
    return out


def _compute_physical_engineering_metrics(
    raw: dict[str, Any],
    *,
    context: BoardContext,
    plan: LayoutPlan | None,
    profile: EngineeringProfile,
    persisted_by_des: dict[str, dict[str, Any]],
    copper_layers: int,
    ground_nets: set[str],
) -> tuple[PhysicalEngineeringMetrics, dict[str, Any]]:
    ctx_by_des = {c.designator: c for c in context.components}
    has_lines_data = "lines" in raw
    raw_vias = list(raw.get("vias") or [])
    raw_lines = list(raw.get("lines") or [])
    raw_pours = list(raw.get("pours") or [])
    raw_silks = list(raw.get("silkscreens") or [])
    raw_standalone_pads = list(raw.get("standalonePads") or [])

    silk_issues: list[dict[str, Any]] = []
    crystal_fixes: list[ActionableFix] = []
    decoupling_fixes: list[ActionableFix] = []

    # 1. Persisted vias in mm
    vias_mm: list[dict[str, Any]] = []
    for v in raw_vias:
        vx, vy = point_mil_to_mm(v.get("x", 0.0), v.get("y", 0.0))
        dia = mil_to_mm(float(v.get("diameter", 24.0)))
        vias_mm.append(
            {
                "net": str(v.get("net") or ""),
                "x": vx,
                "y": vy,
                "dia": dia,
                "viaType": int(v.get("viaType", 0)),
            }
        )
    gnd_vias_mm = [v for v in vias_mm if v["net"].upper() in ground_nets]

    # 2. Silkscreen geometric collision & upside-down orientation audit (with exact colliding object!)
    allowed_rots = {int(r) % 360 for r in profile.silkscreen.allowed_rotations_deg} or {0, 90}
    silk_checked = 0
    silk_collisions = 0
    silk_upside_down = 0
    silk_duplicates = 0

    if raw_silks:
        pad_polys_by_silk: dict[int, list[tuple[str, Polygon]]] = {3: [], 4: []}
        for c_des, comp_raw in persisted_by_des.items():
            for pin_raw in comp_raw.get("pins") or []:
                ppoly = _pad_polygon_mm(pin_raw)
                pl = int(pin_raw.get("layer", 1))
                plbl = f"Pad {c_des}.{pin_raw.get('padNumber', '')}"
                if _is_through_hole_pin_raw(pin_raw):
                    pad_polys_by_silk[3].append((plbl, ppoly))
                    pad_polys_by_silk[4].append((plbl, ppoly))
                else:
                    pad_polys_by_silk[4 if pl == 2 else 3].append((plbl, ppoly))
        for sp_raw in raw_standalone_pads:
            ppoly = _pad_polygon_mm(sp_raw)
            pl = int(sp_raw.get("layer", 12))
            plbl = f"StandalonePad({sp_raw.get('id', '')})"
            if _is_through_hole_pin_raw(sp_raw):
                pad_polys_by_silk[3].append((plbl, ppoly))
                pad_polys_by_silk[4].append((plbl, ppoly))
            else:
                pad_polys_by_silk[4 if pl == 2 else 3].append((plbl, ppoly))

        hole_polys = [
            (
                f"Hole {h.id}",
                Point(h.x_mm, h.y_mm).buffer(max(h.keepout_radius_mm, h.drill_diameter_mm * 0.5 + 1.25), quad_segs=8),
            )
            for h in context.board.mounting_holes
        ]
        via_polys = [
            (
                f"Via({v['x']:.1f},{v['y']:.1f})",
                Point(v["x"], v["y"]).buffer(max(0.15, v["dia"] * 0.5 - 0.02), quad_segs=6),
            )
            for v in vias_mm
        ]

        checked_boxes_by_layer: dict[int, list[tuple[str, Polygon]]] = {3: [], 4: []}
        for s in raw_silks:
            if s.get("visible") is False:
                continue
            layer_id = int(s.get("layer", 3))
            if layer_id not in (3, 4):
                continue
            txt = str(s.get("text") or "").strip()
            if not txt:
                continue
            silk_checked += 1
            rot_deg = round(float(s.get("rotation", 0.0))) % 360
            sx, sy = point_mil_to_mm(s.get("x", 0.0), s.get("y", 0.0))
            if rot_deg not in allowed_rots:
                silk_upside_down += 1
                silk_issues.append(
                    {
                        "label": txt,
                        "layer": layer_id_to_name(layer_id),
                        "pos_mm": (sx, sy),
                        "issue": "UPSIDE_DOWN",
                        "detail": f"rot={rot_deg}°",
                    }
                )

            fsize = max(0.4, mil_to_mm(float(s.get("fontSize", 35.43))))
            tb = silkscreen_box_polygon(sx, sy, txt, fsize, rot_deg)
            tb_inner = tb.buffer(-0.04)
            if tb_inner.is_empty:
                tb_inner = tb

            hit_detail: str | None = None
            for plbl, ppoly in pad_polys_by_silk[layer_id]:
                if tb_inner.intersects(ppoly):
                    hit_detail = plbl
                    break
            if hit_detail is None:
                for hlbl, hpoly in hole_polys:
                    if tb_inner.intersects(hpoly):
                        hit_detail = hlbl
                        break
            if hit_detail is None:
                for vlbl, vpoly in via_polys:
                    if tb_inner.intersects(vpoly):
                        hit_detail = vlbl
                        break
            if hit_detail is None:
                for prev_lbl, prev_poly in checked_boxes_by_layer[layer_id]:
                    if tb_inner.intersects(prev_poly):
                        hit_detail = f"Silk {prev_lbl}"
                        break

            if hit_detail is not None:
                silk_collisions += 1
                silk_issues.append(
                    {
                        "label": txt,
                        "layer": layer_id_to_name(layer_id),
                        "pos_mm": (sx, sy),
                        "issue": "COLLISION",
                        "detail": hit_detail,
                    }
                )
            checked_boxes_by_layer[layer_id].append((txt, tb_inner))

        # Detect duplicate identical functional silkscreen strings (e.g. multiple "PWR" near the same LED)
        seen_strings_by_key: dict[tuple[int, str], list[tuple[float, float]]] = {}
        for s in raw_silks:
            if s.get("visible") is False or s.get("kind") != "string":
                continue
            layer_id = int(s.get("layer", 3))
            if layer_id not in (3, 4):
                continue
            txt = str(s.get("text") or "").strip()
            if not txt:
                continue
            txt_u = txt.upper()
            sx, sy = point_mil_to_mm(s.get("x", 0.0), s.get("y", 0.0))
            key = (layer_id, txt_u)
            prev_pts = seen_strings_by_key.get(key) or []
            dup_hit = any(math.hypot(sx - px, sy - py) <= _DUP_FUNC_LABEL_DIST_MM for px, py in prev_pts)
            if dup_hit:
                silk_duplicates += 1
                silk_issues.append(
                    {
                        "label": txt,
                        "layer": layer_id_to_name(layer_id),
                        "pos_mm": (sx, sy),
                        "issue": "DUPLICATE",
                        "detail": f"重复文字 `{txt}`（距同文 ≤{_DUP_FUNC_LABEL_DIST_MM:.0f}mm）",
                    }
                )
            else:
                seen_strings_by_key.setdefault(key, []).append((sx, sy))

    # 3. Crystal physical geometric audit (MCU distance, adjacent-layer underneath wire crossings, GND via fence)
    crystal_des_list = [c.designator for c in context.components if c.category_hint == "CRYSTAL"]
    plan_crystals = list(plan.crystal_protections) if plan is not None else []
    for xd in plan_crystals:
        if xd.crystal_designator not in crystal_des_list:
            crystal_des_list.append(xd.crystal_designator)

    crystal_mcu_dist: float | None = None
    crystal_crossings: int | None = None
    crystal_fence_cnt: int | None = None
    xd_by_des = {xd.crystal_designator: xd for xd in plan_crystals}

    active_crystals = [d for d in crystal_des_list if d in persisted_by_des]
    if active_crystals:
        crystal_crossings = 0
        dists: list[float] = []
        shared_fence_seen: set[int] = set()

        for xdes in active_crystals:
            xc_raw = persisted_by_des[xdes]
            xc_ctx = ctx_by_des.get(xdes)
            xd = xd_by_des.get(xdes)
            xx, xy = point_mil_to_mm(xc_raw.get("x", 0.0), xc_raw.get("y", 0.0))
            xrot = float(xc_raw.get("rotation", 0.0))
            xtal_layer_id = 2 if int(xc_raw.get("layer", 1)) == 2 else 1
            if copper_layers >= 4:
                ref_layer_id = 15 if xtal_layer_id == 1 else (15 + copper_layers - 3)
            else:
                ref_layer_id = 2 if xtal_layer_id == 1 else 1
            bw = xc_ctx.body_size_mm.width if xc_ctx else 3.2
            bh = xc_ctx.body_size_mm.height if xc_ctx else 2.5
            xbody = _rotated_body_box_mm(xx, xy, bw, bh, xrot)

            # Crystal clock nets
            xtal_clk_nets = {
                str(p.get("net"))
                for p in (xc_raw.get("pins") or [])
                if p.get("net") and str(p.get("net")).upper() not in ground_nets
            }

            # Distance to clock-connected IC (prioritize actual net-connected IC over arbitrary MCU!)
            target_mcu = xd.mcu_designator if (xd and xd.mcu_designator) else None
            if not target_mcu:
                # Pass 1: find IC sharing xtal_clk_nets
                for comp_d, comp_raw in persisted_by_des.items():
                    if comp_d == xdes:
                        continue
                    c_ctx = ctx_by_des.get(comp_d)
                    if c_ctx and (c_ctx.category_hint == "MCU" or c_ctx.designator.upper().startswith("U")):
                        if any(str(p.get("net")) in xtal_clk_nets for p in (comp_raw.get("pins") or [])):
                            target_mcu = comp_d
                            break
                # Pass 2: fallback to MCU category if nets were stripped
                if not target_mcu:
                    for comp_d in persisted_by_des:
                        if comp_d == xdes:
                            continue
                        c_ctx = ctx_by_des.get(comp_d)
                        if c_ctx and c_ctx.category_hint == "MCU":
                            target_mcu = comp_d
                            break

            if target_mcu and target_mcu in persisted_by_des:
                mc_raw = persisted_by_des[target_mcu]
                x_clk_pts = [
                    point_mil_to_mm(p["x"], p["y"])
                    for p in (xc_raw.get("pins") or [])
                    if str(p.get("net")) in xtal_clk_nets
                ]
                m_clk_pts = [
                    point_mil_to_mm(p["x"], p["y"])
                    for p in (mc_raw.get("pins") or [])
                    if str(p.get("net")) in xtal_clk_nets
                ]
                if x_clk_pts and m_clk_pts:
                    this_dist = round(min(math.hypot(ax - bx, ay - by) for ax, ay in x_clk_pts for bx, by in m_clk_pts), 3)
                else:
                    mx, my = point_mil_to_mm(mc_raw.get("x", 0.0), mc_raw.get("y", 0.0))
                    this_dist = round(math.hypot(xx - mx, xy - my), 3)
                dists.append(this_dist)
                if this_dist > 8.0:
                    crystal_fixes.append(
                        ActionableFix(
                            fix_id="",
                            severity="P1_ELECTRICAL",
                            category="CRYSTAL",
                            target_designators=[xdes, target_mcu],
                            target_nets=sorted(xtal_clk_nets),
                            layer=layer_id_to_name(xtal_layer_id),
                            location_mm=(round(xx, 2), round(xy, 2)),
                            measured=f"晶振-芯片时钟焊盘距 {this_dist:.2f}mm",
                            limit="<= 8.00mm",
                            root_cause=f"晶振 `{xdes}` ({xx:.1f}, {xy:.1f}) 距 `{target_mcu}` 过远（{this_dist:.2f}mm）",
                            suggested_tool="easyeda-cli",
                            suggested_action=f"用 easyeda-cli 将 `{xdes}` 及其负载电容移近 `{target_mcu}` 时钟引脚（<= 6mm）",
                        )
                    )

            # Adjacent reference-layer & same-layer non-GND / non-clock wire crossings under crystal body
            for ln in raw_lines:
                llay = int(ln.get("layer", 1))
                if llay not in (ref_layer_id, xtal_layer_id):
                    continue
                lnet = str(ln.get("net") or "")
                if lnet.upper() in ground_nets or lnet in xtal_clk_nets:
                    continue
                p1 = point_mil_to_mm(ln.get("x1", 0.0), ln.get("y1", 0.0))
                p2 = point_mil_to_mm(ln.get("x2", 0.0), ln.get("y2", 0.0))
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 1e-4:
                    continue
                if LineString([p1, p2]).intersects(xbody):
                    crystal_crossings += 1
                    if len(crystal_fixes) < 8:
                        lay_nm = layer_id_to_name(llay)
                        crystal_fixes.append(
                            ActionableFix(
                                fix_id="",
                                severity="P1_ELECTRICAL",
                                category="CRYSTAL",
                                target_designators=[xdes],
                                target_nets=[lnet] if lnet else [],
                                layer=lay_nm,
                                location_mm=(round(xx, 2), round(xy, 2)),
                                segment_mm=((round(p1[0], 2), round(p1[1], 2)), (round(p2[0], 2), round(p2[1], 2))),
                                measured=f"{lay_nm} 层非时钟线 `{lnet}` 穿过晶振 `{xdes}` 投影区",
                                limit="晶振投影区 0 根无关跨线",
                                root_cause=f"`{lnet}` 在 {lay_nm} 层 ({p1[0]:.1f},{p1[1]:.1f})->({p2[0]:.1f},{p2[1]:.1f}) 穿过 `{xdes}` 下方，存在时钟耦合干扰",
                                suggested_tool="easyeda-cli",
                                suggested_action=f"用 easyeda-cli 将 `{lnet}` 绕出 `{xdes}` ({xx:.1f}, {xy:.1f}) 本体投影区",
                            )
                        )

            # Auto-discover load caps when crystal_protections omitted them; count perimeter GND vias without double-counting
            load_caps = list(xd.load_cap_designators) if xd else []
            if not load_caps and xtal_clk_nets:
                for oc in context.components:
                    if oc.designator.startswith("C") and oc.designator in persisted_by_des:
                        if any(p.net in xtal_clk_nets for p in oc.pins):
                            load_caps.append(oc.designator)

            cluster_polys = [xbody]
            for lc in load_caps:
                if lc in persisted_by_des:
                    lc_raw = persisted_by_des[lc]
                    lc_ctx = ctx_by_des.get(lc)
                    lx, ly = point_mil_to_mm(lc_raw.get("x", 0.0), lc_raw.get("y", 0.0))
                    cluster_polys.append(
                        _rotated_body_box_mm(
                            lx,
                            ly,
                            lc_ctx.body_size_mm.width if lc_ctx else 1.8,
                            lc_ctx.body_size_mm.height if lc_ctx else 1.0,
                            float(lc_raw.get("rotation", 0.0)),
                        )
                    )
            hull_pts = [pt for poly in cluster_polys for pt in poly.exterior.coords]
            cluster_hull = MultiPoint(hull_pts).convex_hull
            for idx_v, gv in enumerate(gnd_vias_mm):
                d_hull = cluster_hull.distance(Point(gv["x"], gv["y"]))
                if 0.05 <= d_hull <= 3.0:
                    shared_fence_seen.add(idx_v)

        crystal_fence_cnt = len(shared_fence_seen)
        if dists:
            crystal_mcu_dist = round(max(dists), 3)

    # 4. Decoupling capacitor GND pad -> nearest persisted GND via distance (plan OR auto-discovered!)
    dec_targets = _effective_decoupling_targets(context, plan)
    dec_gnd_dists: list[float] = []
    far_gnd_via_caps: list[tuple[float, str, tuple[float, float], int]] = []
    if gnd_vias_mm:
        seen_dec_caps: set[str] = set()
        for cap_des, _ic_des, _pnet, _pnums, _max_d in dec_targets:
            if cap_des in seen_dec_caps:
                continue
            seen_dec_caps.add(cap_des)
            cap_raw = persisted_by_des.get(cap_des)
            if not cap_raw:
                continue
            gnd_pins = [
                point_mil_to_mm(p["x"], p["y"])
                for p in (cap_raw.get("pins") or [])
                if p.get("net") and str(p.get("net")).upper() in ground_nets
            ]
            if not gnd_pins:
                continue
            best_pin = gnd_pins[0]
            min_d = float("inf")
            for gx, gy in gnd_pins:
                for gv in gnd_vias_mm:
                    d = math.hypot(gx - gv["x"], gy - gv["y"])
                    if d < min_d:
                        min_d = d
                        best_pin = (gx, gy)
            min_d_r = round(min_d, 3)
            dec_gnd_dists.append(min_d_r)
            if min_d_r > 3.0:
                far_gnd_via_caps.append((min_d_r, cap_des, best_pin, int(cap_raw.get("layer", 1))))

    for dist_v, cap_des, gnd_pt, cap_lay in sorted(far_gnd_via_caps, key=lambda x: -x[0])[:6]:
        decoupling_fixes.append(
            ActionableFix(
                fix_id="",
                severity="P2_DFM",
                category="DECOUPLING_GND_VIA",
                target_designators=[cap_des],
                target_nets=["GND"],
                layer=layer_id_to_name(cap_lay),
                location_mm=(round(gnd_pt[0], 2), round(gnd_pt[1], 2)),
                measured=f"GND 焊盘距最近地过孔 {dist_v:.2f}mm",
                limit="<= 3.00mm",
                root_cause=f"去耦电容 `{cap_des}` GND 焊盘 ({gnd_pt[0]:.1f}, {gnd_pt[1]:.1f}) 缺少就近回流地孔",
                suggested_tool="easyeda-cli",
                suggested_action=f"用 easyeda-cli 在 `{cap_des}` GND 焊盘 ({gnd_pt[0]:.1f}, {gnd_pt[1]:.1f}) 旁 1mm 内补打 GND 过孔",
            )
        )

    dec_gnd_avg = round(sum(dec_gnd_dists) / len(dec_gnd_dists), 3) if dec_gnd_dists else None
    dec_gnd_max = round(max(dec_gnd_dists), 3) if dec_gnd_dists else None

    # 5. Power net ampacity & copper pour verification vs IPC-2152/2221 + pad geometry (length-weighted & layer-aware!)
    power_plans = compute_power_net_plans(context, plan, profile)
    segs_by_net: dict[str, list[tuple[float, float, int]]] = {}
    for ln in raw_lines:
        net_n = str(ln.get("net") or "")
        if not net_n:
            continue
        p1 = point_mil_to_mm(ln.get("x1", 0.0), ln.get("y1", 0.0))
        p2 = point_mil_to_mm(ln.get("x2", 0.0), ln.get("y2", 0.0))
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        w_mm = round(mil_to_mm(float(ln.get("width", 8.0))), 4)
        lay = int(ln.get("layer", 1))
        segs_by_net.setdefault(net_n, []).append((seg_len, w_mm, lay))

    power_verifs: list[PowerNetVerification] = []
    for pspec in power_plans:
        segs = segs_by_net.get(pspec.net_name) or []
        w_list = [w for _, w, _ in segs]
        meas_min = round(min(w_list), 4) if w_list else None
        meas_max = round(max(w_list), 4) if w_list else None
        has_local_pour = any(
            str(pr.get("net") or "") == pspec.net_name
            and int(pr.get("layer", 0)) in (1, 2)
            and pr.get("hasPolygon", True) is not False
            for pr in raw_pours
        )
        has_inner_plane = any(
            str(pr.get("net") or "") == pspec.net_name
            and int(pr.get("layer", 0)) >= 15
            and pr.get("hasPolygon", True) is not False
            for pr in raw_pours
        )

        w_ipc_outer = compute_ipc_trace_width_mm(
            pspec.expected_current_a,
            copper_oz=profile.electrical.copper_thickness_oz,
            temp_rise_c=profile.electrical.temp_rise_c,
            is_internal=False,
        )
        w_ipc_inner = compute_ipc_trace_width_mm(
            pspec.expected_current_a,
            copper_oz=profile.electrical.inner_copper_thickness_oz,
            temp_rise_c=profile.electrical.temp_rise_c,
            is_internal=True,
        )

        if has_local_pour or has_inner_plane:
            amp_ok = True
            carrier_txt = "内电层供电" if has_inner_plane else "高优先级局部电源铜皮"
            tr_txt = f"走线实测 {meas_min:.3f}~{meas_max:.3f}mm" if (meas_min is not None and meas_max is not None) else "全铜皮直连"
            detail = f"{carrier_txt}承载 {pspec.expected_current_a:.2f}A (IPC要求 ≥ {pspec.ipc_min_width_mm:.3f}mm); {tr_txt}"
        elif segs:
            total_len = sum(max(sl, 0.01) for sl, _, _ in segs)
            compliant_len = sum(
                max(sl, 0.01)
                for sl, w, lay in segs
                if (w + 0.025) >= (w_ipc_inner if lay >= 15 else w_ipc_outer)
            )
            compliant_ratio = compliant_len / max(total_len, 1e-6)
            # Require at least 65% of routed power trace length to meet layer-appropriate W_ipc
            # (allows short fine-pitch neck-down entries without letting an undersized trunk slip past!)
            amp_ok = compliant_ratio >= 0.65 and (meas_max is not None and (meas_max + 0.025) >= pspec.ipc_min_width_mm)
            detail = (
                f"达标载流线长占比 {compliant_ratio*100:.0f}%（实测 {meas_min:.3f}~{meas_max:.3f}mm, "
                f"IPC要求 ≥ {pspec.ipc_min_width_mm:.3f}mm）"
            )
        elif has_lines_data:
            amp_ok = False
            detail = f"未检测到电源铜皮或走线（IPC要求 ≥ {pspec.ipc_min_width_mm:.3f}mm）"
        else:
            amp_ok = True
            detail = f"IPC最小线宽 {pspec.ipc_min_width_mm:.3f}mm / 规划主干 {pspec.trunk_width_mm:.3f}mm（轻量评估模式）"

        power_verifs.append(
            PowerNetVerification(
                net_name=pspec.net_name,
                expected_current_a=round(pspec.expected_current_a, 3),
                copper_oz=pspec.copper_oz,
                temp_rise_c=pspec.temp_rise_c,
                ipc_min_width_mm=round(pspec.ipc_min_width_mm, 4),
                min_pad_escape_mm=round(pspec.min_pad_escape_mm, 4),
                planned_trunk_width_mm=round(pspec.trunk_width_mm, 4),
                planned_delivery_mode=pspec.delivery_mode,
                planned_pad_connection=pspec.pad_connection_mode,
                measured_min_width_mm=meas_min,
                measured_max_width_mm=meas_max,
                has_local_power_pour=has_local_pour,
                has_inner_power_plane=has_inner_plane,
                ampacity_passed=amp_ok,
                detail=detail,
            )
        )

    # 5. Stackup Impedance Rule Summary & Capacitor Size Ordering Audit ("小容最贴脚、大容在外")
    imp_plan = compute_impedance_plan(context, profile)
    imp_diff_summary = [
        f"{r.protocol}({int(r.target_impedance_ohm)}Ω): {len(r.pair_names)} pairs @ {r.width_mil}/{r.gap_mil}mil (skew≤{r.max_skew_mm}mm)"
        for r in imp_plan.diff_rules
    ]

    # Audit small-before-large decoupling capacitor ordering & max distance on every (IC, power_net) rail
    caps_by_rail: dict[tuple[str, str], list[tuple[str, float | None, float, tuple[float, float], int]]] = {}
    for cap_des, ic_des, pnet, pnums, max_d_lim in dec_targets:
        cap_ctx = ctx_by_des.get(cap_des)
        cap_raw = persisted_by_des.get(cap_des)
        ic_raw = persisted_by_des.get(ic_des)
        if not cap_ctx or not cap_raw or not ic_raw:
            continue
        cap_f = parse_capacitance_farads(f"{cap_ctx.value or ''} {cap_ctx.name}")
        d_mm = _measure_decoupling_distance_mm(cap_raw, ic_raw, pnet, pnums)
        if d_mm is None:
            continue
        cpos = point_mil_to_mm(cap_raw.get("x", 0.0), cap_raw.get("y", 0.0))
        clay = int(cap_raw.get("layer", 1))
        caps_by_rail.setdefault((ic_des, pnet), []).append((cap_des, cap_f, d_mm, cpos, clay))
        # Flag clearly excessive decoupling distance (> max(6.5mm, plan_limit + 2.0mm)) for HF small caps
        if cap_f is not None and cap_f <= _HF_CAP_MAX_FARADS and d_mm > max(6.5, max_d_lim + 2.0):
            decoupling_fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="DECOUPLING_DIST",
                    target_designators=[cap_des, ic_des],
                    target_nets=[pnet],
                    layer=layer_id_to_name(clay),
                    location_mm=(round(cpos[0], 2), round(cpos[1], 2)),
                    measured=f"高频退耦 `{cap_des}` 距 `{ic_des}` 电源脚 {d_mm:.2f}mm",
                    limit=f"<= {max(6.5, max_d_lim + 2.0):.2f}mm",
                    root_cause=f"高频瓷片退耦电容 `{cap_des}` ({cpos[0]:.1f}, {cpos[1]:.1f}) 离 `{ic_des}`({pnet}) 过远，高频去耦失效",
                    suggested_tool="easyeda-cli",
                    suggested_action=f"用 easyeda-cli 将 `{cap_des}` 移贴近 `{ic_des}` 的 `{pnet}` 焊盘（建议 <= 4mm）",
                )
            )

    cap_order_checked = 0
    cap_order_violations: list[str] = []
    for (ic_d, pnet), entries in sorted(caps_by_rail.items()):
        small_caps = [(des, cf, dm, pos, lay) for des, cf, dm, pos, lay in entries if cf is not None and cf <= 1.0e-6]
        bulk_caps = [(des, cf, dm, pos, lay) for des, cf, dm, pos, lay in entries if cf is not None and cf >= 4.5e-6]
        if small_caps and bulk_caps:
            cap_order_checked += 1
            min_small = min(small_caps, key=lambda x: x[2])
            min_bulk = min(bulk_caps, key=lambda x: x[2])
            if min_small[2] > min_bulk[2] + 0.65:
                msg = f"{ic_d}({pnet}): small {min_small[0]}({min_small[2]:.2f}mm) farther than bulk {min_bulk[0]}({min_bulk[2]:.2f}mm)"
                cap_order_violations.append(msg)
                decoupling_fixes.append(
                    ActionableFix(
                        fix_id="",
                        severity="P1_ELECTRICAL",
                        category="DECOUPLING_ORDER",
                        target_designators=[min_small[0], min_bulk[0], ic_d],
                        target_nets=[pnet],
                        layer=layer_id_to_name(min_small[4]),
                        location_mm=(round(min_small[3][0], 2), round(min_small[3][1], 2)),
                        measured=f"小容 `{min_small[0]}`={min_small[2]:.2f}mm > 大容 `{min_bulk[0]}`={min_bulk[2]:.2f}mm",
                        limit="小高频电容(<=1uF)应比大容(>=4.7uF)更贴近芯片电源脚",
                        root_cause=f"`{ic_d}`({pnet}) 退耦顺序颠倒：大容 `{min_bulk[0]}` 挡在小容 `{min_small[0]}` 前面",
                        suggested_tool="easyeda-cli",
                        suggested_action=f"用 easyeda-cli 对调 `{min_small[0]}` 与 `{min_bulk[0]}` 位置，让小容最贴 `{ic_d}` 引脚",
                    )
                )

    inner1_sig_cnt, inner2_split_risk, ref_plane_fixes = resolve_ref_plane_audit(
        raw_lines, raw_pours, copper_layers, ground_nets
    )
    silk_hidden_cnt = sum(1 for s in raw_silks if s.get("visible") is False)

    metrics_obj = PhysicalEngineeringMetrics(
        profile_name=profile.profile_name,
        copper_thickness_oz=profile.electrical.copper_thickness_oz,
        temp_rise_c=profile.electrical.temp_rise_c,
        silkscreen_checked_count=silk_checked,
        silkscreen_collision_count=silk_collisions,
        silkscreen_upside_down_count=silk_upside_down,
        silkscreen_duplicate_count=silk_duplicates,
        silkscreen_hidden_crowded_count=silk_hidden_cnt,
        crystal_mcu_distance_mm=crystal_mcu_dist,
        crystal_underneath_wire_crossings=crystal_crossings,
        crystal_via_fence_count=crystal_fence_cnt,
        decoupling_gnd_via_avg_dist_mm=dec_gnd_avg,
        decoupling_gnd_via_max_dist_mm=dec_gnd_max,
        impedance_stackup_preset=imp_plan.stackup_preset,
        impedance_diff_summary=imp_diff_summary,
        capacitor_order_checked_rails=cap_order_checked,
        capacitor_order_violations=cap_order_violations,
        inner1_signal_line_count=inner1_sig_cnt,
        inner2_split_plane_risk=inner2_split_risk,
        power_net_verifications=power_verifs,
    )
    return metrics_obj, {
        "silk_issues": silk_issues,
        "crystal_fixes": crystal_fixes,
        "decoupling_fixes": decoupling_fixes,
        "ref_plane_fixes": ref_plane_fixes,
        "dec_targets": dec_targets,
    }


def build_eval_report_from_raw(
    raw: dict[str, Any],
    *,
    run_id: str,
    iteration: int,
    eprj3_path: str | Path,
    session_id: str,
    cli_version: str,
    context: BoardContext,
    constraints: LayoutConstraints | None,
    plan: LayoutPlan | None,
    telemetry: RunTelemetry,
    initial_ratlines: int,
    screenshot_path: Path | None = None,
    profile: EngineeringProfile | None = None,
    cloud_project_uuid: str | None = None,
) -> EvalReport:
    """Compute objective quantitative metrics, constraint compliance, and surgical `ActionableFix` items."""
    eff_profile = profile or load_engineering_profile()
    drc_raw = raw.get("drc") or {}
    drc_state = str(drc_raw.get("state") or "notChecked")
    if drc_state not in {"passed", "failed", "incomplete", "notChecked"}:
        drc_state = "failed"

    violations: list[DrcViolationItem] = []
    for v in drc_raw.get("violations") or []:
        pos = v.get("position") or {}
        px_mm, py_mm = point_mil_to_mm(pos.get("x", 0.0), pos.get("y", 0.0))
        min_d = mil_to_mm(v["minDistance"]) if isinstance(v.get("minDistance"), (int, float)) else None
        clr = mil_to_mm(v["clearance"]) if isinstance(v.get("clearance"), (int, float)) else None
        violations.append(
            DrcViolationItem(
                rule_name=str(v.get("ruleName") or "DRC"),
                error_type=str(v.get("errorType") or "ERROR"),
                layer_ids=[int(x) for x in (v.get("layerIds") or [])],
                position_mm=(px_mm, py_mm),
                obj1=str(v.get("obj1") or v.get("obj1Type") or ""),
                obj2=str(v.get("obj2") or v.get("obj2Type") or ""),
                min_distance_mm=min_d,
                clearance_mm=clr,
                explanation=str(v.get("explanation") or v.get("errorType") or ""),
            )
        )

    drc_error_count = int(drc_raw.get("totalCount") or len(violations))
    if drc_state == "passed":
        drc_error_count = 0

    # Ratlines & unrouted breakdown
    unrouted_total = int(raw.get("ratlineTotal") or 0)
    raw_ratlines = list(raw.get("ratlines") or [])
    unrouted_counter = Counter(str(r.get("net") or "<UNNAMED>") for r in raw_ratlines)
    unrouted_nets = [
        UnroutedNetItem(net=net, unrouted_count=cnt)
        for net, cnt in sorted(unrouted_counter.items(), key=lambda x: (-x[1], x[0]))
    ]
    denom_ratlines = max(initial_ratlines, unrouted_total, 1)
    unrouted_rate = round(min(1.0, unrouted_total / denom_ratlines), 4) if initial_ratlines > 0 or unrouted_total > 0 else 0.0

    # Trace lengths & per-pair differential skew measurement
    net_len_mil: dict[str, float] = raw.get("netLengthsMil") or {}
    raw_lines = list(raw.get("lines") or [])
    if net_len_mil:
        total_trace_length_mm = round(sum(mil_to_mm(v) for v in net_len_mil.values()), 3)
    else:
        total_trace_length_mm = round(
            sum(
                math.hypot(
                    point_mil_to_mm(ln.get("x2", 0.0), ln.get("y2", 0.0))[0]
                    - point_mil_to_mm(ln.get("x1", 0.0), ln.get("y1", 0.0))[0],
                    point_mil_to_mm(ln.get("x2", 0.0), ln.get("y2", 0.0))[1]
                    - point_mil_to_mm(ln.get("x1", 0.0), ln.get("y1", 0.0))[1],
                )
                for ln in raw_lines
            ),
            3,
        )
    via_count = int(raw.get("viaCount") or 0)

    diff_measurements, diff_fixes = compute_diff_pair_measurements(raw, context, eff_profile)
    measured_skews = [dm.skew_mm for dm in diff_measurements if dm.skew_mm is not None]
    diff_pair_max_skew_mm = max(measured_skews) if measured_skews else None

    # Persisted component poses from fresh session
    persisted_by_des = {str(c.get("designator") or ""): c for c in (raw.get("components") or [])}
    ctx_by_des = {c.designator: c for c in context.components}
    copper_layers = int(raw.get("copperLayerCount") or context.stackup.copper_layer_count)
    ground_nets = {n.name.upper() for n in context.nets if n.net_type == "GROUND"} | {"GND"}

    # 100% Physical Geometric Engineering Audit (silkscreen, crystal, decoupling GND via, power ampacity, ref planes)
    eng_metrics, surgical_extra = _compute_physical_engineering_metrics(
        raw,
        context=context,
        plan=plan,
        profile=eff_profile,
        persisted_by_des=persisted_by_des,
        copper_layers=copper_layers,
        ground_nets=ground_nets,
    )
    eng_metrics.diff_pairs_total = len(diff_measurements)
    eng_metrics.diff_pairs_passed = sum(1 for dm in diff_measurements if dm.passed)

    def _weighted_coupled_pct(subset: list[Any]) -> float | None:
        num = 0.0
        den = 0.0
        for dm in subset:
            if dm.coupled_length_mm is None or dm.coupled_ratio_pct is None:
                continue
            avg_len = 0.0
            if dm.pos_length_mm is not None and dm.neg_length_mm is not None:
                avg_len = 0.5 * (dm.pos_length_mm + dm.neg_length_mm)
            elif dm.pos_length_mm is not None:
                avg_len = dm.pos_length_mm
            elif dm.neg_length_mm is not None:
                avg_len = dm.neg_length_mm
            if avg_len > 1e-4:
                num += dm.coupled_length_mm
                den += avg_len
        return round(min(100.0, num / den * 100.0), 1) if den > 1e-4 else None

    usb3_dms = [dm for dm in diff_measurements if dm.speed_band == "USB3_HS"]
    usb2_dms = [dm for dm in diff_measurements if dm.speed_band == "USB2_LS"]
    eng_metrics.diff_pair_coupled_ratio_pct = _weighted_coupled_pct(diff_measurements)
    eng_metrics.diff_usb3_coupled_ratio_pct = _weighted_coupled_pct(usb3_dms)
    eng_metrics.diff_usb2_coupled_ratio_pct = _weighted_coupled_pct(usb2_dms)
    eng_metrics.diff_usb3_pair_count = len(usb3_dms)
    eng_metrics.diff_usb2_pair_count = len(usb2_dms)

    power_verif_by_net = {pv.net_name: pv for pv in eng_metrics.power_net_verifications}
    has_pours_data = "pours" in raw
    has_vias_data = "vias" in raw
    raw_pours = list(raw.get("pours") or [])
    raw_vias = list(raw.get("vias") or [])

    top_smd = 0
    bottom_smd = 0
    tht_cnt = 0
    for des, comp_raw in persisted_by_des.items():
        ctx_c = ctx_by_des.get(des)
        if ctx_c and ctx_c.category_hint == "MOUNTING":
            continue
        is_tht = (ctx_c is not None and ctx_c.mount_type in {"THT", "MIXED"}) or any(
            _is_through_hole_pin_raw(p) for p in (comp_raw.get("pins") or [])
        )
        if is_tht:
            tht_cnt += 1
        elif int(comp_raw.get("layer", 1)) == 2:
            bottom_smd += 1
        else:
            top_smd += 1

    total_smd = top_smd + bottom_smd
    primary_side = plan.assembly_policy.primary_side if plan is not None else "TOP"
    primary_count = top_smd if primary_side == "TOP" else bottom_smd
    primary_side_ratio = round(primary_count / total_smd, 4) if total_smd > 0 else 1.0

    # Quantitative constraint compliance checks on persisted fresh-session geometry
    checks: list[ConstraintCheckResult] = []
    decoupling_measured: list[float] = []
    dec_targets: list[tuple[str, str, str, list[str], float]] = surgical_extra["dec_targets"]

    for cap_des, ic_des, pnet, pnums, _max_d in dec_targets:
        cap_c = persisted_by_des.get(cap_des)
        ic_c = persisted_by_des.get(ic_des)
        if not cap_c or not ic_c:
            continue
        dist = _measure_decoupling_distance_mm(cap_c, ic_c, pnet, pnums)
        if dist is not None:
            decoupling_measured.append(dist)

    avg_dec_dist = round(sum(decoupling_measured) / len(decoupling_measured), 3) if decoupling_measured else None

    for c in (constraints.constraints if constraints is not None else []):
        if c.category == "DECOUPLING":
            thresh = float(c.params.get("max_distance_mm", 4.5))
            eff_thresh = round(thresh + 2.0, 2)
            hf_dists, bulk_dists = _split_decoupling_cap_distances(
                dec_targets,
                persisted_by_des,
                ctx_by_des,
                cap_filter=(
                    lambda cap_d, ic_d, t_des=c.targets.designators: (
                        not t_des or cap_d in t_des or ic_d in t_des
                    )
                ),
            )
            passed, measured_v, rep_thresh, detail = _format_tiered_cap_check(
                hf_dists, bulk_dists, eff_thresh, _BULK_CAP_MAX_DISTANCE_MM
            )
            checks.append(
                ConstraintCheckResult(
                    constraint_id=c.constraint_id,
                    source_level=c.source_level,
                    passed=passed,
                    measured_value=measured_v,
                    threshold_value=rep_thresh,
                    detail=detail,
                )
            )
        elif c.category == "EDGE_CONNECTOR":
            edge_thresh = float(c.params.get("max_edge_inset_mm", 6.5))
            lock_map = {el.designator: el for el in plan.edge_locks} if plan is not None else {}
            worst_inset = 0.0
            all_ok = True
            details: list[str] = []
            for des in c.targets.designators:
                comp_raw = persisted_by_des.get(des)
                if not comp_raw:
                    all_ok = False
                    details.append(f"{des} 缺失")
                    continue
                el = lock_map.get(des)
                if el is not None:
                    dist_edge = round(_component_edge_distance_mm(comp_raw, ctx_by_des.get(des), el.edge, context), 2)
                    edge_lbl = el.edge
                elif plan is None:
                    # Plan-free audit: measure distance to the nearest board edge automatically!
                    edge_dists = [
                        (ed, round(_component_edge_distance_mm(comp_raw, ctx_by_des.get(des), ed, context), 2))
                        for ed in ("NORTH", "SOUTH", "EAST", "WEST")
                    ]
                    edge_lbl, dist_edge = min(edge_dists, key=lambda x: x[1])
                else:
                    all_ok = False
                    details.append(f"{des} 未锁边或缺失")
                    continue
                worst_inset = max(worst_inset, dist_edge)
                if dist_edge > edge_thresh + 3.0:
                    all_ok = False
                details.append(f"{des}@{edge_lbl}距边{dist_edge}mm")
            checks.append(
                ConstraintCheckResult(
                    constraint_id=c.constraint_id,
                    source_level=c.source_level,
                    passed=all_ok,
                    measured_value=round(worst_inset, 2),
                    threshold_value=round(edge_thresh + 3.0, 2),
                    detail="; ".join(details) or "无锁边器件",
                )
            )
        elif c.category == "MOUNTING_KEEPOUT":
            violated = []
            for h in context.board.mounting_holes:
                for des, comp_raw in persisted_by_des.items():
                    if ctx_by_des.get(des) and ctx_by_des[des].category_hint == "MOUNTING":
                        continue
                    cx, cy = point_mil_to_mm(comp_raw["x"], comp_raw["y"])
                    if math.hypot(cx - h.x_mm, cy - h.y_mm) < h.keepout_radius_mm:
                        violated.append(f"{des}@{h.id}")
            checks.append(
                ConstraintCheckResult(
                    constraint_id=c.constraint_id,
                    source_level=c.source_level,
                    passed=len(violated) == 0,
                    measured_value=len(violated),
                    threshold_value=0,
                    detail="所有器件均避让安装孔禁布圆" if not violated else f"侵入安装孔: {', '.join(violated)}",
                )
            )
        elif c.category == "ASSEMBLY_SIDE_POLICY":
            if plan is None or plan.assembly_policy.placement_mode == "DOUBLE_SIDE_ALLOWED":
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=True,
                        measured_value=f"TOP={top_smd}, BOTTOM={bottom_smd}",
                        threshold_value="DOUBLE_SIDE_ALLOWED" if plan is not None else "OBSERVED",
                        detail=f"贴片分布：TOP SMD={top_smd}, BOTTOM SMD={bottom_smd}, THT={tht_cnt}",
                    )
                )
            else:
                min_ratio = float(c.params.get("single_side_min_ratio", 0.85))
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=primary_side_ratio >= min_ratio,
                        measured_value=primary_side_ratio,
                        threshold_value=min_ratio,
                        detail=f"主贴片面 SMD 占比={primary_side_ratio*100:.1f}% (目标 ≥ {min_ratio*100:.0f}%)",
                    )
                )
        elif c.category == "DIFF_PAIR":
            has_diff_drc = any("differential" in v.error_type.lower() or "diff" in v.rule_name.lower() for v in violations)
            if diff_measurements:
                failed_dps = [dm for dm in diff_measurements if not dm.passed]
                passed = (len(failed_dps) == 0) and not has_diff_drc
                eff_thr = min(dm.limit_mm for dm in diff_measurements)
                detail = (
                    f"{eng_metrics.diff_pairs_passed}/{eng_metrics.diff_pairs_total} 对达标，"
                    f"最大长度差={diff_pair_max_skew_mm} mm"
                    + (f"（超差：{', '.join(f'{d.pair_name}={d.skew_mm}mm' for d in failed_dps[:3])}）" if failed_dps else "")
                )
            else:
                eff_thr = float(c.params.get("max_skew_mm", 2.5))
                passed = (diff_pair_max_skew_mm is None or diff_pair_max_skew_mm <= eff_thr) and not has_diff_drc
                detail = f"差分对最大长度差={diff_pair_max_skew_mm} mm, 差分DRC报错={has_diff_drc}"
            checks.append(
                ConstraintCheckResult(
                    constraint_id=c.constraint_id,
                    source_level=c.source_level,
                    passed=passed,
                    measured_value=diff_pair_max_skew_mm,
                    threshold_value=eff_thr,
                    detail=detail,
                )
            )
        elif c.category == "CRYSTAL_CLOCK":
            xtal_thr = round(float(c.params.get("max_distance_mm", 6.0)) + 2.0, 2)
            dist = eng_metrics.crystal_mcu_distance_mm
            crossings = eng_metrics.crystal_underneath_wire_crossings
            fence = eng_metrics.crystal_via_fence_count
            if dist is not None:
                passed = (dist <= xtal_thr) and ((crossings or 0) == 0)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=passed,
                        measured_value=dist,
                        threshold_value=xtal_thr,
                        detail=f"实测晶振-MCU距={dist}mm (≤{xtal_thr}mm), 底部跨线={crossings or 0}, GND围栏过孔={fence or 0}",
                    )
                )
            else:
                ack = True if plan is None else any(r.constraint_id == c.constraint_id for r in plan.constraint_responses)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=ack and ((crossings or 0) == 0),
                        measured_value=crossings or 0,
                        threshold_value=0,
                        detail=f"晶振底部跨线={crossings or 0}, GND围栏过孔={fence or 0}",
                    )
                )
        elif c.category == "THERMAL_POWER_LOOP":
            filter_thr = round(float(c.params.get("max_filter_cap_distance_mm", c.params.get("max_distance_mm", 5.5))) + 2.5, 2)
            ic_targets = set(c.targets.designators)
            hf_pwr_dists, bulk_pwr_dists = _split_decoupling_cap_distances(
                dec_targets,
                persisted_by_des,
                ctx_by_des,
                cap_filter=(
                    lambda cap_d, ic_d, t_set=ic_targets: (
                        not t_set or ic_d in t_set or cap_d in t_set
                    )
                ),
            )
            target_nets = c.targets.nets or list(power_verif_by_net.keys())
            rel_pvs = [power_verif_by_net[n] for n in target_nets if n in power_verif_by_net]
            amp_all_ok = all(pv.ampacity_passed for pv in rel_pvs) if rel_pvs else True
            has_any_cap = bool(hf_pwr_dists or bulk_pwr_dists)
            if has_any_cap:
                cap_ok, meas_cap, thr_cap, cap_detail = _format_tiered_cap_check(
                    hf_pwr_dists,
                    bulk_pwr_dists,
                    filter_thr,
                    _BULK_CAP_MAX_DISTANCE_MM,
                    hf_label="高频滤波(≤1uF)",
                    bulk_label="储能大容(≥10uF)",
                )
            else:
                cap_ok, meas_cap, thr_cap, cap_detail = (True, None, filter_thr, "")
            passed = cap_ok and amp_all_ok
            pwr_summary = "; ".join(
                f"{pv.net_name}({'铜皮' if (pv.has_local_power_pour or pv.has_inner_power_plane) else (f'{pv.measured_max_width_mm:.3f}mm' if pv.measured_max_width_mm is not None else '无走线')}/IPC≥{pv.ipc_min_width_mm:.2f}mm)"
                for pv in rel_pvs
            )
            detail_parts = []
            if cap_detail:
                detail_parts.append(cap_detail)
            if pwr_summary:
                detail_parts.append(pwr_summary)
            checks.append(
                ConstraintCheckResult(
                    constraint_id=c.constraint_id,
                    source_level=c.source_level,
                    passed=passed,
                    measured_value=meas_cap if meas_cap is not None else amp_all_ok,
                    threshold_value=thr_cap if meas_cap is not None else True,
                    detail="；".join(detail_parts) or "电源载流物理核验通过",
                )
            )
        elif c.category == "STACKUP_REFERENCE":
            if has_pours_data:
                gnd_layers = sorted(
                    {
                        int(pr.get("layer", 0))
                        for pr in raw_pours
                        if str(pr.get("net") or "").upper() in ground_nets and pr.get("hasPolygon", True) is not False
                    }
                )
                pwr_planes = sorted(
                    {
                        int(pr.get("layer", 0))
                        for pr in raw_pours
                        if int(pr.get("layer", 0)) >= 15
                        and str(pr.get("net") or "").upper() not in ground_nets
                        and pr.get("hasPolygon", True) is not False
                    }
                )
                if copper_layers >= 4:
                    has_inner_gnd = any(lid >= 15 for lid in gnd_layers)
                    inner1_clean = (eng_metrics.inner1_signal_line_count or 0) == 0
                    passed = has_inner_gnd and inner1_clean
                    min_req = 1
                else:
                    min_req = 2 if copper_layers >= 2 else 1
                    passed = len(gnd_layers) >= min_req
                detail = (
                    f"实测 GND 参考铺铜层={gnd_layers}"
                    + (f", INNER_1非地走线={eng_metrics.inner1_signal_line_count}段" if eng_metrics.inner1_signal_line_count is not None else "")
                    + (f", 内电电源层={pwr_planes}" if pwr_planes else "")
                )
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=passed,
                        measured_value=len(gnd_layers),
                        threshold_value=min_req,
                        detail=detail,
                    )
                )
            elif plan is not None:
                planned_layers = len(plan.via_policy.ground_pour_layers)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=planned_layers >= min(2, copper_layers),
                        measured_value=planned_layers,
                        threshold_value=min(2, copper_layers),
                        detail=f"规划 GND 参考层={plan.via_policy.ground_pour_layers}",
                    )
                )
        elif c.category == "VIA_BUDGET":
            sig_net_types = {n.name: n.net_type for n in context.nets}
            sig_pin_counts = {n.name: len(n.pin_refs) for n in context.nets}
            explicit_power_nets = {d.net_name for d in plan.power_delivery_plan} if plan is not None else set()
            if has_vias_data:
                sig_via_counts = Counter(
                    str(v.get("net") or "")
                    for v in raw_vias
                    if str(v.get("net") or "").strip()
                    and str(v.get("net") or "").upper() not in ground_nets
                    and str(v.get("net") or "") not in explicit_power_nets
                    and sig_net_types.get(str(v.get("net") or ""), "SIGNAL") not in {"GROUND", "POWER"}
                )
                default_budget = plan.via_policy.max_vias_per_signal_net if plan is not None else 2
                budget = int(c.params.get("max_vias_per_signal_net", default_budget))
                over_budget: list[tuple[str, int, int]] = []
                max_p2p_vias = 0
                worst_net = ""
                worst_vias = 0
                for net_n, cnt in sig_via_counts.items():
                    pcnt = sig_pin_counts.get(net_n, 2)
                    net_lim = (budget + 1) if pcnt <= 3 else (budget + max(1, pcnt - 2))
                    if pcnt <= 3 and cnt > max_p2p_vias:
                        max_p2p_vias = cnt
                    if cnt > worst_vias:
                        worst_vias = cnt
                        worst_net = net_n
                    if cnt > net_lim:
                        over_budget.append((net_n, cnt, net_lim))
                passed = len(over_budget) == 0
                eff_budget = budget + 1
                if over_budget:
                    off_str = ", ".join(f"{n}={v}(≤{lim})" for n, v, lim in over_budget[:4])
                    detail = f"信号过孔超标: {off_str} (点对点上限 ≤{eff_budget}, 全板总过孔={via_count})"
                else:
                    detail = (
                        f"点对点信号单网最大过孔={max_p2p_vias} (≤{eff_budget}; "
                        f"全网最高 {worst_net}={worst_vias}, 全板总过孔={via_count})"
                    )
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=passed,
                        measured_value=max_p2p_vias if passed else max(v for _, v, _ in over_budget),
                        threshold_value=eff_budget,
                        detail=detail,
                    )
                )
            elif plan is not None:
                ack = any(r.constraint_id == c.constraint_id for r in plan.constraint_responses)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=ack,
                        measured_value=via_count,
                        threshold_value=plan.via_policy.max_vias_per_signal_net,
                        detail=f"全板实测总过孔={via_count}（已启用低过孔偏好={plan.via_policy.minimize_vias}）",
                    )
                )
        elif c.category == "EMI_ISOLATION":
            if plan is not None:
                zone_centroids: dict[str, tuple[float, float]] = {}
                for z in plan.zones:
                    pts = [
                        point_mil_to_mm(persisted_by_des[d]["x"], persisted_by_des[d]["y"])
                        for d in z.designators
                        if d in persisted_by_des
                    ]
                    if pts:
                        zone_centroids[z.zone_id] = (
                            sum(p[0] for p in pts) / len(pts),
                            sum(p[1] for p in pts) / len(pts),
                        )
                sep_dists = [
                    round(math.hypot(zone_centroids[z.zone_id][0] - zone_centroids[ka][0], zone_centroids[z.zone_id][1] - zone_centroids[ka][1]), 2)
                    for z in plan.zones
                    for ka in z.keep_away_from_zones
                    if z.zone_id in zone_centroids and ka in zone_centroids
                ]
                if sep_dists:
                    min_sep = min(sep_dists)
                    checks.append(
                        ConstraintCheckResult(
                            constraint_id=c.constraint_id,
                            source_level=c.source_level,
                            passed=min_sep >= 6.0,
                            measured_value=min_sep,
                            threshold_value=6.0,
                            detail=f"实测隔离功能区质心最小间距={min_sep}mm (≥6.0mm)",
                        )
                    )
                else:
                    ack = any(r.constraint_id == c.constraint_id for r in plan.constraint_responses)
                    checks.append(
                        ConstraintCheckResult(
                            constraint_id=c.constraint_id,
                            source_level=c.source_level,
                            passed=ack,
                            measured_value=ack,
                            threshold_value=True,
                            detail="隔离分区规划与物理布局已核验" if ack else "未回应隔离约束",
                        )
                    )
        elif c.source_level == "L3_FALLBACK":
            if plan is not None:
                ack = any(r.constraint_id == c.constraint_id for r in plan.constraint_responses)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=ack,
                        measured_value=ack,
                        threshold_value=True,
                        detail="L3 降级条目已显式回应并标记人工复核" if ack else "未回应 L3 降级提示",
                    )
                )
        else:
            all_present = all(d in persisted_by_des for d in c.targets.designators)
            if plan is not None:
                ack = any(r.constraint_id == c.constraint_id for r in plan.constraint_responses)
                checks.append(
                    ConstraintCheckResult(
                        constraint_id=c.constraint_id,
                        source_level=c.source_level,
                        passed=ack and all_present,
                        measured_value=f"placed={len(c.targets.designators) if all_present else 'missing'}, drc={drc_error_count}",
                        threshold_value="all_placed & honored",
                        detail=f"目标器件实测落位核验通过 (DRC={drc_error_count})" if (ack and all_present) else "目标器件缺失或未回应约束",
                    )
                )

    compliance_rate = round(sum(1 for ck in checks if ck.passed) / len(checks), 4) if checks else 1.0

    # Assemble surgical `actionable_fixes` across ALL 9 engineering dimensions
    eff_cloud_uuid = cloud_project_uuid or extract_cloud_uuid(eprj3_path)
    if is_cloud_project_ref(eprj3_path):
        norm_verif_path = str(eprj3_path).strip()
    else:
        norm_verif_path = str(Path(eprj3_path).resolve()).replace("\\", "/")

    raw_fixes: list[ActionableFix] = []
    raw_fixes.extend(resolve_drc_fixes(violations, persisted_by_des, raw_lines))
    raw_fixes.extend(resolve_unrouted_fixes(unrouted_nets, raw_ratlines, persisted_by_des, raw_lines, raw_vias, context))
    raw_fixes.extend(resolve_mounting_hole_fixes(persisted_by_des, context))
    raw_fixes.extend(surgical_extra["ref_plane_fixes"])
    raw_fixes.extend(resolve_power_ampacity_fixes(eng_metrics.power_net_verifications, raw_lines, eff_profile))
    raw_fixes.extend(diff_fixes)
    raw_fixes.extend(surgical_extra["crystal_fixes"])
    raw_fixes.extend(surgical_extra["decoupling_fixes"])
    raw_fixes.extend(resolve_silkscreen_fixes(surgical_extra["silk_issues"], norm_verif_path))
    actionable_fixes = finalize_actionable_fixes(raw_fixes)

    # Overall pass/fail & coordinate-precise feedback
    drc_zero_pass = (drc_error_count == 0) and (drc_state == "passed")
    routing_complete_pass = unrouted_total == 0
    constraints_pass = compliance_rate >= 0.85
    blocking_reasons: list[str] = []

    if not drc_zero_pass:
        blocking_reasons.append(f"原生 DRC 未清零：{drc_error_count} 处错误 (state={drc_state})")
    if not routing_complete_pass:
        blocking_reasons.append(f"仍有 {unrouted_total} 条未布通飞线（未布通率 {unrouted_rate*100:.1f}%）")
    if not constraints_pass:
        blocking_reasons.append(f"约束遵从率 {compliance_rate*100:.1f}% 低于目标阈值 85.0%")

    physical_dfm_pass = True
    if eng_metrics.silkscreen_checked_count > 0:
        if eng_metrics.silkscreen_collision_count > 0:
            physical_dfm_pass = False
            blocking_reasons.append(f"丝印存在 {eng_metrics.silkscreen_collision_count} 处碰撞")
        if eng_metrics.silkscreen_upside_down_count > 0:
            physical_dfm_pass = False
            blocking_reasons.append(f"丝印存在 {eng_metrics.silkscreen_upside_down_count} 处倒置文字")
        if eng_metrics.silkscreen_duplicate_count > 0:
            physical_dfm_pass = False
            blocking_reasons.append(f"丝印存在 {eng_metrics.silkscreen_duplicate_count} 处重复功能文字")
    failed_power = [pv for pv in eng_metrics.power_net_verifications if not pv.ampacity_passed]
    if failed_power:
        physical_dfm_pass = False
        for pv in failed_power:
            blocking_reasons.append(f"电源网络 {pv.net_name} 载流未达标：{pv.detail}")
    if diff_fixes:
        physical_dfm_pass = False
        blocking_reasons.append(f"{len(diff_fixes)} 对差分超等长容差（{', '.join(f.target_nets[0] for f in diff_fixes[:3])}）")
    if (eng_metrics.inner1_signal_line_count or 0) > 0:
        physical_dfm_pass = False
        blocking_reasons.append(f"INNER_1 地参考平面被 {eng_metrics.inner1_signal_line_count} 段非地信号线割裂")

    # Populate surgical feedback_for_next_iter directly from actionable_fixes (zero vague boilerplate!)
    feedback: list[str] = [
        f"[{fx.fix_id}][{fx.severity}][{fx.category}] {fx.root_cause} -> {fx.suggested_action}"
        for fx in actionable_fixes
    ]
    for ck in checks:
        if not ck.passed and not any(ck.constraint_id in fb for fb in feedback):
            feedback.append(f"约束 {ck.constraint_id} 未达标：{ck.detail}")

    overall_pass = drc_zero_pass and routing_complete_pass and constraints_pass and physical_dfm_pass

    return EvalReport(
        schema_version="1.0",
        run_id=run_id,
        iteration=iteration,
        verification_session=VerificationSession(
            eprj3_path=norm_verif_path,
            cloud_project_uuid=eff_cloud_uuid,
            reopened_in_fresh_session=True,
            session_id=session_id,
            verified_at=datetime.now(timezone.utc),
            cli_version=cli_version,
            drc_state=drc_state,  # type: ignore[arg-type]
            screenshot_path=str(screenshot_path.resolve()).replace("\\", "/") if screenshot_path else None,
        ),
        run_telemetry=telemetry,
        metrics=EvalMetrics(
            copper_layer_count=copper_layers,
            drc_error_count=drc_error_count,
            drc_warning_count=0,
            total_ratlines_initial=initial_ratlines,
            unrouted_ratlines=unrouted_total,
            unrouted_rate=unrouted_rate,
            total_trace_length_mm=total_trace_length_mm,
            via_count=via_count,
            diff_pair_max_skew_mm=diff_pair_max_skew_mm,
            side_distribution=SideDistribution(
                top_smd_count=top_smd,
                bottom_smd_count=bottom_smd,
                tht_count=tht_cnt,
                primary_side_smd_ratio=primary_side_ratio,
            ),
            constraint_compliance_rate=compliance_rate,
            avg_decoupling_distance_mm=avg_dec_dist,
            engineering_metrics=eng_metrics,
        ),
        pass_status=PassStatus(
            overall_pass=overall_pass,
            drc_zero_pass=drc_zero_pass,
            routing_complete_pass=routing_complete_pass,
            constraints_pass=constraints_pass,
            blocking_reasons=blocking_reasons,
        ),
        constraint_checks=checks,
        drc_violations=violations,
        unrouted_nets=unrouted_nets,
        diff_pair_measurements=diff_measurements,
        actionable_fixes=actionable_fixes,
        feedback_for_next_iter=feedback,
    )


class FreshSessionEvaluator:
    """Opens a saved `.eprj3` or `cloud:<uuid>` in a brand-new isolated `lceda-pro` session for read-only audit."""

    def __init__(self, cli: LcedaCli | None = None) -> None:
        self.cli = cli or LcedaCli()

    def evaluate(
        self,
        *,
        eprj3_path: str | Path | None = None,
        cloud_project_uuid: str | None = None,
        run_id: str,
        iteration: int,
        context: BoardContext,
        constraints: LayoutConstraints | None = None,
        plan: LayoutPlan | None = None,
        telemetry: RunTelemetry,
        initial_ratlines: int = 0,
        screenshot_out_path: str | Path | None = None,
        profile: EngineeringProfile | None = None,
        headless: bool = True,
    ) -> EvalReport:
        eff_cloud_uuid = cloud_project_uuid or (
            extract_cloud_uuid(eprj3_path) if eprj3_path is not None else None
        )
        cli_version = self.cli.get_version()

        # Brand-new isolated session — guarantees zero in-memory cache contamination
        if eff_cloud_uuid:
            with self.cli.open_cloud_project(eff_cloud_uuid, headless=headless) as cs:
                session_id = cs.session.session_id
                raw = self.cli.invoke_file(
                    session_id,
                    EVAL_SCRIPT,
                    args={
                        "boardName": context.project.board_name,
                        "captureScreenshot": screenshot_out_path is not None,
                    },
                    timeout_ms=90000,
                )
            verif_ref: str | Path = f"cloud:{eff_cloud_uuid}"
        else:
            if eprj3_path is None:
                raise ValueError("FreshSessionEvaluator.evaluate requires either eprj3_path or cloud_project_uuid.")
            _, eprj3_file = resolve_eprj3_entry(eprj3_path)
            with self.cli.open_eprj3(eprj3_file, headless=headless, force_stage_copy=True) as staged:
                session_id = staged.session.session_id
                raw = self.cli.invoke_file(
                    session_id,
                    EVAL_SCRIPT,
                    args={
                        "boardName": context.project.board_name,
                        "captureScreenshot": screenshot_out_path is not None,
                    },
                    timeout_ms=90000,
                )
            verif_ref = eprj3_file

        saved_screenshot: Path | None = None
        if screenshot_out_path is not None and raw.get("screenshotBase64"):
            sp = Path(screenshot_out_path)
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(base64.b64decode(raw["screenshotBase64"]))
            saved_screenshot = sp

        return build_eval_report_from_raw(
            raw,
            run_id=run_id,
            iteration=iteration,
            eprj3_path=verif_ref,
            cloud_project_uuid=eff_cloud_uuid,
            session_id=session_id,
            cli_version=cli_version,
            context=context,
            constraints=constraints,
            plan=plan,
            telemetry=telemetry,
            initial_ratlines=initial_ratlines,
            screenshot_path=saved_screenshot,
            profile=profile,
        )

    def audit_standalone(
        self,
        *,
        project_ref: str | Path,
        run_id: str,
        context: BoardContext | None = None,
        constraints: LayoutConstraints | None = None,
        plan: LayoutPlan | None = None,
        profile: EngineeringProfile | None = None,
        screenshot_out_path: str | Path | None = None,
        board_name: str | None = None,
        headless: bool = True,
    ) -> tuple[BoardContext, LayoutConstraints, EvalReport]:
        """Single-session read-only fresh audit: parses (if uncached) + evaluates in ONE isolated session."""
        import time as _time
        from src.knowledge import KnowledgeRetriever

        t0 = _time.perf_counter()
        eff_cloud_uuid = extract_cloud_uuid(project_ref)
        cli_version = self.cli.get_version()
        run_mode = self.cli.mode_query()

        def _run_probes(session_id: str, source_label: str | Path) -> tuple[BoardContext, dict[str, Any]]:
            eff_ctx = context
            if eff_ctx is None:
                raw_parse = self.cli.invoke_file(
                    session_id,
                    PARSE_SCRIPT,
                    args={"boardName": board_name, "skipSchematic": True},
                    timeout_ms=90000,
                )
                eff_ctx = normalize_raw_board(
                    raw_parse,
                    project_path=source_label,
                    cli_version=cli_version,
                    run_mode=run_mode,
                )
            raw_eval = self.cli.invoke_file(
                session_id,
                EVAL_SCRIPT,
                args={
                    "boardName": board_name or eff_ctx.project.board_name,
                    "captureScreenshot": screenshot_out_path is not None,
                },
                timeout_ms=90000,
            )
            return eff_ctx, raw_eval

        if eff_cloud_uuid:
            verif_ref: str | Path = f"cloud:{eff_cloud_uuid}"
            with self.cli.open_cloud_project(eff_cloud_uuid, headless=headless) as cs:
                session_id = cs.session.session_id
                eff_ctx, raw_eval = _run_probes(session_id, verif_ref)
        else:
            _, eprj3_file = resolve_eprj3_entry(project_ref)
            verif_ref = eprj3_file
            with self.cli.open_eprj3(eprj3_file, headless=headless, force_stage_copy=True) as staged:
                session_id = staged.session.session_id
                eff_ctx, raw_eval = _run_probes(session_id, verif_ref)

        saved_screenshot: Path | None = None
        if screenshot_out_path is not None and raw_eval.get("screenshotBase64"):
            sp = Path(screenshot_out_path)
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(base64.b64decode(raw_eval["screenshotBase64"]))
            saved_screenshot = sp

        eff_constraints = constraints if constraints is not None else KnowledgeRetriever().retrieve(eff_ctx)
        elapsed = round(_time.perf_counter() - t0, 3)
        telemetry = RunTelemetry(
            client="audit",
            provider="other",
            model="deterministic-audit",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            llm_latency_sec=0.0,
            engine_latency_sec=elapsed,
            total_latency_sec=elapsed,
            router_backend="placement_only_fallback",
        )
        report = build_eval_report_from_raw(
            raw_eval,
            run_id=run_id,
            iteration=1,
            eprj3_path=verif_ref,
            cloud_project_uuid=eff_cloud_uuid,
            session_id=session_id,
            cli_version=cli_version,
            context=eff_ctx,
            constraints=eff_constraints,
            plan=plan,
            telemetry=telemetry,
            initial_ratlines=int(raw_eval.get("ratlineTotal") or 0),
            screenshot_path=saved_screenshot,
            profile=profile,
        )
        return (eff_ctx, eff_constraints, report)
