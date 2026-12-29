"""Deterministic multi-side & multi-layer PCB placement legalizer (zero LLM coordinates).

Translates high-level `LayoutPlan` + `BoardContext` into collision-free, inside-board,
mounting-hole-safe, edge-locked, decoupling-snapped exact poses in mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import Point, Polygon, box

from src.parser.board_parser import parse_capacitance_farads
from src.schemas.board_context import BoardContext, ComponentInfo
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import BoardEdge, BoardRegion, BoardSide, DecouplingPairing, EdgeLock, LayoutPlan

REGION_ANCHORS_NORM: dict[BoardRegion, tuple[float, float]] = {
    "WEST": (0.20, 0.50),
    "EAST": (0.80, 0.50),
    "NORTH": (0.50, 0.78),
    "SOUTH": (0.50, 0.22),
    "NORTH_WEST": (0.25, 0.76),
    "NORTH_EAST": (0.75, 0.76),
    "SOUTH_WEST": (0.26, 0.24),
    "SOUTH_EAST": (0.74, 0.24),
    "CENTER": (0.50, 0.50),
}


@dataclass
class ComponentLocalFootprint:
    """Component body bounding box in its local unrotated anchor coordinate frame (mm)."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float
    pin_local_coords: dict[str, tuple[float, float]] = field(default_factory=dict)


@dataclass
class PlacedComponent:
    primitive_id: str
    designator: str
    layer: BoardSide
    x_mm: float
    y_mm: float
    rotation_deg: float
    mount_type: str
    body_polygon: Polygon
    pin_world_coords: dict[str, tuple[float, float]] = field(default_factory=dict)


@dataclass
class LegalizerDiagnostics:
    overlap_count: int = 0
    out_of_board_count: int = 0
    hole_violation_count: int = 0
    keepout_violation_count: int = 0
    decoupling_distances_mm: dict[str, float] = field(default_factory=dict)
    edge_lock_checks: dict[str, bool] = field(default_factory=dict)
    selected_candidate_index: int | None = None
    selected_hpwl_mm: float | None = None
    selected_crossings: int | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class LegalizedLayout:
    placements: dict[str, PlacedComponent]
    diagnostics: LegalizerDiagnostics
    board_outline_mm: list[tuple[float, float]]

    def to_writeback_list(self) -> list[dict[str, Any]]:
        return [
            {
                "primitive_id": p.primitive_id,
                "designator": p.designator,
                "layer": p.layer,
                "x_mm": round(p.x_mm, 4),
                "y_mm": round(p.y_mm, 4),
                "rotation_deg": round(p.rotation_deg % 360.0, 2),
            }
            for p in sorted(self.placements.values(), key=lambda x: x.designator)
        ]


