"""Surgical hardware audit locators producing coordinate-precise `ActionableFix` items.

Eliminates vague feedback ("adjust zone spacing") by resolving every DRC violation,
unrouted ratline, differential pair skew, undersized power segment, broken reference
plane, decoupling/crystal violation, and silkscreen collision to exact designators,
nets, layers, coordinates (mm), and one-step actionable remediation commands.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from shapely.geometry import LineString, Point

from src.bridge.units import mil_to_mm, point_mil_to_mm
from src.engine.impedance_calc import (
    classify_diff_pair_protocol,
    classify_diff_pair_speed_band,
    compute_impedance_plan,
)
from src.engine.power_calc import compute_ipc_trace_width_mm
from src.engine.topology_discovery import discover_diff_pairs, legalized_from_live_board
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.eval_report import (
    ActionableFix,
    DiffPairMeasurement,
    DrcViolationItem,
    PowerNetVerification,
    UnroutedNetItem,
)

LAYER_ID_NAMES: dict[int, str] = {
    1: "TOP",
    2: "BOTTOM",
    3: "TOP_SILK",
    4: "BOT_SILK",
    12: "MULTI",
    15: "INNER_1",
    16: "INNER_2",
    17: "INNER_3",
    18: "INNER_4",
    19: "INNER_5",
    20: "INNER_6",
}

_SEVERITY_ORDER = {"P0_BLOCKER": 0, "P1_ELECTRICAL": 1, "P2_DFM": 2}
_CATEGORY_ORDER = {
    "DRC": 0,
    "UNROUTED": 1,
    "MOUNTING_KEEPOUT": 2,
    "REF_PLANE": 3,
    "POWER_AMPACITY": 4,
    "DIFF_SKEW": 5,
    "CRYSTAL": 6,
    "DECOUPLING_ORDER": 7,
    "DECOUPLING_DIST": 8,
    "DECOUPLING_GND_VIA": 9,
    "SILKSCREEN": 10,
}


def layer_id_to_name(layer_id: int | None) -> str | None:
    if layer_id is None:
        return None
    return LAYER_ID_NAMES.get(int(layer_id), f"L{int(layer_id)}")


def _pt_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _round_pt(pt: tuple[float, float]) -> tuple[float, float]:
    return (round(pt[0], 2), round(pt[1], 2))


def _parsed_lines_mm(raw_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ln in raw_lines:
        p1 = point_mil_to_mm(ln.get("x1", 0.0), ln.get("y1", 0.0))
        p2 = point_mil_to_mm(ln.get("x2", 0.0), ln.get("y2", 0.0))
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg_len < 1e-4:
            continue
        out.append(
            {
                "net": str(ln.get("net") or ""),
                "layer": int(ln.get("layer", 1)),
                "p1": p1,
                "p2": p2,
                "len_mm": seg_len,
                "width_mm": round(mil_to_mm(float(ln.get("width", 8.0))), 4),
            }
        )
    return out


def _measure_pair_tight_coupling(
    p_segs: list[dict[str, Any]],
    n_segs: list[dict[str, Any]],
    max_cc_mm: float,
    *,
    sample_step_mm: float = 0.15,
    min_abs_cos: float = 0.96,
) -> tuple[float, float] | None:
    """Measure same-layer parallel tight-coupling length and percentage symmetrically across P and N."""
    if not p_segs or not n_segs:
        return None

    def _by_layer(segs: list[dict[str, Any]]) -> dict[int, list[tuple[float, float, float, float, float, float, float]]]:
        out: dict[int, list[tuple[float, float, float, float, float, float, float]]] = {}
        for s in segs:
            x1, y1 = s["p1"]
            x2, y2 = s["p2"]
            length = s["len_mm"]
            if length < 1e-4:
                continue
            out.setdefault(s["layer"], []).append((x1, y1, x2, y2, length, (x2 - x1) / length, (y2 - y1) / length))
        return out

    def _side_coupled(
        src_by_layer: dict[int, list[tuple[float, float, float, float, float, float, float]]],
        ref_by_layer: dict[int, list[tuple[float, float, float, float, float, float, float]]],
    ) -> tuple[float, float]:
        tot_len = 0.0
        cpl_len = 0.0
        for lay, src_list in src_by_layer.items():
            ref_list = ref_by_layer.get(lay) or []
            for x1, y1, x2, y2, length, ux, uy in src_list:
                tot_len += length
                if not ref_list:
                    continue
                n_steps = max(1, int(math.ceil(length / sample_step_mm)))
                step_len = length / n_steps
                for i in range(n_steps):
                    t = (i + 0.5) / n_steps
                    px = x1 + (x2 - x1) * t
                    py = y1 + (y2 - y1) * t
                    matched = False
                    for rx1, ry1, rx2, ry2, _rl, rux, ruy in ref_list:
                        if abs(ux * rux + uy * ruy) < min_abs_cos:
                            continue
                        if _pt_to_seg_dist(px, py, rx1, ry1, rx2, ry2) <= max_cc_mm:
                            matched = True
                            break
                    if matched:
                        cpl_len += step_len
        return (cpl_len, tot_len)

    p_map = _by_layer(p_segs)
    n_map = _by_layer(n_segs)
    p_cpl, p_tot = _side_coupled(p_map, n_map)
    n_cpl, n_tot = _side_coupled(n_map, p_map)
    total = p_tot + n_tot
    if total < 1e-4:
        return None
    coupled_avg = 0.5 * (p_cpl + n_cpl)
    ratio_pct = round(min(100.0, (p_cpl + n_cpl) / total * 100.0), 1)
    return (round(coupled_avg, 3), ratio_pct)


def compute_diff_pair_measurements(
    raw: dict[str, Any],
    context: BoardContext,
    profile: EngineeringProfile,
) -> tuple[list[DiffPairMeasurement], list[ActionableFix]]:
    """Measure every differential pair's exact P/N lengths, skew vs protocol limit, tight coupling, and best meander segment."""
    diff_pairs = discover_diff_pairs(context, raw.get("diffPairs"))
    if not diff_pairs:
        return ([], [])

    imp = compute_impedance_plan(context, profile)
    limit_by_proto = {r.protocol: r.max_skew_mm for r in imp.diff_rules}
    cc_by_proto = {r.protocol: round(r.width_mm + r.gap_mm + mil_to_mm(2.5), 4) for r in imp.diff_rules}
    default_limit = 0.25 if context.stackup.copper_layer_count >= 4 else 1.50
    default_cc_mm = round(mil_to_mm(12.5) if context.stackup.copper_layer_count >= 4 else mil_to_mm(16.5), 4)

    net_len_mil: dict[str, float] = raw.get("netLengthsMil") or {}
    lines_mm = _parsed_lines_mm(list(raw.get("lines") or []))
    segs_by_net: dict[str, list[dict[str, Any]]] = {}
    sum_len_by_net: dict[str, float] = {}
    for s in lines_mm:
        if s["net"]:
            segs_by_net.setdefault(s["net"], []).append(s)
            sum_len_by_net[s["net"]] = sum_len_by_net.get(s["net"], 0.0) + s["len_mm"]

    def _net_len_mm(net_name: str) -> float | None:
        if net_name in net_len_mil and float(net_len_mil[net_name]) > 0:
            return round(mil_to_mm(float(net_len_mil[net_name])), 3)
        if net_name in sum_len_by_net and sum_len_by_net[net_name] > 0:
            return round(sum_len_by_net[net_name], 3)
        return None

    def _best_tune_segment(net_name: str) -> tuple[str | None, tuple[tuple[float, float], tuple[float, float]] | None, float]:
        segs = segs_by_net.get(net_name) or []
        if not segs:
            return (None, None, 0.0)
        # Prefer longest open straight segment on TOP/BOTTOM signal layers
        outer = [s for s in segs if s["layer"] in (1, 2) and s["len_mm"] >= 1.2]
        pool = outer or segs
        best = max(pool, key=lambda s: s["len_mm"])
        return (
            layer_id_to_name(best["layer"]),
            (_round_pt(best["p1"]), _round_pt(best["p2"])),
            round(best["len_mm"], 2),
        )

    measurements: list[DiffPairMeasurement] = []
    fixes: list[ActionableFix] = []

    for dp in diff_pairs:
        proto = classify_diff_pair_protocol(dp.name, dp.pos_net, dp.neg_net)
        speed_band = classify_diff_pair_speed_band(dp.name, dp.pos_net, dp.neg_net)
        limit_mm = float(dp.max_skew_mm) if dp.max_skew_mm is not None else float(limit_by_proto.get(proto, default_limit))
        max_cc_mm = float(cc_by_proto.get(proto, default_cc_mm))
        p_mm = _net_len_mm(dp.pos_net)
        n_mm = _net_len_mm(dp.neg_net)

        coupling_res = _measure_pair_tight_coupling(
            segs_by_net.get(dp.pos_net) or [],
            segs_by_net.get(dp.neg_net) or [],
            max_cc_mm,
        )
        cpl_len_mm = coupling_res[0] if coupling_res is not None else None
        cpl_ratio_pct = coupling_res[1] if coupling_res is not None else None

        if p_mm is not None and n_mm is not None:
            skew_mm = round(abs(p_mm - n_mm), 3)
            passed = skew_mm <= limit_mm
            shorter = None
            if skew_mm > 0.01:
                shorter = dp.pos_net if p_mm < n_mm else dp.neg_net
        else:
            skew_mm = None
            passed = False if (p_mm is None or n_mm is None) and lines_mm else True
            shorter = dp.pos_net if p_mm is None else (dp.neg_net if n_mm is None else None)

        tune_layer: str | None = None
        tune_seg: tuple[tuple[float, float], tuple[float, float]] | None = None
        tune_seg_len = 0.0
        if shorter:
            tune_layer, tune_seg, tune_seg_len = _best_tune_segment(shorter)

        measurements.append(
            DiffPairMeasurement(
                pair_name=dp.name,
                protocol=proto,
                speed_band=speed_band,
                pos_net=dp.pos_net,
                neg_net=dp.neg_net,
                pos_length_mm=p_mm,
                neg_length_mm=n_mm,
                skew_mm=skew_mm,
                limit_mm=round(limit_mm, 3),
                coupled_length_mm=cpl_len_mm,
                coupled_ratio_pct=cpl_ratio_pct,
                coupling_max_cc_mm=round(max_cc_mm, 3),
                passed=passed,
                shorter_net=shorter,
                suggested_tune_layer=tune_layer,
                suggested_tune_segment_mm=tune_seg,
            )
        )

        if not passed and skew_mm is not None and shorter:
            longer = dp.neg_net if shorter == dp.pos_net else dp.pos_net
            loc = (
                _round_pt(((tune_seg[0][0] + tune_seg[1][0]) * 0.5, (tune_seg[0][1] + tune_seg[1][1]) * 0.5))
                if tune_seg
                else None
            )
            seg_hint = (
                f"在 {tune_layer} 层直段 {tune_seg[0]}->{tune_seg[1]}（长 {tune_seg_len:.1f}mm）处给 `{shorter}` 补 {skew_mm:.2f}mm 蛇形等长，或拉直 `{longer}` 绕路段"
                if tune_seg
                else f"用 easyeda-cli 给 `{shorter}` 补 {skew_mm:.2f}mm 蛇形绕线或缩短 `{longer}` 绕路"
            )
            fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="DIFF_SKEW",
                    target_nets=[dp.pos_net, dp.neg_net],
                    layer=tune_layer,
                    location_mm=loc,
                    segment_mm=tune_seg,
                    measured=f"skew={skew_mm:.3f}mm ({dp.pos_net}={p_mm:.3f}mm, {dp.neg_net}={n_mm:.3f}mm)",
                    limit=f"<= {limit_mm:.3f}mm ({proto})",
                    root_cause=f"差分对 `{dp.name}` 中 `{shorter}` 短 {skew_mm:.3f}mm，超过协议等长容差",
                    suggested_tool="easyeda-cli",
                    suggested_action=seg_hint,
                )
            )

    measurements.sort(key=lambda m: (m.passed, -(m.skew_mm if m.skew_mm is not None else -1.0), m.pair_name))
    return (measurements, fixes)


def resolve_drc_fixes(
    violations: list[DrcViolationItem],
    persisted_by_des: dict[str, dict[str, Any]],
    raw_lines: list[dict[str, Any]],
) -> list[ActionableFix]:
    """Spatially map each native DRC violation to concrete designators, pads, and nets."""
    if not violations:
        return []

    lines_mm = _parsed_lines_mm(raw_lines)
    # Pre-index all component pins in mm
    all_pins: list[tuple[str, str, str, int, float, float]] = []
    for des, comp in persisted_by_des.items():
        for p in comp.get("pins") or []:
            px, py = point_mil_to_mm(p.get("x", 0.0), p.get("y", 0.0))
            all_pins.append((des, str(p.get("padNumber") or ""), str(p.get("net") or ""), int(p.get("layer", 1)), px, py))

    fixes: list[ActionableFix] = []
    for v in violations[:25]:
        vx, vy = v.position_mm
        lset = set(v.layer_ids)
        near_pins: list[tuple[float, str, str, str]] = []
        for des, pnum, net, play, px, py in all_pins:
            if lset and play != 12 and play not in lset:
                continue
            d = math.hypot(vx - px, vy - py)
            if d <= 2.2:
                near_pins.append((d, des, pnum, net))
        near_pins.sort(key=lambda x: x[0])

        near_nets: list[str] = []
        for s in lines_mm:
            if not s["net"]:
                continue
            if lset and s["layer"] not in lset:
                continue
            if _pt_to_seg_dist(vx, vy, s["p1"][0], s["p1"][1], s["p2"][0], s["p2"][1]) <= 0.9:
                if s["net"] not in near_nets:
                    near_nets.append(s["net"])

        target_des: list[str] = []
        pin_labels: list[str] = []
        for _, des, pnum, net in near_pins[:3]:
            if des not in target_des:
                target_des.append(des)
            pin_labels.append(f"{des}.{pnum}" + (f"({net})" if net else ""))
            if net and net not in near_nets:
                near_nets.append(net)

        lay_name = layer_id_to_name(v.layer_ids[0]) if v.layer_ids else None
        clr_txt = (
            f"实测 {v.clearance_mm:.3f}mm < 要求 {v.min_distance_mm:.3f}mm"
            if (v.clearance_mm is not None and v.min_distance_mm is not None)
            else v.explanation or v.error_type
        )
        near_txt = f"附近焊盘: {', '.join(pin_labels[:2])}" if pin_labels else f"对象: {v.obj1} vs {v.obj2}"
        action = (
            f"用 easyeda-cli 在 {lay_name or '对应层'} ({vx:.2f}, {vy:.2f})mm 处推开或局部重绕涉事走线/过孔"
            + (f"（涉事网络: {', '.join(near_nets[:2])}）" if near_nets else "")
        )
        if "Copper" in f"{v.obj1} {v.obj2}" or "Pour" in f"{v.obj1} {v.obj2}" or "TearDrop" in f"{v.obj1} {v.obj2}":
            action += "；若是铜皮/泪滴假间距，在保存前执行延迟沉降 rebuildAllCopperRegions()"

        fixes.append(
            ActionableFix(
                fix_id="",
                severity="P0_BLOCKER",
                category="DRC",
                target_designators=target_des,
                target_nets=near_nets[:4],
                layer=lay_name,
                location_mm=_round_pt((vx, vy)),
                measured=clr_txt,
                limit=f"DRC [{v.error_type}] = 0",
                root_cause=f"[{v.rule_name}/{v.error_type}] @ ({vx:.2f}, {vy:.2f})mm — {near_txt}",
                suggested_tool="easyeda-cli",
                suggested_action=action,
            )
        )

    if len(violations) > 25:
        top_types = ", ".join(f"{k}:{c}" for k, c in Counter(v.error_type for v in violations).most_common(4))
        fixes.append(
            ActionableFix(
                fix_id="",
                severity="P0_BLOCKER",
                category="DRC",
                measured=f"共 {len(violations)} 处原生 DRC（已展开前 25 处，类型分布：{top_types}）",
                limit="0 处 DRC",
                root_cause="仍有大量未展开 DRC 错误",
                suggested_tool="easyeda-cli",
                suggested_action="优先修复上述高频位置/铜皮重铺后，原地重跑 `zhibu-layout audit` 刷新剩余项",
            )
        )
    return fixes