def _rotate_pt(x: float, y: float, rot_deg: float) -> tuple[float, float]:
    rad = math.radians(rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return (x * ca - y * sa, x * sa + y * ca)


def _compute_local_footprint(comp: ComponentInfo) -> ComponentLocalFootprint:
    """Derive unrotated local body bounds relative to the component anchor."""
    inv_rot = -comp.current_pose.rotation_deg
    pin_local: dict[str, tuple[float, float]] = {}
    xs: list[float] = []
    ys: list[float] = []
    for p in comp.pins:
        lx, ly = _rotate_pt(p.rel_x_mm, p.rel_y_mm, inv_rot)
        pin_local[p.pad_number] = (lx, ly)
        xs.append(lx)
        ys.append(ly)

    if comp.body_bounds_local_mm is not None:
        bminx, bminy, bmaxx, bmaxy = comp.body_bounds_local_mm
        if xs and ys:
            bminx = min(bminx, min(xs) - 0.3)
            bminy = min(bminy, min(ys) - 0.3)
            bmaxx = max(bmaxx, max(xs) + 0.3)
            bmaxy = max(bmaxy, max(ys) + 0.3)
        return ComponentLocalFootprint(
            min_x=round(bminx, 4),
            min_y=round(bminy, 4),
            max_x=round(bmaxx, 4),
            max_y=round(bmaxy, 4),
            pin_local_coords=pin_local,
        )

    hw = comp.body_size_mm.width / 2.0
    hh = comp.body_size_mm.height / 2.0
    if xs and ys:
        # Center around pin centroid to preserve asymmetric connector anchor offsets!
        cx = (min(xs) + max(xs)) / 2.0
        cy = (min(ys) + max(ys)) / 2.0
        span_x = max(max(xs) - min(xs) + 0.6, comp.body_size_mm.width)
        span_y = max(max(ys) - min(ys) + 0.6, comp.body_size_mm.height)
        return ComponentLocalFootprint(
            min_x=cx - span_x / 2.0,
            min_y=cy - span_y / 2.0,
            max_x=cx + span_x / 2.0,
            max_y=cy + span_y / 2.0,
            pin_local_coords=pin_local,
        )
    return ComponentLocalFootprint(min_x=-hw, min_y=-hh, max_x=hw, max_y=hh, pin_local_coords=pin_local)


def _transformed_body_poly(
    local_fp: ComponentLocalFootprint,
    x_mm: float,
    y_mm: float,
    rot_deg: float,
) -> Polygon:
    corners = [
        (local_fp.min_x, local_fp.min_y),
        (local_fp.max_x, local_fp.min_y),
        (local_fp.max_x, local_fp.max_y),
        (local_fp.min_x, local_fp.max_y),
    ]
    world_pts = []
    for cx, cy in corners:
        rx, ry = _rotate_pt(cx, cy, rot_deg)
        world_pts.append((x_mm + rx, y_mm + ry))
    return Polygon(world_pts)


def _transformed_pins(
    local_fp: ComponentLocalFootprint,
    x_mm: float,
    y_mm: float,
    rot_deg: float,
) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for pnum, (lx, ly) in local_fp.pin_local_coords.items():
        rx, ry = _rotate_pt(lx, ly, rot_deg)
        out[pnum] = (round(x_mm + rx, 4), round(y_mm + ry, 4))
    return out


def _is_through_hole_component(comp: ComponentInfo) -> bool:
    return comp.mount_type in {"THT", "MIXED"}


def _is_overhanging_receptacle(comp: ComponentInfo) -> bool:
    """Return True for edge-mounted receptacles (USB-A, Type-C, HDMI, RJ45, SD, Audio Jack)
    whose mechanical shroud/bezel is designed to protrude past the PCB outline while all copper
    pads stay safely inside the board. Excludes pin headers (XH2.54/HDR), screw terminals, and switches.
    """
    if comp.category_hint != "INTERFACE_CONN":
        return False
    text = f"{comp.name} {comp.footprint}".upper()
    if any(k in text for k in ("XH2.54", "XH-", "PH2.0", "HDR", "HEADER", "PIN", "DB301", "KF301", "TERMINAL", "SCREW", "JST", "SWD")):
        return False
    return any(
        k in text
        for k in ("USB", "TYPE-C", "TYPEC", "USBC", "HDMI", "RJ45", "MICROSD", "TF-", "SD_CARD", "AUDIO", "JACK", "DC-005")
    )


def _pad_bounds_world(
    comp: ComponentInfo,
    fp: ComponentLocalFootprint,
    x_mm: float,
    y_mm: float,
    rot_deg: float,
) -> tuple[float, float, float, float] | None:
    """Exact world-space bounding box of a component's copper pads (used to keep pads inside board during overhang)."""
    pins_w = _transformed_pins(fp, x_mm, y_mm, rot_deg)
    if not pins_w:
        return None
    xs: list[float] = []
    ys: list[float] = []
    for p in comp.pins:
        pt = pins_w.get(p.pad_number)
        if not pt:
            continue
        r = max(p.pad_width_mm or 0.6, p.pad_height_mm or 0.6) * 0.5
        xs.extend([pt[0] - r, pt[0] + r])
        ys.extend([pt[1] - r, pt[1] + r])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


class DeterministicLegalizer:
    """Geometry-verified deterministic legalizer supporting 1/2-side assembly, N-layer boards,
    screw-head keepouts, edge-connector long-axis alignment, pin-facing rotation, ordered chains,
    and grid-snapped tidy placement."""

    def __init__(
        self,
        *,
        profile: EngineeringProfile | None = None,
        courtyard_gap_mm: float | None = None,
        edge_margin_mm: float | None = None,
        flush_edge_inset_mm: float | None = None,
        hole_extra_margin_mm: float | None = None,
    ) -> None:
        self.profile = profile or EngineeringProfile()
        mech = self.profile.mechanical
        self.courtyard_gap_mm = mech.courtyard_gap_mm if courtyard_gap_mm is None else courtyard_gap_mm
        self.edge_margin_mm = mech.edge_component_margin_mm if edge_margin_mm is None else edge_margin_mm
        self.flush_edge_inset_mm = mech.flush_edge_inset_mm if flush_edge_inset_mm is None else flush_edge_inset_mm
        self.hole_extra_margin_mm = (
            mech.screw_head_extra_margin_mm if hole_extra_margin_mm is None else hole_extra_margin_mm
        )
        self.screw_head_scale = mech.screw_head_diameter_scale
        self.placement_grid_mm = mech.placement_grid_mm

    def _snap(self, v: float) -> float:
        g = self.placement_grid_mm
        if g <= 0:
            return round(v, 4)
        return round(round(v / g) * g, 4)

    def _score_full_layout(
        self,
        layout: LegalizedLayout,
        context: BoardContext,
        plan: LayoutPlan,
    ) -> tuple[int, int, float, float, int]:
        """Deterministic physical quality score: hard legality first, then weighted HPWL + crossings + decoupling."""
        d = layout.diagnostics
        hard_violations = (
            d.overlap_count + d.out_of_board_count + d.hole_violation_count + d.keepout_violation_count
        )
        failed_edges = sum(1 for ok in d.edge_lock_checks.values() if not ok)

        net_type_map = {n.name: n.net_type for n in context.nets}
        comp_map = {c.designator: c for c in context.components if c.category_hint != "MOUNTING"}
        power_plan_nets = {p.net_name for p in plan.power_delivery_plan}

        net_pts: dict[str, list[tuple[float, float]]] = {}
        for des, pl in layout.placements.items():
            comp = comp_map.get(des)
            if not comp:
                continue
            for pin in comp.pins:
                if not pin.net:
                    continue
                if net_type_map.get(pin.net) == "GROUND" or pin.net.upper() == "GND":
                    continue
                pt = pl.pin_world_coords.get(pin.pad_number, (pl.x_mm, pl.y_mm))
                net_pts.setdefault(pin.net, []).append(pt)

        weighted_hpwl = 0.0
        raw_hpwl = 0.0
        star_segments: list[tuple[str, float, float, float, float]] = []
        for nname, pts in net_pts.items():
            if len(pts) < 2:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            hpwl = (max(xs) - min(xs)) + (max(ys) - min(ys))
            raw_hpwl += hpwl
            ntype = net_type_map.get(nname, "SIGNAL")
            w = {"DIFF": 4.0, "CLOCK": 3.5, "ANALOG": 2.5, "POWER": 2.0, "SIGNAL": 1.2}.get(ntype, 1.0)
            if nname in power_plan_nets:
                w = max(w, 2.4)
            weighted_hpwl += w * hpwl
            # Build simple MST-like nearest chain segments for crossing count
            if len(pts) <= 6:
                x0, y0 = pts[0]
                for x1, y1 in pts[1:]:
                    if abs(x1 - x0) + abs(y1 - y0) > 1.5:
                        star_segments.append((nname, x0, y0, x1, y1))

        def _ccw(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
            return (cx - ax) * (by - ay) - (cy - ay) * (bx - ax)

        crossings = 0
        n_seg = min(len(star_segments), 80)
        for i in range(n_seg):
            n1, ax, ay, bx_, by_ = star_segments[i]
            for j in range(i + 1, n_seg):
                n2, cx, cy, dx, dy = star_segments[j]
                if n1 == n2:
                    continue
                if max(ax, bx_) < min(cx, dx) or max(cx, dx) < min(ax, bx_):
                    continue
                if max(ay, by_) < min(cy, dy) or max(cy, dy) < min(ay, by_):
                    continue
                d1 = _ccw(ax, ay, bx_, by_, cx, cy)
                d2 = _ccw(ax, ay, bx_, by_, dx, dy)
                d3 = _ccw(cx, cy, dx, dy, ax, ay)
                d4 = _ccw(cx, cy, dx, dy, bx_, by_)
                if (d1 * d2 < -1e-6) and (d3 * d4 < -1e-6):
                    crossings += 1

        # Decoupling excess penalty
        dec_excess = 0.0
        dp_limit = {f"{dp.target_ic_designator}:{dp.capacitor_designator}": dp.max_distance_mm for dp in plan.decoupling_pairings}
        for key, dist in d.decoupling_distances_mm.items():
            lim = dp_limit.get(key, 4.5)
            if dist > lim:
                dec_excess += dist - lim

        score = round(weighted_hpwl + 2.5 * crossings + 12.0 * dec_excess, 3)
        return (hard_violations, failed_edges, score, round(raw_hpwl, 3), crossings)

    def legalize(self, context: BoardContext, plan: LayoutPlan) -> LegalizedLayout:
        """Multi-start deterministic placement optimizer: evaluates clean deterministic seeds & core-IC
        orientations, picking the zero-overlap layout with shortest weighted HPWL & fewest crossings."""
        non_mount = [c for c in context.components if c.category_hint != "MOUNTING"]
        candidates_cfg: list[tuple[float | None, float, str]] = [
            (None, 0.72, "area"),
        ]
        if len(non_mount) >= 3:
            candidates_cfg.extend(
                [
                    (None, 0.45, "connectivity"),
                    (0.0, 0.60, "connectivity"),
                    (90.0, 0.60, "connectivity"),
                    (180.0, 0.60, "connectivity"),
                    (270.0, 0.60, "connectivity"),
                ]
            )

        best_layout: LegalizedLayout | None = None
        best_rank: tuple[int, int, float] | None = None
        best_meta: tuple[int, float, int] = (0, 0.0, 0)

        for idx, (core_rot, z_blend, rem_ord) in enumerate(candidates_cfg):
            cand = self._legalize_single(
                context,
                plan,
                primary_ic_rot_override=core_rot,
                zone_blend=z_blend,
                remaining_order=rem_ord,
            )
            hv, fe, score, raw_hpwl, crossings = self._score_full_layout(cand, context, plan)
            rank = (hv, fe, score)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_layout = cand
                best_meta = (idx, raw_hpwl, crossings)

        assert best_layout is not None
        best_layout.diagnostics.selected_candidate_index = best_meta[0]
        best_layout.diagnostics.selected_hpwl_mm = best_meta[1]
        best_layout.diagnostics.selected_crossings = best_meta[2]
        return best_layout

    def _legalize_single(
        self,
        context: BoardContext,
        plan: LayoutPlan,
        *,
        primary_ic_rot_override: float | None = None,
        zone_blend: float = 0.72,
        remaining_order: str = "area",
    ) -> LegalizedLayout:
        board_poly = Polygon(context.board.outline_polygon_mm)
        if not board_poly.is_valid:
            board_poly = board_poly.buffer(0)
        bx = context.board.bbox_mm
        board_center = ((bx.min_x + bx.max_x) / 2.0, (bx.min_y + bx.max_y) / 2.0)

        safe_poly_normal = board_poly.buffer(-self.edge_margin_mm)
        if safe_poly_normal.is_empty:
            safe_poly_normal = board_poly.buffer(-0.2)
        safe_poly_edge = board_poly.buffer(-self.flush_edge_inset_mm)
        if safe_poly_edge.is_empty:
            safe_poly_edge = board_poly

        # Global obstacles: screw-head mechanical keepouts + all-layer keepouts (with float AABB pre-filter)
        hole_obstacles: list[Polygon] = [
            Point(h.x_mm, h.y_mm).buffer(
                max(h.keepout_radius_mm, h.drill_diameter_mm * 0.5 * self.screw_head_scale)
                + self.hole_extra_margin_mm
            )
            for h in context.board.mounting_holes
        ]
        hole_obstacles_aabb: list[tuple[float, float, float, float, Polygon]] = [
            (*hob.bounds, hob) for hob in hole_obstacles
        ]
        keepout_by_side: dict[BoardSide, list[Polygon]] = {"TOP": [], "BOTTOM": []}
        for kr in context.board.keepout_regions:
            kpoly = Polygon(kr.polygon_mm)
            if not kpoly.is_valid:
                kpoly = kpoly.buffer(0)
            lyr_u = kr.layer.upper()
            if lyr_u in {"1", "TOP"}:
                keepout_by_side["TOP"].append(kpoly)
            elif lyr_u in {"2", "BOTTOM"}:
                keepout_by_side["BOTTOM"].append(kpoly)
            else:
                keepout_by_side["TOP"].append(kpoly)
                keepout_by_side["BOTTOM"].append(kpoly)

        comp_map = {c.designator: c for c in context.components if c.category_hint != "MOUNTING"}
        local_fps = {d: _compute_local_footprint(c) for d, c in comp_map.items()}
        net_type_map = {n.name: n.net_type for n in context.nets}

        # Map component -> zone, role & preferred side
        comp_zone_region: dict[str, BoardRegion] = {}
        comp_zone_side: dict[str, str] = {}
        comp_zone_role: dict[str, str] = {}
        for z in plan.zones:
            for d in z.designators:
                comp_zone_region[d] = z.board_region
                comp_zone_side[d] = z.preferred_side
                comp_zone_role[d] = z.role

        override_side: dict[str, BoardSide] = {
            ov.designator: ov.side for ov in plan.assembly_policy.side_overrides
        }
        primary_side: BoardSide = plan.assembly_policy.primary_side
        secondary_side: BoardSide = "BOTTOM" if primary_side == "TOP" else "TOP"
        allow_double_side = plan.assembly_policy.placement_mode == "DOUBLE_SIDE_ALLOWED"

        def preferred_sides_for(des: str, forced_side: str | None = None) -> list[BoardSide]:
            # Through-hole parts stay on primary side (TOP) unless explicitly overridden
            if _is_through_hole_component(comp_map[des]) and forced_side is None and des not in override_side:
                return [primary_side]
            if forced_side in {"TOP", "BOTTOM"}:
                s: BoardSide = forced_side  # type: ignore[assignment]
                return [s, ("BOTTOM" if s == "TOP" else "TOP")] if allow_double_side else [s]
            if des in override_side:
                s = override_side[des]
                return [s, ("BOTTOM" if s == "TOP" else "TOP")] if allow_double_side else [s]
            if plan.assembly_policy.placement_mode == "TOP_ONLY":
                return ["TOP"]
            if plan.assembly_policy.placement_mode == "BOTTOM_ONLY":
                return ["BOTTOM"]
            zside = comp_zone_side.get(des, "AUTO")
            if zside in {"TOP", "BOTTOM"}:
                s = zside  # type: ignore[assignment]
                return [s, ("BOTTOM" if s == "TOP" else "TOP")] if allow_double_side else [s]
            return [primary_side, secondary_side] if allow_double_side else [primary_side]

        # Track placed footprints separately per side with float AABB bounds; THT occupies BOTH sides!
        placed: dict[str, PlacedComponent] = {}
        occupied_buffered: dict[BoardSide, list[tuple[str, float, float, float, float, Polygon]]] = {
            "TOP": [],
            "BOTTOM": [],
        }
        placed_pins_by_net: dict[str, list[tuple[str, float, float]]] = {}
        diagnostics = LegalizerDiagnostics()

        safe_edge_bounds = safe_poly_edge.bounds
        safe_norm_bounds = safe_poly_normal.bounds
        # Fast exact-rectangle flag: when board outline is a rectangle (99% of PCBs), float bounds == exact covers()!
        safe_edge_is_rect = abs(safe_poly_edge.area - ((safe_edge_bounds[2] - safe_edge_bounds[0]) * (safe_edge_bounds[3] - safe_edge_bounds[1]))) < 1e-2
        safe_norm_is_rect = abs(safe_poly_normal.area - ((safe_norm_bounds[2] - safe_norm_bounds[0]) * (safe_norm_bounds[3] - safe_norm_bounds[1]))) < 1e-2

        # Precompute same-layer fanout moats for fine-pitch high-pin-count ICs & 24P Type-C connectors
        # so adjacent SMD passives never choke 0.40-0.50mm escape channels while opposite-layer
        # BACKSIDE_UNDER_IC decoupling caps remain completely unrestricted!
        fanout_moat_by_des: dict[str, float] = {}
        for d_key, c_obj in comp_map.items():
            smd_pitches_c = [
                p.min_adj_pitch_mm
                for p in c_obj.pins
                if not p.is_through_hole and p.min_adj_pitch_mm is not None and p.min_adj_pitch_mm > 0.1
            ]
            if not smd_pitches_c:
                continue
            min_p_c = min(smd_pitches_c)
            if not _is_through_hole_component(c_obj):
                if len(c_obj.pins) >= 48 and min_p_c <= 0.45:
                    fanout_moat_by_des[d_key] = 2.25
                elif len(c_obj.pins) >= 18 and min_p_c <= 0.55:
                    fanout_moat_by_des[d_key] = 1.45
                elif len(c_obj.pins) >= 10 and min_p_c <= 0.55:
                    fanout_moat_by_des[d_key] = 0.90
            elif len(c_obj.pins) >= 20 and min_p_c <= 0.55:
                fanout_moat_by_des[d_key] = 0.90

        # Precompute rotated local (min_x, min_y, max_x, max_y) for 0/90/180/270 so inner loop allocates ZERO Polygons!
        rot_bounds_cache: dict[tuple[str, int], tuple[float, float, float, float]] = {}
        for d_key, lfp in local_fps.items():
            for r_int in (0, 90, 180, 270):
                if r_int == 0:
                    rb = (lfp.min_x, lfp.min_y, lfp.max_x, lfp.max_y)
                elif r_int == 90:
                    rb = (-lfp.max_y, lfp.min_x, -lfp.min_y, lfp.max_x)
                elif r_int == 180:
                    rb = (-lfp.max_x, -lfp.max_y, -lfp.min_x, -lfp.min_y)
                else:  # 270
                    rb = (lfp.min_y, -lfp.max_x, lfp.max_y, -lfp.min_x)
                rot_bounds_cache[(d_key, r_int)] = rb

        # Exact-circle hole list for zero-Polygon circle-vs-AABB intersection!
        hole_circles: list[tuple[float, float, float]] = [
            (
                h.x_mm,
                h.y_mm,
                max(h.keepout_radius_mm, h.drill_diameter_mm * 0.5 * self.screw_head_scale) + self.hole_extra_margin_mm,
            )
            for h in context.board.mounting_holes
        ]

        def is_feasible(
            des: str,
            x_mm: float,
            y_mm: float,
            rot_deg: float,
            side: BoardSide,
            *,
            allow_flush_edge: bool = False,
            overhang_edge: BoardEdge | None = None,
            gap_override: float | None = None,
            need_poly: bool = False,
        ) -> tuple[bool, Polygon | None]:
            rot_i = int(round(rot_deg)) % 360
            rb = rot_bounds_cache.get((des, rot_i))
            if rb is not None:
                pminx = x_mm + rb[0]
                pminy = y_mm + rb[1]
                pmaxx = x_mm + rb[2]
                pmaxy = y_mm + rb[3]
                poly: Polygon | None = None
            else:
                poly = _transformed_body_poly(local_fps[des], x_mm, y_mm, rot_deg)
                pminx, pminy, pmaxx, pmaxy = poly.bounds

            if overhang_edge is not None:
                # Mechanical edge overhang: bezel may protrude past `overhang_edge`,
                # while ALL other 3 sides stay inside board AND 100% of copper pads stay >= 0.45mm inside!
                cminx, cminy, cmaxx, cmaxy = safe_edge_bounds
                if overhang_edge != "WEST" and pminx < cminx - 1e-6:
                    return False, None
                if overhang_edge != "EAST" and pmaxx > cmaxx + 1e-6:
                    return False, None
                if overhang_edge != "SOUTH" and pminy < cminy - 1e-6:
                    return False, None
                if overhang_edge != "NORTH" and pmaxy > cmaxy + 1e-6:
                    return False, None
                pb = _pad_bounds_world(comp_map[des], local_fps[des], x_mm, y_mm, rot_deg)
                if pb is not None:
                    pad_margin = 0.45
                    if (
                        pb[0] < bx.min_x + pad_margin
                        or pb[2] > bx.max_x - pad_margin
                        or pb[1] < bx.min_y + pad_margin
                        or pb[3] > bx.max_y - pad_margin
                    ):
                        return False, None
            else:
                cminx, cminy, cmaxx, cmaxy = safe_edge_bounds if allow_flush_edge else safe_norm_bounds
                if pminx < cminx - 1e-6 or pmaxx > cmaxx + 1e-6 or pminy < cminy - 1e-6 or pmaxy > cmaxy + 1e-6:
                    return False, None
                is_rect_container = safe_edge_is_rect if allow_flush_edge else safe_norm_is_rect
                if not is_rect_container or rb is None:
                    if poly is None:
                        poly = box(pminx, pminy, pmaxx, pmaxy)
                    container = safe_poly_edge if allow_flush_edge else safe_poly_normal
                    if not container.covers(poly):
                        return False, None

            # Exact AABB-vs-circle mounting hole keepout check (0 allocations!)
            for hx, hy, hr in hole_circles:
                clx = pminx if hx < pminx else (pmaxx if hx > pmaxx else hx)
                cly = pminy if hy < pminy else (pmaxy if hy > pmaxy else hy)
                dx = hx - clx
                dy = hy - cly
                if dx * dx + dy * dy <= hr * hr:
                    return False, None

            check_sides: list[BoardSide] = ["TOP", "BOTTOM"] if _is_through_hole_component(comp_map[des]) else [side]
            gap = self.courtyard_gap_mm if gap_override is None else gap_override
            half_gap = gap * 0.5
            self_moat = fanout_moat_by_des.get(des, 0.0)
            for s in check_sides:
                eff_pad = half_gap + (self_moat if s == side else 0.0)
                bminx, bminy, bmaxx, bmaxy = pminx - eff_pad, pminy - eff_pad, pmaxx + eff_pad, pmaxy + eff_pad
                if keepout_by_side[s]:
                    if poly is None:
                        poly = box(pminx, pminy, pmaxx, pmaxy)
                    for ko in keepout_by_side[s]:
                        if poly.intersects(ko):
                            return False, None
                for other_des, ominx, ominy, omaxx, omaxy, _other_buf in occupied_buffered[s]:
                    if other_des == des:
                        continue
                    # For axis-aligned 90°-rotated footprints, AABB overlap with buffered bounds IS exact!
                    if bmaxx > ominx and bminx < omaxx and bmaxy > ominy and bminy < omaxy:
                        return False, None
            if need_poly and poly is None:
                poly = box(pminx, pminy, pmaxx, pmaxy)
            return True, poly

        def commit_placement(
            des: str,
            x_mm: float,
            y_mm: float,
            rot_deg: float,
            side: BoardSide,
            poly: Polygon | None = None,
        ) -> None:
            c = comp_map[des]
            if poly is None:
                poly = _transformed_body_poly(local_fps[des], x_mm, y_mm, rot_deg)
            pins_w = _transformed_pins(local_fps[des], x_mm, y_mm, rot_deg)
            placed[des] = PlacedComponent(
                primitive_id=c.primitive_id,
                designator=des,
                layer=side,
                x_mm=round(x_mm, 4),
                y_mm=round(y_mm, 4),
                rotation_deg=round(rot_deg % 360.0, 2),
                mount_type=c.mount_type,
                body_polygon=poly,
                pin_world_coords=pins_w,
            )
            moat_val = fanout_moat_by_des.get(des, 0.0)
            buf_base = poly.buffer(self.courtyard_gap_mm * 0.5)
            entry_base = (des, *buf_base.bounds, buf_base)
            if moat_val > 0.0:
                buf_moat = poly.buffer(self.courtyard_gap_mm * 0.5 + moat_val)
                entry_moat = (des, *buf_moat.bounds, buf_moat)
            else:
                entry_moat = entry_base
            if _is_through_hole_component(c):
                occupied_buffered["TOP"].append(entry_moat if side == "TOP" else entry_base)
                occupied_buffered["BOTTOM"].append(entry_moat if side == "BOTTOM" else entry_base)
            else:
                occupied_buffered[side].append(entry_moat)
            for pin in c.pins:
                if pin.net:
                    px, py = pins_w.get(pin.pad_number, (x_mm, y_mm))
                    placed_pins_by_net.setdefault(pin.net, []).append((des, px, py))

        def score_hpwl(des: str, x_mm: float, y_mm: float, rot_deg: float) -> float:
            """O(1)-indexed weighted Manhattan wirelength to already-placed net neighbors."""
            c = comp_map[des]
            cand_pins = _transformed_pins(local_fps[des], x_mm, y_mm, rot_deg)
            total = 0.0
            for pin in c.pins:
                if not pin.net:
                    continue
                nbrs = placed_pins_by_net.get(pin.net)
                if not nbrs:
                    continue
                ntype = net_type_map.get(pin.net, "SIGNAL")
                weight = {"DIFF": 4.0, "CLOCK": 3.5, "POWER": 1.6, "ANALOG": 2.5, "SIGNAL": 1.5, "GROUND": 0.15}.get(
                    ntype, 1.0
                )
                px, py = cand_pins.get(pin.pad_number, (x_mm, y_mm))
                for other_des, ox, oy in nbrs:
                    if other_des != des:
                        total += weight * (abs(px - ox) + abs(py - oy))
            return total

        def spiral_place(
            des: str,
            target_x: float,
            target_y: float,
            sides: list[BoardSide],
            rotations: list[float] | None = None,
            *,
            step_mm: float = 0.75,
            max_radius_mm: float | None = None,
            pin_target: tuple[str, float, float] | None = None,
            ic_center_for_polarity: tuple[float, float] | None = None,
            extra_gap_mm: float = 0.0,
        ) -> bool:
            """Deterministic expanding-ring search picking minimum-cost, grid-snapped, pin-facing pose."""
            rots = rotations or [0.0, 90.0, 180.0, 270.0]
            max_r = max_radius_mm if max_radius_mm is not None else math.hypot(bx.width, bx.height)
            is_thermal_sensitive = (
                comp_map[des].category_hint == "CRYSTAL" or comp_zone_role.get(des) in {"CLOCK", "ANALOG_SENSOR"}
            )
            power_ic_pts = [
                (p.x_mm, p.y_mm)
                for od, p in placed.items()
                if comp_map[od].category_hint == "POWER_IC"
            ]

            for gap_scale in (1.0, 0.60, 0.20):
                gap_val = (self.courtyard_gap_mm + extra_gap_mm) * gap_scale
                for side in sides:
                    best: tuple[float, float, float, float, Polygon] | None = None
                    radii = [0.0]
                    r = step_mm
                    while r <= max_r:
                        radii.append(r)
                        r += step_mm

                    seen_pts: set[tuple[float, float]] = set()
                    for rad in radii:
                        if best is not None and rad > (math.hypot(best[1] - target_x, best[2] - target_y) + 2.2):
                            break
                        n_angles = 1 if rad == 0.0 else max(8, int(round(2.0 * math.pi * rad / max(step_mm, 0.5))))
                        for k in range(n_angles):
                            ang = (2.0 * math.pi * k) / n_angles
                            cx = self._snap(target_x + rad * math.cos(ang))
                            cy = self._snap(target_y + rad * math.sin(ang))
                            if (cx, cy) in seen_pts:
                                continue
                            seen_pts.add((cx, cy))
                            if not (bx.min_x <= cx <= bx.max_x and bx.min_y <= cy <= bx.max_y):
                                continue
                            for rot in rots:
                                ok, poly = is_feasible(des, cx, cy, rot, side, gap_override=gap_val)
                                if not ok:
                                    continue
                                dist_cost = math.hypot(cx - target_x, cy - target_y) * 2.2
                                wire_cost = score_hpwl(des, cx, cy, rot) * 0.32
                                pin_cost = 0.0
                                if pin_target is not None:
                                    net_name, tx, ty = pin_target
                                    cand_pins = _transformed_pins(local_fps[des], cx, cy, rot)
                                    c_pins = [
                                        cand_pins[p.pad_number]
                                        for p in comp_map[des].pins
                                        if p.net == net_name and p.pad_number in cand_pins
                                    ]
                                    if c_pins:
                                        pin_cost = min(math.hypot(px - tx, py - ty) for px, py in c_pins) * 6.5
                                    # Polarity bonus: GND pin oriented outward from IC center for clean return via!
                                    if ic_center_for_polarity is not None and c_pins:
                                        g_pins = [
                                            cand_pins[p.pad_number]
                                            for p in comp_map[des].pins
                                            if p.net and p.net.upper() == "GND" and p.pad_number in cand_pins
                                        ]
                                        if g_pins:
                                            icx, icy = ic_center_for_polarity
                                            d_pwr = math.hypot(c_pins[0][0] - icx, c_pins[0][1] - icy)
                                            d_gnd = math.hypot(g_pins[0][0] - icx, g_pins[0][1] - icy)
                                            if d_gnd < d_pwr:
                                                pin_cost += 1.6

                                thermal_cost = 0.0
                                if is_thermal_sensitive and power_ic_pts:
                                    min_pwr_d = min(math.hypot(cx - px, cy - py) for px, py in power_ic_pts)
                                    if min_pwr_d < 8.5:
                                        thermal_cost = (8.5 - min_pwr_d) * 1.4

                                total_cost = dist_cost + wire_cost + pin_cost + thermal_cost
                                if best is None or total_cost < best[0]:
                                    best = (total_cost, cx, cy, rot, poly)
                        if best is not None and rad >= 1.5:
                            break
                    if best is not None:
                        _, fx, fy, frot, fpoly = best
                        commit_placement(des, fx, fy, frot, side, fpoly)
                        return True
            return False

        # ---------------- STAGE 1: Edge-locked connectors & buttons ----------------
        overhanging_edge_locks: dict[str, BoardEdge] = {}
        locks_by_edge: dict[BoardEdge, list[EdgeLock]] = {"WEST": [], "EAST": [], "NORTH": [], "SOUTH": []}
        for el in plan.edge_locks:
            if el.designator in comp_map:
                locks_by_edge[el.edge].append(el)

        for edge, locks in locks_by_edge.items():
            locks.sort(key=lambda x: x.order_along_edge)
            n = len(locks)
            for idx, el in enumerate(locks):
                des = el.designator
                c = comp_map[des]
                fp = local_fps[des]
                sides = preferred_sides_for(des, el.side if el.side != "AUTO" else None)
                allow_overhang = bool(el.flush_to_edge and _is_overhanging_receptacle(c))

                # Choose rotation so long axis strictly runs parallel to the locked edge
                # (prevents 1x4P pin headers from flipping sideways on EAST/WEST edges!)
                raw_w = fp.max_x - fp.min_x
                raw_h = fp.max_y - fp.min_y
                is_elongated = max(raw_w, raw_h) / max(min(raw_w, raw_h), 0.1) >= 1.25
                if edge in {"WEST", "EAST"}:
                    parallel_rots = [90.0, 270.0] if raw_w > raw_h else [0.0, 180.0]
                else:
                    parallel_rots = [0.0, 180.0] if raw_w >= raw_h else [90.0, 270.0]
                non_parallel_rots = [r for r in (0.0, 90.0, 180.0, 270.0) if r not in parallel_rots]
                cand_rots = parallel_rots + non_parallel_rots

                # Respect zone region hint for single edge locks (e.g. NORTH_WEST -> frac 0.28 on NORTH edge)
                if n == 1:
                    z_reg = comp_zone_region.get(des)
                    if edge in {"NORTH", "SOUTH"} and z_reg in {"NORTH_WEST", "SOUTH_WEST", "WEST"}:
                        frac = 0.28
                    elif edge in {"NORTH", "SOUTH"} and z_reg in {"NORTH_EAST", "SOUTH_EAST", "EAST"}:
                        frac = 0.72
                    elif edge in {"WEST", "EAST"} and z_reg in {"NORTH_WEST", "NORTH_EAST", "NORTH"}:
                        frac = 0.72
                    elif edge in {"WEST", "EAST"} and z_reg in {"SOUTH_WEST", "SOUTH_EAST", "SOUTH"}:
                        frac = 0.28
                    else:
                        frac = 0.5
                else:
                    # Spread 3+ edge connectors across [0.21, 0.79] (vs bunched [0.24, 0.76]) to open inter-port corridors
                    span_lo = 0.21 if n >= 3 else 0.24
                    span_w = 1.0 - 2.0 * span_lo
                    frac = span_lo + span_w * (idx / (n - 1))

                placed_ok = False
                for side in sides:
                    best_edge_pose: tuple[float, float, float, float, Polygon, bool] | None = None
                    for rot in cand_rots:
                        probe = _transformed_body_poly(fp, 0.0, 0.0, rot)
                        pminx, pminy, pmaxx, pmaxy = probe.bounds
                        inset = self.flush_edge_inset_mm + 0.35 if el.flush_to_edge else self.edge_margin_mm + 0.5

                        # Compute realistic mechanical overhang distance for USB-A / Type-C / HDMI / RJ45 / SD:
                        # push bezel outward past board edge while keeping outer copper/shield pads >= 0.75 mm inside!
                        overhang_mm = 0.0
                        if allow_overhang:
                            pb0 = _pad_bounds_world(c, fp, 0.0, 0.0, rot)
                            if pb0 is not None:
                                pad_inset_target = 0.85
                                if edge == "WEST":
                                    max_protrusion = max(0.0, (pb0[0] - pminx) - pad_inset_target)
                                elif edge == "EAST":
                                    max_protrusion = max(0.0, (pmaxx - pb0[2]) - pad_inset_target)
                                elif edge == "SOUTH":
                                    max_protrusion = max(0.0, (pb0[1] - pminy) - pad_inset_target)
                                else:
                                    max_protrusion = max(0.0, (pmaxy - pb0[3]) - pad_inset_target)
                                if max_protrusion >= 0.30:
                                    # USB-A shroud naturally overhangs ~3-7mm; Type-C bezel overhangs ~0.8-1.4mm
                                    overhang_mm = round(min(max_protrusion, 7.2), 3)

                        # Compute anchor coordinate flush (or realistically overhanging) to requested edge
                        for shift in (0.0, 1.0, -1.0, 2.0, -2.0, 3.5, -3.5, 5.0, -5.0, 7.0, -7.0):
                            if edge == "WEST":
                                ax = (bx.min_x - overhang_mm - pminx) if overhang_mm > 0 else (bx.min_x + inset - pminx)
                                ay = bx.min_y + bx.height * frac + shift
                            elif edge == "EAST":
                                ax = (bx.max_x + overhang_mm - pmaxx) if overhang_mm > 0 else (bx.max_x - inset - pmaxx)
                                ay = bx.min_y + bx.height * frac + shift
                            elif edge == "SOUTH":
                                ax = bx.min_x + bx.width * frac + shift
                                ay = (bx.min_y - overhang_mm - pminy) if overhang_mm > 0 else (bx.min_y + inset - pminy)
                            else:  # NORTH
                                ax = bx.min_x + bx.width * frac + shift
                                ay = (bx.max_y + overhang_mm - pmaxy) if overhang_mm > 0 else (bx.max_y - inset - pmaxy)

                            ok, poly = is_feasible(
                                des,
                                ax,
                                ay,
                                rot,
                                side,
                                allow_flush_edge=el.flush_to_edge,
                                overhang_edge=(edge if overhang_mm > 0 else None),
                            )
                            if not ok:
                                continue
                            # Prefer orientation whose SMD/signal pins face inward and shell/shroud faces outward
                            pins_w = _transformed_pins(fp, ax, ay, rot)
                            smd_sig_pts = [
                                pins_w[p.pad_number]
                                for p in c.pins
                                if not p.is_through_hole and p.net and net_type_map.get(p.net) != "GROUND" and p.pad_number in pins_w
                            ]
                            sig_pts = smd_sig_pts or [
                                pins_w[p.pad_number]
                                for p in c.pins
                                if p.net and net_type_map.get(p.net) != "GROUND" and p.pad_number in pins_w
                            ]
                            inward_dist = (
                                sum(math.hypot(px - board_center[0], py - board_center[1]) for px, py in sig_pts)
                                / len(sig_pts)
                                if sig_pts
                                else 0.0
                            )
                            orient_penalty = (25.0 if is_elongated else 3.0) if rot not in parallel_rots else 0.0
                            body_cx = (fp.min_x + fp.max_x) * 0.5
                            body_cy = (fp.min_y + fp.max_y) * 0.5
                            asym_bonus = 0.0
                            if math.hypot(body_cx, body_cy) >= 1.2:
                                rbx, rby = _rotate_pt(body_cx, body_cy, rot)
                                edge_normal = {"WEST": (-1.0, 0.0), "EAST": (1.0, 0.0), "SOUTH": (0.0, -1.0), "NORTH": (0.0, 1.0)}[edge]
                                outward_dot = rbx * edge_normal[0] + rby * edge_normal[1]
                                asym_bonus = -outward_dot * 4.5
                                if outward_dot > 1.0 and not is_elongated:
                                    orient_penalty = 0.0
                            overhang_bonus = -overhang_mm * 1.8 if overhang_mm > 0 else 0.0
                            cost = abs(shift) * 1.5 + inward_dist * 0.4 + orient_penalty + asym_bonus + overhang_bonus
                            if best_edge_pose is None or cost < best_edge_pose[0]:
                                best_edge_pose = (cost, ax, ay, rot, poly, overhang_mm > 0)
                            if abs(shift) < 1e-6:
                                break
                    if best_edge_pose is not None:
                        _, fx, fy, frot, fpoly, used_oh = best_edge_pose
                        commit_placement(des, fx, fy, frot, side, fpoly)
                        if used_oh:
                            overhanging_edge_locks[des] = edge
                        diagnostics.edge_lock_checks[des] = True
                        placed_ok = True
                        break
                if not placed_ok:
                    diagnostics.edge_lock_checks[des] = False
                    diagnostics.warnings.append(f"Edge lock fallback to interior search for {des} on {edge}.")

        # ---------------- STAGE 2: Major Core ICs -> Crystal Island -> Minor ICs ----------------
        core_ics = [
            c
            for c in comp_map.values()
            if c.designator not in placed
            and (c.category_hint in {"MCU", "POWER_IC"} or (c.designator.upper().startswith("U") and len(c.pins) >= 4))
        ]
        # Place largest / highest-pin-count ICs first
        core_ics.sort(key=lambda c: (-len(c.pins), -(c.body_size_mm.width * c.body_size_mm.height), c.designator))

        def _place_core_ic(ic_idx: int, ic: ComponentInfo) -> None:
            des = ic.designator
            region = comp_zone_region.get(des, "CENTER")
            nx, ny = REGION_ANCHORS_NORM.get(region, (0.5, 0.5))
            tx = bx.min_x + bx.width * nx
            ty = bx.min_y + bx.height * ny

            # Blend slightly toward already-placed connected edge connectors (e.g. USB-C -> CH340C)
            nbr_pts: list[tuple[float, float, float]] = []
            ic_nets = {p.net for p in ic.pins if p.net and net_type_map.get(p.net) != "GROUND"}
            for other_des, opl in placed.items():
                shared = ic_nets & {p.net for p in comp_map[other_des].pins if p.net}
                if shared:
                    w = 2.5 if any(net_type_map.get(n) == "DIFF" for n in shared) else 1.0
                    nbr_pts.append((opl.x_mm, opl.y_mm, w))
            if nbr_pts:
                wsum = sum(w for _, _, w in nbr_pts)
                mx = sum(x * w for x, _, w in nbr_pts) / wsum
                my = sum(y * w for _, y, w in nbr_pts) / wsum
                if region == "CENTER" and len(ic.pins) >= 32 and len(nbr_pts) >= 3:
                    # Keep central high-pin-count Hub/MCU centered inside the TRUE open interior corridor:
                    # only let NORTH/SOUTH connectors whose X-span actually overlaps the IC's X band constrain Y
                    # (so an off-axis NORTH_WEST connector like J6 never crushes U1 down onto SOUTH USB-A ports!).
                    west_max_x = max(
                        (
                            placed[el.designator].body_polygon.bounds[2]
                            for el in plan.edge_locks
                            if el.edge == "WEST" and el.designator in placed
                        ),
                        default=bx.min_x,
                    )
                    east_min_x = min(
                        (
                            placed[el.designator].body_polygon.bounds[0]
                            for el in plan.edge_locks
                            if el.edge == "EAST" and el.designator in placed
                        ),
                        default=bx.max_x,
                    )
                    open_cx = (west_max_x + east_min_x) * 0.5
                    x_band_lo = open_cx - 12.0
                    x_band_hi = open_cx + 12.0
                    south_max_y = max(
                        (
                            placed[el.designator].body_polygon.bounds[3]
                            for el in plan.edge_locks
                            if el.edge == "SOUTH"
                            and el.designator in placed
                            and placed[el.designator].body_polygon.bounds[2] >= x_band_lo
                            and placed[el.designator].body_polygon.bounds[0] <= x_band_hi
                        ),
                        default=bx.min_y,
                    )
                    north_min_y = min(
                        (
                            placed[el.designator].body_polygon.bounds[1]
                            for el in plan.edge_locks
                            if el.edge == "NORTH"
                            and el.designator in placed
                            and placed[el.designator].body_polygon.bounds[2] >= x_band_lo
                            and placed[el.designator].body_polygon.bounds[0] <= x_band_hi
                        ),
                        default=bx.max_y,
                    )
                    open_cy = (south_max_y + north_min_y) * 0.5
                    tx = open_cx * 0.72 + mx * 0.28
                    ty = max(open_cy, (south_max_y + bx.max_y) * 0.5 - 1.0)
                else:
                    # Low-speed POWER/MISC minor ICs in outer corner zones (NORTH_WEST/NORTH_EAST/etc.)
                    # should strongly honor their wide-open zone anchors instead of getting dragged into central
                    # high-speed differential corridors!
                    ic_has_diff = any(net_type_map.get(n) == "DIFF" for n in ic_nets)
                    eff_blend = zone_blend
                    if not ic_has_diff and region in {"NORTH_WEST", "NORTH_EAST", "NORTH", "SOUTH_WEST", "SOUTH_EAST"}:
                        eff_blend = max(zone_blend, 0.74)
                    tx = tx * eff_blend + mx * (1.0 - eff_blend)
                    ty = ty * eff_blend + my * (1.0 - eff_blend)

            ic_rots = [primary_ic_rot_override] if (ic_idx == 0 and primary_ic_rot_override is not None) else None
            ok = spiral_place(des, tx, ty, preferred_sides_for(des), rotations=ic_rots, step_mm=0.75)
            if not ok and ic_rots is not None:
                ok = spiral_place(des, tx, ty, preferred_sides_for(des), step_mm=0.75)
            if not ok:
                diagnostics.warnings.append(f"Failed to legalize core IC {des}.")

        # High-priority core ICs FIRST: MCU/Hub & high-speed diff-carrying muxes (e.g. U1, U2, U8);
        # low-speed CC/power-switch ICs (e.g. U3, U9, U4..U7, U10) wait until AFTER high-speed corridors are claimed!
        def _ic_carries_diff(c_ic: ComponentInfo) -> bool:
            return any(p.net and net_type_map.get(p.net) == "DIFF" for p in c_ic.pins)

        major_ics = [
            ic for ic in core_ics
            if len(ic.pins) >= 16 or ic.category_hint == "MCU" or _ic_carries_diff(ic)
        ]
        minor_ics = [ic for ic in core_ics if ic not in major_ics]
        for ic_idx, ic in enumerate(major_ics):
            _place_core_ic(ic_idx, ic)

        # Place CRYSTAL proximity groups (and auto-detected crystals if omitted by a weaker Agent!)
        # right beside their anchor MCU/Hub clock pins BEFORE small power switches steal XTAL space!
        xtal_pg_covered: set[str] = set()
        for pg in plan.proximity_groups:
            if pg.anchor_designator not in placed:
                continue
            has_xtal = any(d in comp_map and comp_map[d].category_hint == "CRYSTAL" for d in pg.member_designators)
            if not has_xtal:
                continue
            anc = placed[pg.anchor_designator]
            anc_comp = comp_map[pg.anchor_designator]
            clk_pts = [
                anc.pin_world_coords[p.pad_number]
                for p in anc_comp.pins
                if p.net and net_type_map.get(p.net) == "CLOCK" and p.pad_number in anc.pin_world_coords
            ]
            ax = sum(p[0] for p in clk_pts) / len(clk_pts) if clk_pts else anc.x_mm
            ay = sum(p[1] for p in clk_pts) / len(clk_pts) if clk_pts else anc.y_mm
            members_ordered = sorted(
                pg.member_designators,
                key=lambda d: (0 if (d in comp_map and comp_map[d].category_hint == "CRYSTAL") else 1, d),
            )
            placed_crystal_des: str | None = None
            for mem in members_ordered:
                if mem not in comp_map or mem in placed:
                    continue
                xtal_pg_covered.add(mem)
                sides = [anc.layer] if pg.same_side_required else preferred_sides_for(mem)
                if comp_map[mem].category_hint == "CRYSTAL":
                    spiral_place(mem, ax, ay, sides, step_mm=0.5, max_radius_mm=max(pg.max_radius_mm * 2.5, 12.0), extra_gap_mm=0.45)
                    if mem in placed:
                        placed_crystal_des = mem
                else:
                    tx_c, ty_c = ax, ay
                    pin_tgt_c: tuple[str, float, float] | None = None
                    pol_c: tuple[float, float] | None = (anc.x_mm, anc.y_mm)
                    if placed_crystal_des and placed_crystal_des in placed:
                        xp = placed[placed_crystal_des]
                        xc = comp_map[placed_crystal_des]
                        mem_nets = {p.net for p in comp_map[mem].pins if p.net and p.net.upper() != "GND"}
                        shared_pts = [
                            (p.net, xp.pin_world_coords[p.pad_number])
                            for p in xc.pins
                            if p.net in mem_nets and p.pad_number in xp.pin_world_coords
                        ]
                        if shared_pts:
                            snet, (sx, sy) = shared_pts[0]
                            out_x = sx - anc.x_mm
                            out_y = sy - anc.y_mm
                            nrm = math.hypot(out_x, out_y) or 1.0
                            tx_c = sx + (out_x / nrm) * 1.4
                            ty_c = sy + (out_y / nrm) * 1.4
                            pin_tgt_c = (snet, sx, sy)
                            pol_c = (xp.x_mm, xp.y_mm)
                    spiral_place(
                        mem, tx_c, ty_c, sides, step_mm=0.5,
                        max_radius_mm=max(pg.max_radius_mm * 2.5, 12.0),
                        pin_target=pin_tgt_c, ic_center_for_polarity=pol_c, extra_gap_mm=0.25,
                    )

        # Auto-enrichment safety net: snap any unplaced CRYSTAL directly to its connected MCU/Hub clock pins!
        for x_comp in [c for c in comp_map.values() if c.category_hint == "CRYSTAL" and c.designator not in placed]:
            x_nets = {p.net for p in x_comp.pins if p.net and net_type_map.get(p.net) != "GROUND"}
            anc_ic = next(
                (
                    od for od in placed
                    if comp_map[od].category_hint in {"MCU", "OTHER"}
                    and any(p.net in x_nets for p in comp_map[od].pins)
                ),
                None,
            )
            if anc_ic is not None:
                anc = placed[anc_ic]
                c_pts = [
                    anc.pin_world_coords[p.pad_number]
                    for p in comp_map[anc_ic].pins
                    if p.net in x_nets and p.pad_number in anc.pin_world_coords
                ]
                ax = sum(p[0] for p in c_pts) / len(c_pts) if c_pts else anc.x_mm
                ay = sum(p[1] for p in c_pts) / len(c_pts) if c_pts else anc.y_mm
                spiral_place(x_comp.designator, ax, ay, [anc.layer], step_mm=0.5, max_radius_mm=12.0, extra_gap_mm=0.45)

        # Auto-detect differential-pair series AC-coupling / termination twin passives (e.g. C1/C2, C27/C28, C44/C45)
        # BEFORE placing high-speed chains & minor ICs so critical high-speed corridors claim prime straight lanes FIRST!
        diff_twin_map: dict[str, str] = {}
        two_pin_series_by_net: dict[str, list[str]] = {}
        for d_c, c_obj in comp_map.items():
            if len(c_obj.pins) != 2 or _is_through_hole_component(c_obj):
                continue
            p_nets = [p.net for p in c_obj.pins if p.net]
            if len(p_nets) != 2 or any(net_type_map.get(pn) == "GROUND" for pn in p_nets):
                continue
            for pn in p_nets:
                two_pin_series_by_net.setdefault(pn, []).append(d_c)
        for dp in context.design_rules.diff_pairs:
            p_cands = two_pin_series_by_net.get(dp.pos_net, [])
            n_cands = two_pin_series_by_net.get(dp.neg_net, [])
            if len(p_cands) == 1 and len(n_cands) == 1 and p_cands[0] != n_cands[0]:
                a_des, b_des = p_cands[0], n_cands[0]
                if a_des not in diff_twin_map and b_des not in diff_twin_map:
                    diff_twin_map[a_des] = b_des
                    diff_twin_map[b_des] = a_des

        def snap_diff_twin_if_present(placed_des: str) -> None:
            twin = diff_twin_map.get(placed_des)
            if not twin or twin in placed or twin not in comp_map or placed_des not in placed:
                return
            pl = placed[placed_des]
            fp_t = local_fps[twin]
            rot = pl.rotation_deg % 360.0
            p0 = _transformed_body_poly(fp_t, 0.0, 0.0, rot).bounds
            bw_t, bh_t = p0[2] - p0[0], p0[3] - p0[1]
            if bw_t >= bh_t:
                perp_dirs = [(0.0, 1.0), (0.0, -1.0)]
                base_pitch = max(bh_t + self.courtyard_gap_mm + 0.15, 1.15)
            else:
                perp_dirs = [(1.0, 0.0), (-1.0, 0.0)]
                base_pitch = max(bw_t + self.courtyard_gap_mm + 0.15, 1.15)
            for scale in (1.0, 1.25, 1.6, 2.1):
                for dx_u, dy_u in perp_dirs:
                    cx = round(pl.x_mm + dx_u * base_pitch * scale, 3)
                    cy = round(pl.y_mm + dy_u * base_pitch * scale, 3)
                    ok_t, poly_t = is_feasible(twin, cx, cy, rot, pl.layer)
                    if ok_t:
                        commit_placement(twin, cx, cy, rot, pl.layer, poly_t)
                        return
            spiral_place(
                twin,
                pl.x_mm,
                pl.y_mm,
                [pl.layer],
                rotations=[rot, (rot + 180.0) % 360.0],
                step_mm=0.4,
                max_radius_mm=4.5,
            )

        decoupling_cap_set = {dp.capacitor_designator for dp in plan.decoupling_pairings}

        def _place_ordered_chain(chain: Any) -> None:
            valid_seq = [d for d in chain.designators if d in comp_map]
            if len(valid_seq) < 2:
                return
            for idx, des in enumerate(valid_seq):
                if des in placed or des in decoupling_cap_set:
                    continue
                prev_pt = next(((placed[d].x_mm, placed[d].y_mm) for d in reversed(valid_seq[:idx]) if d in placed), None)
                next_pt = next(((placed[d].x_mm, placed[d].y_mm) for d in valid_seq[idx + 1 :] if d in placed), None)
                if prev_pt and next_pt:
                    prev_idx = max(i for i in range(idx) if valid_seq[i] in placed)
                    next_idx = min(i for i in range(idx + 1, len(valid_seq)) if valid_seq[i] in placed)
                    t = (idx - prev_idx) / max(1, next_idx - prev_idx)
                    tx = prev_pt[0] + t * (next_pt[0] - prev_pt[0])
                    ty = prev_pt[1] + t * (next_pt[1] - prev_pt[1])
                elif prev_pt:
                    tx, ty = prev_pt[0] * 0.8 + board_center[0] * 0.2, prev_pt[1] * 0.8 + board_center[1] * 0.2
                elif next_pt:
                    tx, ty = next_pt[0] * 0.8 + board_center[0] * 0.2, next_pt[1] * 0.8 + board_center[1] * 0.2
                else:
                    nx, ny = REGION_ANCHORS_NORM.get(comp_zone_region.get(des, "WEST"), (0.25, 0.5))
                    tx, ty = bx.min_x + bx.width * nx, bx.min_y + bx.height * ny
                spiral_place(des, tx, ty, preferred_sides_for(des), step_mm=0.5)
                snap_diff_twin_if_present(des)

        # Claim HIGH_SPEED differential chains FIRST (before low-speed power switches / CC ICs!)
        for chain in plan.ordered_chains:
            if chain.kind == "HIGH_SPEED":
                _place_ordered_chain(chain)

        for m_offset, ic in enumerate(minor_ics):
            _place_core_ic(len(major_ics) + m_offset, ic)

        # Auto-enrichment safety net (R-PROT-001): ensure port ESD/TVS diodes sharing signal/VBUS nets
        # with an edge-locked connector are placed right beside their connector BEFORE remaining passives!
        edge_conn_set = {el.designator for el in plan.edge_locks if el.designator in placed}
        prot_comps = [
            c for c in comp_map.values()
            if c.category_hint == "PROTECTION" and c.designator not in placed
        ]
        chain_members = {d for ch in plan.ordered_chains for d in ch.designators}
        for prot in prot_comps:
            if prot.designator in chain_members:
                continue
            p_nets = {p.net for p in prot.pins if p.net and net_type_map.get(p.net) != "GROUND"}
            best_conn: str | None = None
            best_overlap = 0
            for c_des in edge_conn_set:
                c_nets = {p.net for p in comp_map[c_des].pins if p.net and net_type_map.get(p.net) != "GROUND"}
                ov = len(p_nets & c_nets)
                if ov > best_overlap:
                    best_overlap = ov
                    best_conn = c_des
            if best_conn is not None and best_overlap >= 1:
                cp = placed[best_conn]
                tx_p = cp.x_mm * 0.78 + board_center[0] * 0.22
                ty_p = cp.y_mm * 0.78 + board_center[1] * 0.22
                spiral_place(prot.designator, tx_p, ty_p, preferred_sides_for(prot.designator), step_mm=0.5, max_radius_mm=14.0)

        # ---------------- STAGE 2.5: Remaining ordered chains (POWER_ENTRY, etc.) ----------------
        for chain in plan.ordered_chains:
            if chain.kind != "HIGH_SPEED":
                _place_ordered_chain(chain)

        # ---------------- STAGE 3: Decoupling pairings (Small-Before-Large Ordering + Auto-Enrichment) ----------------
        # Rule R-DEC-001: enforce "电源来路 -> 大电容 -> 小瓷片电容 -> IC 电源脚" across ALL LLM capabilities!
        effective_pairings: list[DecouplingPairing] = list(plan.decoupling_pairings)
        paired_caps = {dp.capacitor_designator for dp in effective_pairings}
        # Respect explicit proximity groups / ordered chains (e.g. Buck output cap C5 beside L1, 100uF port bulk cap C25 beside J2)
        explicitly_grouped_caps = {
            d for pg in plan.proximity_groups for d in pg.member_designators
        } | {
            d for ch in plan.ordered_chains for d in ch.designators
        }
        # Auto-discover any truly omitted decoupling capacitor from a lighter/weaker Agent
        for cap_c in comp_map.values():
            if (
                cap_c.category_hint != "DECOUPLING_CAP"
                or cap_c.designator in paired_caps
                or cap_c.designator in explicitly_grouped_caps
                or cap_c.designator in placed
            ):
                continue
            cap_pwr_nets = [p.net for p in cap_c.pins if p.net and net_type_map.get(p.net) == "POWER"]
            if not cap_pwr_nets:
                continue
            pnet = cap_pwr_nets[0]
            # Pick most relevant placed IC sharing this power net (prefer same zone if available)
            cap_zone = comp_zone_region.get(cap_c.designator)
            cand_ics = [
                od for od in placed
                if (comp_map[od].category_hint in {"MCU", "POWER_IC"} or (od.upper().startswith("U") and len(comp_map[od].pins) >= 4))
                and any(p.net == pnet for p in comp_map[od].pins)
            ]
            if not cand_ics:
                continue
            cand_ics.sort(
                key=lambda od: (
                    0 if comp_zone_region.get(od) == cap_zone else 1,
                    -len(comp_map[od].pins),
                    od,
                )
            )
            tgt_ic = cand_ics[0]
            cap_f = parse_capacitance_farads(f"{cap_c.value or ''} {cap_c.name}")
            is_small_hf = cap_f is not None and cap_f <= 1.0e-6
            pref_s = (
                "BACKSIDE_UNDER_IC"
                if (allow_double_side and is_small_hf and len(comp_map[tgt_ic].pins) >= 16 and not _is_through_hole_component(comp_map[tgt_ic]))
                else "NEAREST_PIN"
            )
            effective_pairings.append(
                DecouplingPairing(
                    capacitor_designator=cap_c.designator,
                    target_ic_designator=tgt_ic,
                    target_power_net=pnet,
                    target_pin_numbers=[],
                    preferred_side=pref_s,  # type: ignore[arg-type]
                    max_distance_mm=3.5 if is_small_hf else 5.5,
                    priority="P0" if is_small_hf else "P1",
                )
            )
            paired_caps.add(cap_c.designator)

        def _cap_sort_farads(cap_des: str) -> float:
            c_obj = comp_map.get(cap_des)
            if c_obj is None:
                return 1.0e-5
            val = parse_capacitance_farads(f"{c_obj.value or ''} {c_obj.name}")
            # Unknown capacitance sorts after typical 100nF ceramic caps so verified HF caps always win closest pin slot
            return val if val is not None else 5.0e-7

        pairings_sorted = sorted(
            effective_pairings,
            key=lambda d: (
                {"P0": 0, "P1": 1, "P2": 2}.get(d.priority, 2),
                _cap_sort_farads(d.capacitor_designator),
                d.max_distance_mm,
                d.capacitor_designator,
            ),
        )
        # Track smallest already-placed cap distance per (IC, power_net) so bulk caps stay strictly outside HF ceramic caps!
        placed_small_cap_on_rail: dict[tuple[str, str], float] = {}
        for dp in pairings_sorted:
            cap_des = dp.capacitor_designator
            ic_des = dp.target_ic_designator
            if cap_des not in comp_map or cap_des in placed or ic_des not in placed:
                continue

            ic_placed = placed[ic_des]
            ic_comp = comp_map[ic_des]
            cap_farads = _cap_sort_farads(cap_des)
            # Locate exact world coordinates of target power pin(s)
            target_pin_pts: list[tuple[float, float]] = []
            for pnum in dp.target_pin_numbers:
                if pnum in ic_placed.pin_world_coords:
                    target_pin_pts.append(ic_placed.pin_world_coords[pnum])
            if not target_pin_pts:
                for p in ic_comp.pins:
                    if p.net == dp.target_power_net and p.pad_number in ic_placed.pin_world_coords:
                        target_pin_pts.append(ic_placed.pin_world_coords[p.pad_number])

            if target_pin_pts:
                px, py = target_pin_pts[0]
                if len(target_pin_pts) > 1:
                    already_paired_same_ic = sum(
                        1 for k in diagnostics.decoupling_distances_mm if k.startswith(f"{ic_des}:")
                    )
                    px, py = target_pin_pts[already_paired_same_ic % len(target_pin_pts)]
            else:
                px, py = ic_placed.x_mm, ic_placed.y_mm

            # Enforce small-before-large physical ring order on the same (IC, power_net):
            # if a bulk cap (>= 4.7uF) shares the rail with an already-placed HF ceramic cap (<= 1uF),
            # nudge bulk cap outward from the IC pin so flow is strictly Bulk -> Small HF Cap -> IC Pin!
            tgt_x, tgt_y = px, py
            rail_key = (ic_des, dp.target_power_net)
            if cap_farads >= 4.5e-6 and rail_key in placed_small_cap_on_rail:
                ox = px - ic_placed.x_mm
                oy = py - ic_placed.y_mm
                nrm = math.hypot(ox, oy)
                if nrm < 0.1:
                    ox, oy, nrm = (board_center[0] - px), (board_center[1] - py), max(math.hypot(board_center[0] - px, board_center[1] - py), 1.0)
                offset_mm = max(2.2, placed_small_cap_on_rail[rail_key] + 1.6)
                tgt_x = px + (ox / nrm) * offset_mm
                tgt_y = py + (oy / nrm) * offset_mm

            # Support true double-sided backside placement directly beneath SMD IC power pin!
            back_side: BoardSide = "BOTTOM" if ic_placed.layer == "TOP" else "TOP"
            cap_is_smd = not _is_through_hole_component(comp_map[cap_des])
            if (
                dp.preferred_side == "BACKSIDE_UNDER_IC"
                and allow_double_side
                and not _is_through_hole_component(ic_comp)
                and cap_is_smd
            ):
                ok = spiral_place(
                    cap_des,
                    tgt_x,
                    tgt_y,
                    [back_side, ic_placed.layer],
                    step_mm=0.5,
                    max_radius_mm=max(dp.max_distance_mm * 3.0, 12.0),
                    pin_target=(dp.target_power_net, tgt_x, tgt_y),
                    ic_center_for_polarity=(ic_placed.x_mm, ic_placed.y_mm),
                )
            elif (
                allow_double_side
                and cap_is_smd
                and cap_des not in override_side
                and not _is_through_hole_component(ic_comp)
            ):
                # Prefer same side ONLY if a genuinely close spot exists (<= max_distance_mm + 0.5mm);
                # otherwise flip to opposite side directly behind the IC pin before ever letting a bypass cap drift 6-8mm away!
                tight_r = max(dp.max_distance_mm + 0.5, 4.0)
                ok = spiral_place(
                    cap_des,
                    tgt_x,
                    tgt_y,
                    [ic_placed.layer],
                    step_mm=0.5,
                    max_radius_mm=tight_r,
                    pin_target=(dp.target_power_net, tgt_x, tgt_y),
                    ic_center_for_polarity=(ic_placed.x_mm, ic_placed.y_mm),
                )
                if not ok:
                    ok = spiral_place(
                        cap_des,
                        tgt_x,
                        tgt_y,
                        [back_side],
                        step_mm=0.5,
                        max_radius_mm=tight_r,
                        pin_target=(dp.target_power_net, tgt_x, tgt_y),
                        ic_center_for_polarity=(ic_placed.x_mm, ic_placed.y_mm),
                    )
                if not ok:
                    ok = spiral_place(
                        cap_des,
                        tgt_x,
                        tgt_y,
                        preferred_sides_for(cap_des),
                        step_mm=0.5,
                        max_radius_mm=max(dp.max_distance_mm * 3.0, 12.0),
                        pin_target=(dp.target_power_net, tgt_x, tgt_y),
                        ic_center_for_polarity=(ic_placed.x_mm, ic_placed.y_mm),
                    )
            else:
                sides = preferred_sides_for(cap_des)
                ok = spiral_place(
                    cap_des,
                    tgt_x,
                    tgt_y,
                    sides,
                    step_mm=0.5,
                    max_radius_mm=max(dp.max_distance_mm * 3.0, 12.0),
                    pin_target=(dp.target_power_net, tgt_x, tgt_y),
                    ic_center_for_polarity=(ic_placed.x_mm, ic_placed.y_mm),
                )
            if ok and cap_des in placed:
                cap_p = placed[cap_des]
                cap_pwr_pts = [
                    cap_p.pin_world_coords[p.pad_number]
                    for p in comp_map[cap_des].pins
                    if p.net == dp.target_power_net and p.pad_number in cap_p.pin_world_coords
                ]
                if cap_pwr_pts and target_pin_pts:
                    dist = min(
                        math.hypot(cx - tx, cy - ty)
                        for cx, cy in cap_pwr_pts
                        for tx, ty in target_pin_pts
                    )
                else:
                    dist = math.hypot(cap_p.x_mm - px, cap_p.y_mm - py)
                diagnostics.decoupling_distances_mm[f"{ic_des}:{cap_des}"] = round(dist, 3)
                if cap_farads <= 1.0e-6:
                    prev_min = placed_small_cap_on_rail.get(rail_key)
                    placed_small_cap_on_rail[rail_key] = dist if prev_min is None else min(prev_min, dist)

        # Proximity groups (e.g., crystal + load caps around MCU clock pins)
        for pg in plan.proximity_groups:
            if pg.anchor_designator not in placed:
                continue
            anc = placed[pg.anchor_designator]
            anc_comp = comp_map[pg.anchor_designator]
            clk_pts = [
                anc.pin_world_coords[p.pad_number]
                for p in anc_comp.pins
                if p.net and net_type_map.get(p.net) == "CLOCK" and p.pad_number in anc.pin_world_coords
            ]
            ax = sum(p[0] for p in clk_pts) / len(clk_pts) if clk_pts else anc.x_mm
            ay = sum(p[1] for p in clk_pts) / len(clk_pts) if clk_pts else anc.y_mm

            # Place CRYSTAL first, then snap load capacitors directly to the crystal's matching clock pin
            # with GND oriented OUTWARD toward open ground copper & crystal via fence!
            members_ordered = sorted(
                pg.member_designators,
                key=lambda d: (0 if (d in comp_map and comp_map[d].category_hint == "CRYSTAL") else 1, d),
            )
            placed_crystal_des: str | None = None
            for mem in members_ordered:
                if mem not in comp_map or mem in placed:
                    continue
                sides = [anc.layer] if pg.same_side_required else preferred_sides_for(mem)
                if comp_map[mem].category_hint == "CRYSTAL":
                    spiral_place(
                        mem,
                        ax,
                        ay,
                        sides,
                        step_mm=0.5,
                        max_radius_mm=max(pg.max_radius_mm * 2.5, 12.0),
                        extra_gap_mm=0.45,
                    )
                    if mem in placed:
                        placed_crystal_des = mem
                else:
                    tx, ty = ax, ay
                    pin_tgt: tuple[str, float, float] | None = None
                    pol_center: tuple[float, float] | None = (anc.x_mm, anc.y_mm)
                    if placed_crystal_des and placed_crystal_des in placed:
                        xp = placed[placed_crystal_des]
                        xc = comp_map[placed_crystal_des]
                        mem_nets = {p.net for p in comp_map[mem].pins if p.net and p.net.upper() != "GND"}
                        shared_pts = [
                            (p.net, xp.pin_world_coords[p.pad_number])
                            for p in xc.pins
                            if p.net in mem_nets and p.pad_number in xp.pin_world_coords
                        ]
                        if shared_pts:
                            snet, (sx, sy) = shared_pts[0]
                            # Bias target slightly outward from MCU+Crystal midpoint so load cap GND faces open copper
                            out_x = sx - anc.x_mm
                            out_y = sy - anc.y_mm
                            nrm = math.hypot(out_x, out_y) or 1.0
                            tx = sx + (out_x / nrm) * 1.4
                            ty = sy + (out_y / nrm) * 1.4
                            pin_tgt = (snet, sx, sy)
                            pol_center = (xp.x_mm, xp.y_mm)
                    spiral_place(
                        mem,
                        tx,
                        ty,
                        sides,
                        step_mm=0.5,
                        max_radius_mm=max(pg.max_radius_mm * 2.5, 12.0),
                        pin_target=pin_tgt,
                        ic_center_for_polarity=pol_center,
                        extra_gap_mm=0.25,
                    )
                    snap_diff_twin_if_present(mem)

        # ---------------- STAGE 4: Remaining passives, LEDs, keys & misc ----------------
        remaining = [d for d in sorted(comp_map) if d not in placed]
        if remaining_order == "connectivity":
            placed_nets_set = {
                p.net
                for od in placed
                for p in comp_map[od].pins
                if p.net and net_type_map.get(p.net) != "GROUND"
            }
            remaining.sort(
                key=lambda d: (
                    -sum(
                        1
                        for p in comp_map[d].pins
                        if p.net and p.net in placed_nets_set
                    ),
                    -(comp_map[d].body_size_mm.width * comp_map[d].body_size_mm.height),
                    d,
                )
            )
        else:
            # Place larger remaining parts first
            remaining.sort(key=lambda d: (-(comp_map[d].body_size_mm.width * comp_map[d].body_size_mm.height), d))

        for des in remaining:
            c = comp_map[des]
            region = comp_zone_region.get(des, "CENTER")
            nx, ny = REGION_ANCHORS_NORM.get(region, (0.5, 0.5))
            z_x = bx.min_x + bx.width * nx
            z_y = bx.min_y + bx.height * ny

            # Net-driven centroid toward already placed neighbors
            pts: list[tuple[float, float, float]] = []
            for p in c.pins:
                if not p.net:
                    continue
                ntype = net_type_map.get(p.net, "SIGNAL")
                if ntype == "GROUND":
                    continue
                w = 3.0 if ntype in {"DIFF", "CLOCK", "ANALOG"} else (2.0 if ntype == "SIGNAL" else 1.0)
                for other_des, opl in placed.items():
                    for op in comp_map[other_des].pins:
                        if op.net == p.net:
                            ox, oy = opl.pin_world_coords.get(op.pad_number, (opl.x_mm, opl.y_mm))
                            pts.append((ox, oy, w))
            if pts:
                wsum = sum(w for _, _, w in pts)
                tx = 0.72 * (sum(x * w for x, _, w in pts) / wsum) + 0.28 * z_x
                ty = 0.72 * (sum(y * w for _, y, w in pts) / wsum) + 0.28 * z_y
            else:
                tx, ty = z_x, z_y

            ok = spiral_place(des, tx, ty, preferred_sides_for(des), step_mm=0.6)
            if not ok:
                # Emergency fallback: allow opposite side if single-side was saturated
                ok2 = spiral_place(des, board_center[0], board_center[1], ["TOP", "BOTTOM"], step_mm=0.5)
                if not ok2:
                    diagnostics.warnings.append(f"Could not find legal pose for {des}; keeping original pose.")

        # ---------------- STAGE 5: Independent geometric self-verification ----------------
        placed_list = list(placed.values())
        for i in range(len(placed_list)):
            a = placed_list[i]
            if a.designator in overhanging_edge_locks:
                pb = _pad_bounds_world(comp_map[a.designator], local_fps[a.designator], a.x_mm, a.y_mm, a.rotation_deg)
                if pb is not None and not board_poly.buffer(0.05).covers(box(pb[0], pb[1], pb[2], pb[3])):
                    diagnostics.out_of_board_count += 1
            elif not board_poly.buffer(0.05).covers(a.body_polygon):
                diagnostics.out_of_board_count += 1
            for hob in hole_obstacles:
                if a.body_polygon.intersects(hob):
                    diagnostics.hole_violation_count += 1
                    break
            check_sides_a: list[BoardSide] = ["TOP", "BOTTOM"] if a.mount_type in {"THT", "MIXED"} else [a.layer]
            for s in check_sides_a:
                if any(a.body_polygon.intersects(ko) for ko in keepout_by_side[s]):
                    diagnostics.keepout_violation_count += 1
                    break
            for j in range(i + 1, len(placed_list)):
                b = placed_list[j]
                same_conflict_layer = (
                    a.layer == b.layer
                    or a.mount_type in {"THT", "MIXED"}
                    or b.mount_type in {"THT", "MIXED"}
                )
                if same_conflict_layer and a.body_polygon.intersects(b.body_polygon):
                    # True overlap (area > 1e-4 mm^2)
                    if a.body_polygon.intersection(b.body_polygon).area > 1e-4:
                        diagnostics.overlap_count += 1

        return LegalizedLayout(
            placements=placed,
            diagnostics=diagnostics,
            board_outline_mm=list(context.board.outline_polygon_mm),
        )