def resolve_unrouted_fixes(
    unrouted_nets: list[UnroutedNetItem],
    raw_ratlines: list[dict[str, Any]],
    persisted_by_des: dict[str, dict[str, Any]],
    raw_lines: list[dict[str, Any]],
    raw_vias: list[dict[str, Any]],
    context: BoardContext,
) -> list[ActionableFix]:
    """Locate exact disconnected pad pairs and blocking components for every unrouted net."""
    if not unrouted_nets:
        return []

    lines_mm = _parsed_lines_mm(raw_lines)
    live_layout = legalized_from_live_board(context, persisted_components=list(persisted_by_des.values()))

    # Index explicit ratline endpoints if JLCEDA returned them
    rat_pts_by_net: dict[str, list[tuple[tuple[float, float], tuple[float, float]]]] = {}
    for rl in raw_ratlines or []:
        net_n = str(rl.get("net") or "")
        if not net_n:
            continue
        sx, sy, ex, ey = rl.get("startX"), rl.get("startY"), rl.get("endX"), rl.get("endY")
        if all(isinstance(v, (int, float)) for v in (sx, sy, ex, ey)):
            p1 = point_mil_to_mm(float(sx), float(sy))
            p2 = point_mil_to_mm(float(ex), float(ey))
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 0.05:
                rat_pts_by_net.setdefault(net_n, []).append((p1, p2))

    # Pre-index pads by net
    pads_by_net: dict[str, list[tuple[str, str, float, float, int]]] = {}
    for des, comp in persisted_by_des.items():
        for p in comp.get("pins") or []:
            net_n = str(p.get("net") or "")
            if not net_n:
                continue
            px, py = point_mil_to_mm(p.get("x", 0.0), p.get("y", 0.0))
            pads_by_net.setdefault(net_n, []).append((des, str(p.get("padNumber") or ""), px, py, int(p.get("layer", 1))))

    vias_by_net: dict[str, list[tuple[float, float]]] = {}
    for v in raw_vias or []:
        net_n = str(v.get("net") or "")
        if net_n:
            vias_by_net.setdefault(net_n, []).append(point_mil_to_mm(v.get("x", 0.0), v.get("y", 0.0)))

    def _find_blocking_comps(p1: tuple[float, float], p2: tuple[float, float], ignore_des: set[str]) -> list[str]:
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.2:
            return []
        corridor = LineString([p1, p2]).buffer(0.45)
        blockers: list[tuple[float, str]] = []
        mid_x, mid_y = (p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5
        for des, placed in live_layout.placements.items():
            if des in ignore_des:
                continue
            if corridor.intersects(placed.body_polygon):
                blockers.append((math.hypot(placed.x_mm - mid_x, placed.y_mm - mid_y), des))
        blockers.sort(key=lambda x: x[0])
        return [d for _, d in blockers[:3]]

    def _infer_disconnected_pair(net_name: str) -> tuple[str, tuple[float, float], str, tuple[float, float]] | None:
        pads = pads_by_net.get(net_name) or []
        if len(pads) < 2:
            return None
        # Build union-find over nodes: pads + trace endpoints + vias
        nodes: list[tuple[float, float]] = [(p[2], p[3]) for p in pads]
        n_pads = len(pads)
        net_segs = [s for s in lines_mm if s["net"] == net_name]
        seg_edges: list[tuple[int, int]] = []
        for s in net_segs:
            i1 = len(nodes)
            nodes.append(s["p1"])
            i2 = len(nodes)
            nodes.append(s["p2"])
            seg_edges.append((i1, i2))
        for vx, vy in vias_by_net.get(net_name) or []:
            nodes.append((vx, vy))

        parent = list(range(len(nodes)))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for i1, i2 in seg_edges:
            union(i1, i2)
        # Spatial snap within 0.35mm connects pads/vias/endpoints
        # (fast bucket grid so large GND nets never O(N^2) stall!)
        cell = 0.45
        buckets: dict[tuple[int, int], list[int]] = {}
        for idx, (nx, ny) in enumerate(nodes):
            gx, gy = int(math.floor(nx / cell)), int(math.floor(ny / cell))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for other in buckets.get((gx + dx, gy + dy), ()):
                        if math.hypot(nx - nodes[other][0], ny - nodes[other][1]) <= 0.35:
                            union(idx, other)
            buckets.setdefault((gx, gy), []).append(idx)

        best_pair: tuple[float, int, int] | None = None
        for i in range(n_pads):
            ri = find(i)
            for j in range(i + 1, n_pads):
                if ri == find(j):
                    continue
                d = math.hypot(pads[i][2] - pads[j][2], pads[i][3] - pads[j][3])
                if best_pair is None or d < best_pair[0]:
                    best_pair = (d, i, j)
        if best_pair is None:
            return None
        _, i, j = best_pair
        return (
            f"{pads[i][0]}.{pads[i][1]}",
            (pads[i][2], pads[i][3]),
            f"{pads[j][0]}.{pads[j][1]}",
            (pads[j][2], pads[j][3]),
        )

    fixes: list[ActionableFix] = []
    for item in unrouted_nets[:15]:
        net_n = item.net
        explicit = rat_pts_by_net.get(net_n)
        des_targets: list[str] = []
        seg_mm: tuple[tuple[float, float], tuple[float, float]] | None = None
        loc_mm: tuple[float, float] | None = None
        root_cause = f"网络 `{net_n}` 仍有 {item.unrouted_count} 条未布通飞线"
        action = f"用 easyeda-cli 原地为 `{net_n}` 补连走线或补打就近过孔"

        inferred = _infer_disconnected_pair(net_n)
        if explicit:
            p1, p2 = min(explicit, key=lambda ab: math.hypot(ab[1][0] - ab[0][0], ab[1][1] - ab[0][1]))
            # Match endpoints to nearest pads of this net
            pads = pads_by_net.get(net_n) or []
            lbl1 = min(pads, key=lambda p: math.hypot(p[2] - p1[0], p[3] - p1[1])) if pads else None
            lbl2 = min(pads, key=lambda p: math.hypot(p[2] - p2[0], p[3] - p2[1])) if pads else None
            d1_name = lbl1[0] if lbl1 and math.hypot(lbl1[2] - p1[0], lbl1[3] - p1[1]) <= 1.5 else ""
            d2_name = lbl2[0] if lbl2 and math.hypot(lbl2[2] - p2[0], lbl2[3] - p2[1]) <= 1.5 else ""
            pair_a = f"{lbl1[0]}.{lbl1[1]}" if d1_name and lbl1 else f"({p1[0]:.1f},{p1[1]:.1f})"
            pair_b = f"{lbl2[0]}.{lbl2[1]}" if d2_name and lbl2 else f"({p2[0]:.1f},{p2[1]:.1f})"
            ignore = {x for x in (d1_name, d2_name) if x}
            blockers = _find_blocking_comps(p1, p2, ignore)
            des_targets = [x for x in (d1_name, d2_name) if x] + blockers
            seg_mm = (_round_pt(p1), _round_pt(p2))
            loc_mm = _round_pt(((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5))
            dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            root_cause = f"`{net_n}` 断点 {pair_a} {_round_pt(p1)} <-> {pair_b} {_round_pt(p2)}（直线距 {dist:.2f}mm）"
            if blockers:
                root_cause += f"，通道阻挡器件: {', '.join(blockers)}"
                action = f"先用 easyeda-cli 微移挡路器件 {', '.join(blockers[:2])} 让出通道，再原地连通 `{net_n}`"
            elif net_n.upper() == "GND":
                action = f"用 easyeda-cli 在 {pair_a} {_round_pt(p1)} 旁补打就近 GND 过孔连接地平面并重铺铜"
            else:
                action = f"用 easyeda-cli 原地连通 {pair_a} {_round_pt(p1)} 到 {pair_b} {_round_pt(p2)}"
        elif inferred is not None:
            pair_a, p1, pair_b, p2 = inferred
            d1_name, d2_name = pair_a.split(".", 1)[0], pair_b.split(".", 1)[0]
            blockers = _find_blocking_comps(p1, p2, {d1_name, d2_name})
            des_targets = list(dict.fromkeys([d1_name, d2_name] + blockers))
            seg_mm = (_round_pt(p1), _round_pt(p2))
            loc_mm = _round_pt(((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5))
            dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            root_cause = f"`{net_n}` 断开焊盘对 {pair_a} {_round_pt(p1)} <-> {pair_b} {_round_pt(p2)}（直线距 {dist:.2f}mm）"
            if blockers:
                root_cause += f"，通道阻挡器件: {', '.join(blockers)}"
                action = f"用 easyeda-cli 微调挡路器件 {', '.join(blockers[:2])} 或在 {pair_a}/{pair_b} 间补线/补孔"
            elif net_n.upper() == "GND":
                action = f"用 easyeda-cli 在 {pair_a} {_round_pt(p1)} 旁打就近 GND 过孔并执行 rebuildAllCopperRegions()"
            else:
                action = f"用 easyeda-cli 原地布通 `{net_n}`：{pair_a} {_round_pt(p1)} -> {pair_b} {_round_pt(p2)}"

        fixes.append(
            ActionableFix(
                fix_id="",
                severity="P0_BLOCKER",
                category="UNROUTED",
                target_designators=des_targets,
                target_nets=[net_n],
                location_mm=loc_mm,
                segment_mm=seg_mm,
                measured=f"{item.unrouted_count} 条未布通飞线",
                limit="0 条未布通飞线",
                root_cause=root_cause,
                suggested_tool="easyeda-cli",
                suggested_action=action,
            )
        )
    return fixes


def resolve_power_ampacity_fixes(
    power_verifs: list[PowerNetVerification],
    raw_lines: list[dict[str, Any]],
    profile: EngineeringProfile,
) -> list[ActionableFix]:
    """Pinpoint the exact undersized long segments (> 1.5mm, ignoring short fine-pitch necks) on failing power rails."""
    lines_mm = _parsed_lines_mm(raw_lines)
    fixes: list[ActionableFix] = []
    for pv in power_verifs:
        if pv.ampacity_passed:
            continue
        w_ipc_outer = compute_ipc_trace_width_mm(
            pv.expected_current_a,
            copper_oz=profile.electrical.copper_thickness_oz,
            temp_rise_c=profile.electrical.temp_rise_c,
            is_internal=False,
        )
        w_ipc_inner = compute_ipc_trace_width_mm(
            pv.expected_current_a,
            copper_oz=profile.electrical.inner_copper_thickness_oz,
            temp_rise_c=profile.electrical.temp_rise_c,
            is_internal=True,
        )
        bad_segs: list[dict[str, Any]] = []
        for s in lines_mm:
            if s["net"] != pv.net_name:
                continue
            req = w_ipc_inner if s["layer"] >= 15 else w_ipc_outer
            if s["len_mm"] >= 1.5 and (s["width_mm"] + 0.025) < req:
                bad_segs.append({**s, "req_mm": req})
        bad_segs.sort(key=lambda x: (x["width_mm"], -x["len_mm"]))

        if bad_segs:
            worst = bad_segs[0]
            seg_mm = (_round_pt(worst["p1"]), _round_pt(worst["p2"]))
            loc = _round_pt(((worst["p1"][0] + worst["p2"][0]) * 0.5, (worst["p1"][1] + worst["p2"][1]) * 0.5))
            lay = layer_id_to_name(worst["layer"])
            fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="POWER_AMPACITY",
                    target_nets=[pv.net_name],
                    layer=lay,
                    location_mm=loc,
                    segment_mm=seg_mm,
                    measured=f"最细长段 {worst['width_mm']:.3f}mm（共 {len(bad_segs)} 段超 1.5mm 偏细；{pv.detail}）",
                    limit=f">= {worst['req_mm']:.3f}mm ({pv.expected_current_a:.2f}A @ {pv.copper_oz}oz/ΔT={pv.temp_rise_c:.0f}°C)",
                    root_cause=f"`{pv.net_name}` 主干在 {lay} 层 {seg_mm[0]}->{seg_mm[1]} 仅宽 {worst['width_mm']:.3f}mm，低于 IPC-2152 载流要求",
                    suggested_tool="easyeda-cli",
                    suggested_action=(
                        f"用 easyeda-cli 将 `{pv.net_name}` 在 {lay} 层 {seg_mm[0]}->{seg_mm[1]} 及同类细主干加粗至 >= {worst['req_mm']:.2f}mm，"
                        "或用局部电源铜皮覆盖大电流区"
                    ),
                )
            )
        else:
            fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="POWER_AMPACITY",
                    target_nets=[pv.net_name],
                    measured=pv.detail,
                    limit=f">= {pv.ipc_min_width_mm:.3f}mm ({pv.expected_current_a:.2f}A)",
                    root_cause=f"`{pv.net_name}` 未达到 IPC-2152 载流要求",
                    suggested_tool="easyeda-cli",
                    suggested_action=f"用 easyeda-cli 为 `{pv.net_name}` 加粗主干走线至 >= {pv.ipc_min_width_mm:.2f}mm 或铺设局部电源铜皮",
                )
            )
    return fixes


def resolve_ref_plane_audit(
    raw_lines: list[dict[str, Any]],
    raw_pours: list[dict[str, Any]],
    copper_layers: int,
    ground_nets: set[str],
) -> tuple[int | None, bool, list[ActionableFix]]:
    """Verify unbroken INNER_1 GND plane on 4L+ boards and warn if INNER_2 power plane is sliced by signal lines."""
    if copper_layers < 4:
        return (None, False, [])

    lines_mm = _parsed_lines_mm(raw_lines)
    inner1_non_gnd = [s for s in lines_mm if s["layer"] == 15 and s["net"].upper() not in ground_nets]
    fixes: list[ActionableFix] = []

    if inner1_non_gnd:
        by_net: dict[str, list[dict[str, Any]]] = {}
        for s in inner1_non_gnd:
            by_net.setdefault(s["net"] or "<UNNAMED>", []).append(s)
        for net_n, segs in sorted(by_net.items(), key=lambda kv: -len(kv[1]))[:5]:
            longest = max(segs, key=lambda s: s["len_mm"])
            seg_mm = (_round_pt(longest["p1"]), _round_pt(longest["p2"]))
            loc = _round_pt(((longest["p1"][0] + longest["p2"][0]) * 0.5, (longest["p1"][1] + longest["p2"][1]) * 0.5))
            fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="REF_PLANE",
                    target_nets=[net_n],
                    layer="INNER_1",
                    location_mm=loc,
                    segment_mm=seg_mm,
                    measured=f"INNER_1 上有 {len(segs)} 段 `{net_n}` 信号线（全层共 {len(inner1_non_gnd)} 段）",
                    limit="INNER_1 地参考平面 0 根非 GND 走线",
                    root_cause=f"`{net_n}` 占用 INNER_1 割裂顶层高速信号完整地参考平面",
                    suggested_tool="easyeda-cli",
                    suggested_action=f"用 easyeda-cli 将 `{net_n}` 在 INNER_1 {seg_mm[0]}->{seg_mm[1]} 改迁至 TOP/BOTTOM/INNER_2，恢复 INNER_1 完整地平面",
                )
            )

    # Check INNER_2 split-plane island risk on 4L boards
    inner2_power_pours = [
        str(pr.get("net") or "")
        for pr in raw_pours
        if int(pr.get("layer", 0)) == 16
        and str(pr.get("net") or "").strip()
        and str(pr.get("net") or "").upper() not in ground_nets
        and pr.get("hasPolygon", True) is not False
    ]
    inner2_split_risk = False
    if copper_layers == 4 and inner2_power_pours:
        p_set = set(inner2_power_pours)
        inner2_foreign_sigs = [
            s for s in lines_mm if s["layer"] == 16 and s["net"] not in p_set and s["net"].upper() not in ground_nets
        ]
        if len(inner2_foreign_sigs) >= 10:
            inner2_split_risk = True
            fixes.append(
                ActionableFix(
                    fix_id="",
                    severity="P1_ELECTRICAL",
                    category="REF_PLANE",
                    target_nets=sorted(p_set),
                    layer="INNER_2",
                    measured=f"INNER_2 铺电源层 {sorted(p_set)} 同时穿越 {len(inner2_foreign_sigs)} 段其它信号线",
                    limit="借道走线的 INNER_2 避免强铺单一电源面以防孤岛断网",
                    root_cause="INNER_2 同时承载电源内电层与大量借道信号线，极易将电源铜皮割碎成孤岛",
                    suggested_tool="easyeda-cli",
                    suggested_action="建议改为四层全铺 GND + 电源走宽主干/局部铜皮，消除 INNER_2 电源孤岛风险",
                )
            )

    return (len(inner1_non_gnd), inner2_split_risk, fixes)


def resolve_mounting_hole_fixes(
    persisted_by_des: dict[str, dict[str, Any]],
    context: BoardContext,
) -> list[ActionableFix]:
    """Identify any non-mounting component intruding into a mounting hole keepout circle."""
    ctx_by_des = {c.designator: c for c in context.components}
    fixes: list[ActionableFix] = []
    for h in context.board.mounting_holes:
        for des, comp_raw in sorted(persisted_by_des.items()):
            ctx_c = ctx_by_des.get(des)
            if ctx_c and ctx_c.category_hint == "MOUNTING":
                continue
            cx, cy = point_mil_to_mm(comp_raw.get("x", 0.0), comp_raw.get("y", 0.0))
            dist = math.hypot(cx - h.x_mm, cy - h.y_mm)
            if dist < h.keepout_radius_mm:
                fixes.append(
                    ActionableFix(
                        fix_id="",
                        severity="P0_BLOCKER",
                        category="MOUNTING_KEEPOUT",
                        target_designators=[des, h.id],
                        layer="BOTTOM" if int(comp_raw.get("layer", 1)) == 2 else "TOP",
                        location_mm=_round_pt((cx, cy)),
                        measured=f"中心距 {dist:.2f}mm",
                        limit=f">= {h.keepout_radius_mm:.2f}mm（螺帽禁布圆）",
                        root_cause=f"`{des}` ({cx:.2f}, {cy:.2f}) 侵入安装孔 `{h.id}` ({h.x_mm:.2f}, {h.y_mm:.2f}) 螺帽净空区",
                        suggested_tool="easyeda-cli",
                        suggested_action=f"用 easyeda-cli 将 `{des}` 远离安装孔 `{h.id}` 至少 {h.keepout_radius_mm - dist + 0.5:.1f}mm",
                    )
                )
    return fixes


def resolve_silkscreen_fixes(
    silk_issues: list[dict[str, Any]],
    project_ref: str,
) -> list[ActionableFix]:
    """Aggregate silkscreen collisions/upside-down/duplicate labels into one surgical, 1-shot fix card with top coordinates."""
    if not silk_issues:
        return []
    collisions = [x for x in silk_issues if x["issue"] == "COLLISION"]
    upside = [x for x in silk_issues if x["issue"] == "UPSIDE_DOWN"]
    duplicates = [x for x in silk_issues if x["issue"] == "DUPLICATE"]
    sample_des: list[str] = []
    sample_desc: list[str] = []
    for it in silk_issues[:8]:
        lbl = str(it.get("label") or "")
        if lbl and lbl not in sample_des:
            sample_des.append(lbl)
        pt = it.get("pos_mm") or (0.0, 0.0)
        sample_desc.append(f"{lbl}@({pt[0]:.1f},{pt[1]:.1f})[{it.get('detail')}]")

    first = silk_issues[0]
    cmd = f'zhibu-layout silkscreen --project "{project_ref}" --in-place'
    parts = [f"碰撞 {len(collisions)} 处", f"倒置 {len(upside)} 处"]
    if duplicates:
        parts.append(f"重复 {len(duplicates)} 处")
    return [
        ActionableFix(
            fix_id="",
            severity="P2_DFM",
            category="SILKSCREEN",
            target_designators=sample_des[:8],
            layer=str(first.get("layer") or "TOP_SILK"),
            location_mm=_round_pt(first["pos_mm"]) if first.get("pos_mm") else None,
            measured=f"{' / '.join(parts)}（示例：{'; '.join(sample_desc[:5])}）",
            limit="0 碰撞 / 0 倒置 / 0 重复",
            root_cause="丝印压焊盘/过孔/安装孔/互叠、旋转角倒置或功能标签重复，影响贴片检验与可读性",
            suggested_tool="zhibu-layout silkscreen",
            suggested_action=f"一键运行 `{cmd}` 自动重排全板丝印至 0 碰撞 / 0 倒置（不改动任何走线与器件位置）",
        )
    ]


def finalize_actionable_fixes(fixes: list[ActionableFix]) -> list[ActionableFix]:
    """Sort surgical fixes by severity & category priority and assign deterministic `FIX-01..N` IDs."""
    ordered = sorted(
        fixes,
        key=lambda f: (
            _SEVERITY_ORDER.get(f.severity, 9),
            _CATEGORY_ORDER.get(f.category, 99),
            ",".join(f.target_designators),
            ",".join(f.target_nets),
        ),
    )
    out: list[ActionableFix] = []
    for idx, f in enumerate(ordered, start=1):
        out.append(f.model_copy(update={"fix_id": f"FIX-{idx:02d}"}))
    return out
