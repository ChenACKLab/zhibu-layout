"""Deterministic V2 geometry builders:
  - Crystal NO_POURS (TOP) + NO_WIRES (Reference Layer) keepout zones & GND Via Fence
  - Decoupling close GND return vias & LDO/Power-IC thermal vias (zero via-in-SMD-pad)
  - High-priority local power copper pour polygons (e.g. Type-C -> Fuse -> Bulk Cap -> LDO)
  - Board perimeter & open-area SUTURE stitching via candidates
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import LineString, MultiPoint, MultiPolygon, Point, Polygon, box as shapely_box
from shapely.ops import unary_union

from src.bridge.units import mm_to_mil
from src.schemas.board_context import BoardContext, ComponentInfo
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import LayoutPlan

from .legalizer import LegalizedLayout
from .power_calc import PowerNetPlan


@dataclass
class KeepoutZoneSpec:
    name: str
    layer_id: int  # 1=TOP, 2=BOTTOM, 15=INNER_1, 12=MULTI
    rule_types: list[int]  # 5=NO_WIRES, 7=NO_POURS
    polygon_mm: list[tuple[float, float]]

    def to_eda_mil(self) -> dict[str, Any]:
        pts = self.polygon_mm
        arr: list[Any] = [mm_to_mil(pts[0][0]), mm_to_mil(pts[0][1]), "L"]
        for x, y in pts[1:]:
            arr.extend([mm_to_mil(x), mm_to_mil(y)])
        arr.extend([mm_to_mil(pts[0][0]), mm_to_mil(pts[0][1])])
        return {
            "name": self.name,
            "layerId": self.layer_id,
            "ruleTypes": self.rule_types,
            "polygonMil": arr,
        }


@dataclass
class ViaSpec:
    net: str
    x_mm: float
    y_mm: float
    drill_mm: float
    diameter_mm: float
    via_type: int  # 0=VIA, 2=SUTURE
    role: str  # "DECOUPLING_GND" | "CRYSTAL_FENCE" | "THERMAL_GND" | "BOARD_STITCH"
    stub_from_mm: tuple[float, float] | None = None
    stub_layer_id: int | None = None

    def to_eda_mil(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "net": self.net,
            "xMil": round(mm_to_mil(self.x_mm), 3),
            "yMil": round(mm_to_mil(self.y_mm), 3),
            "drillMil": round(mm_to_mil(self.drill_mm), 3),
            "diameterMil": round(mm_to_mil(self.diameter_mm), 3),
            "viaType": self.via_type,
            "role": self.role,
        }
        if self.stub_from_mm is not None and self.stub_layer_id is not None:
            d["stubFromXMil"] = round(mm_to_mil(self.stub_from_mm[0]), 3)
            d["stubFromYMil"] = round(mm_to_mil(self.stub_from_mm[1]), 3)
            d["stubLayerId"] = self.stub_layer_id
        return d


@dataclass
class LocalPourSpec:
    name: str
    net: str
    layer_id: int
    priority: int  # smaller number = higher priority in JLCEDA Pro!
    polygon_mm: list[tuple[float, float]]
    pad_connection_mode: str

    def to_eda_mil(self) -> dict[str, Any]:
        pts = self.polygon_mm
        arr: list[Any] = [mm_to_mil(pts[0][0]), mm_to_mil(pts[0][1]), "L"]
        for x, y in pts[1:]:
            arr.extend([mm_to_mil(x), mm_to_mil(y)])
        arr.extend([mm_to_mil(pts[0][0]), mm_to_mil(pts[0][1])])
        return {
            "name": self.name,
            "net": self.net,
            "layerId": self.layer_id,
            "priority": self.priority,
            "polygonMil": arr,
            "padConnectionMode": self.pad_connection_mode,
        }


@dataclass
class V2GeometryBundle:
    crystal_keepouts: list[KeepoutZoneSpec] = field(default_factory=list)
    stage1_vias: list[ViaSpec] = field(default_factory=list)  # Decoupling GND + Thermal + Crystal GND return
    crystal_gnd_bridges: list[dict[str, Any]] = field(default_factory=list)  # Short TOP bridge linking 4-pad crystal GND pins
    crystal_fence_vias: list[ViaSpec] = field(default_factory=list)  # Crystal perimeter GND Via Fence (placed post-route)
    local_power_pours: list[LocalPourSpec] = field(default_factory=list)
    stitching_via_candidates: list[ViaSpec] = field(default_factory=list)


def _poly_to_coords(poly: Polygon) -> list[tuple[float, float]]:
    coords = list(poly.exterior.coords)[:-1]
    return [(round(float(x), 4), round(float(y), 4)) for x, y in coords]


def _build_pad_obstacles(
    context: BoardContext,
    legalized: LegalizedLayout,
    clearance_mm: float,
) -> list[tuple[str, str | None, Polygon]]:
    """Return (designator, net, buffered_pad_polygon) for EVERY pad on the board (forbids via-in-pad)."""
    comp_map = {c.designator: c for c in context.components}
    obs: list[tuple[str, str | None, Polygon]] = []
    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp:
            continue
        for pin in comp.pins:
            pt = placed.pin_world_coords.get(pin.pad_number)
            if not pt:
                continue
            pw = pin.pad_width_mm or 0.8
            ph = pin.pad_height_mm or 0.8
            rad = max(pw, ph) * 0.5 + clearance_mm
            obs.append((des, pin.net, Point(pt[0], pt[1]).buffer(rad)))
    return obs


def _build_exact_pad_boxes(
    context: BoardContext,
    legalized: LegalizedLayout,
) -> list[tuple[int, str | None, Polygon]]:
    """Return (layer_id_or_12, net, exact_pad_polygon) for accurate stub clearance without circular over-inflation."""
    comp_map = {c.designator: c for c in context.components}
    boxes: list[tuple[int, str | None, Polygon]] = []
    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp:
            continue
        comp_layer = 2 if placed.layer == "BOTTOM" else 1
        rot_mod = abs(round(placed.rotation_deg)) % 180
        for pin in comp.pins:
            pt = placed.pin_world_coords.get(pin.pad_number)
            if not pt:
                continue
            pw = pin.pad_width_mm or 0.5
            ph = pin.pad_height_mm or 0.5
            if rot_mod == 90:
                pw, ph = ph, pw
            lay = 12 if pin.is_through_hole else comp_layer
            boxes.append((lay, pin.net, shapely_box(pt[0] - pw * 0.5, pt[1] - ph * 0.5, pt[0] + pw * 0.5, pt[1] + ph * 0.5)))
    return boxes


def _is_stub_clear_of_other_pads(
    p1: tuple[float, float],
    p2: tuple[float, float],
    stub_layer_id: int,
    via_net: str,
    exact_pad_boxes: list[tuple[int, str | None, Polygon]],
    stub_clear_radius_mm: float = 0.16,
) -> bool:
    """Verify the entire pad->via copper stub stays clear of every same-layer/THT different-net pad."""
    if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 1e-4:
        return True
    stub_poly = LineString([p1, p2]).buffer(stub_clear_radius_mm)
    net_u = via_net.upper()
    for lay, pnet, pbox in exact_pad_boxes:
        if lay != 12 and lay != stub_layer_id:
            continue
        if pnet and pnet.upper() == net_u:
            continue
        if stub_poly.intersects(pbox):
            return False
    return True


def _is_via_clear(
    x: float,
    y: float,
    via_r: float,
    safe_board: Polygon,
    hole_obs: list[Polygon],
    pad_obs: list[tuple[str, str | None, Polygon]],
    placed_vias: list[ViaSpec],
    extra_blockers: list[Polygon],
    min_via_spacing: float,
    *,
    allow_near_same_net_pad_mm: float = 0.0,
    via_net: str = "GND",
) -> bool:
    pt = Point(x, y)
    via_disk = pt.buffer(via_r)
    if not safe_board.covers(via_disk):
        return False
    for h in hole_obs:
        if via_disk.intersects(h):
            return False
    for blk in extra_blockers:
        if via_disk.intersects(blk):
            return False
    for _, pnet, ppoly in pad_obs:
        if via_disk.intersects(ppoly):
            # Strictly forbid via-in-pad even on same net!
            return False
    for pv in placed_vias:
        if math.hypot(pv.x_mm - x, pv.y_mm - y) < min_via_spacing:
            return False
    return True


def _build_orthogonal_power_pour_polygon(
    anchor_groups: list[list[tuple[float, float]]],
    *,
    trunk_width_mm: float,
    safe_pour_board: Polygon,
    exclusions: list[Polygon],
    non_power_pts: list[tuple[float, float]],
) -> Polygon | None:
    """Build a rectilinear + 45°-chamfered local power copper pour connecting anchor islands cleanly."""
    if not anchor_groups:
        return None

    pad_margin = 0.85
    corridor_hw = max(0.95, min(1.55, trunk_width_mm * 1.15))
    shapes: list[Polygon] = []
    centers: list[tuple[float, float]] = []

    for pts in anchor_groups:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        shapes.append(shapely_box(min(xs) - pad_margin, min(ys) - pad_margin, max(xs) + pad_margin, max(ys) + pad_margin))
        centers.append(((min(xs) + max(xs)) * 0.5, (min(ys) + max(ys)) * 0.5))

    def _l_corridor(a: tuple[float, float], b: tuple[float, float], horiz_first: bool) -> Polygon:
        x1, y1 = a
        x2, y2 = b
        if horiz_first:
            h_bar = shapely_box(min(x1, x2) - corridor_hw, y1 - corridor_hw, max(x1, x2) + corridor_hw, y1 + corridor_hw)
            v_bar = shapely_box(x2 - corridor_hw, min(y1, y2) - corridor_hw, x2 + corridor_hw, max(y1, y2) + corridor_hw)
        else:
            v_bar = shapely_box(x1 - corridor_hw, min(y1, y2) - corridor_hw, x1 + corridor_hw, max(y1, y2) + corridor_hw)
            h_bar = shapely_box(min(x1, x2) - corridor_hw, y2 - corridor_hw, max(x1, x2) + corridor_hw, y2 + corridor_hw)
        return unary_union([h_bar, v_bar])

    def _corridor_cost(poly: Polygon) -> float:
        cost = 0.0
        for ex in exclusions:
            if poly.intersects(ex):
                cost += poly.intersection(ex).area * 5.0
        for nx, ny in non_power_pts:
            if poly.contains(Point(nx, ny)):
                cost += 1.0
        return cost

    for i in range(len(centers) - 1):
        c1 = _l_corridor(centers[i], centers[i + 1], horiz_first=True)
        c2 = _l_corridor(centers[i], centers[i + 1], horiz_first=False)
        shapes.append(c1 if _corridor_cost(c1) <= _corridor_cost(c2) else c2)

    merged = unary_union(shapes)
    if not merged.is_valid:
        merged = merged.buffer(0)

    # Apply crisp 45-degree corner bevels while keeping all horizontal/vertical edges strictly rectilinear!
    chamfer = 0.32
    chamfered = merged.buffer(-chamfer, join_style="mitre").buffer(chamfer, join_style="bevel")
    if not chamfered.is_empty:
        merged = chamfered

    merged = merged.intersection(safe_pour_board)
    for ex in exclusions:
        merged = merged.difference(ex)
    if not merged.is_valid:
        merged = merged.buffer(0)

    if isinstance(merged, MultiPolygon):
        polys = [g for g in merged.geoms if isinstance(g, Polygon) and not g.is_empty]
        merged = max(polys, key=lambda g: g.area) if polys else Polygon()

    if isinstance(merged, Polygon) and not merged.is_empty and merged.area >= 3.5:
        return merged
    return None


def build_v2_geometry_bundle(
    context: BoardContext,
    legalized: LegalizedLayout,
    plan: LayoutPlan,
    power_plans: list[PowerNetPlan],
    profile: EngineeringProfile,
) -> V2GeometryBundle:
    """Deterministically build crystal keepouts, via fences, decoupling/thermal vias, power pours, and stitching vias."""
    bundle = V2GeometryBundle()
    comp_map = {c.designator: c for c in context.components}
    board_poly = Polygon(context.board.outline_polygon_mm)
    if not board_poly.is_valid:
        board_poly = board_poly.buffer(0)

    clr = max(context.design_rules.min_clearance_mm, 0.16 if context.stackup.copper_layer_count >= 4 else 0.20)
    smd_pitches = [
        p.min_adj_pitch_mm
        for c in context.components
        if c.category_hint != "MOUNTING"
        for p in c.pins
        if not p.is_through_hole and p.min_adj_pitch_mm is not None and p.min_adj_pitch_mm > 0.1
    ]
    is_fine_pitch_4l = bool(
        context.stackup.copper_layer_count >= 4
        and smd_pitches
        and min(smd_pitches) <= 0.55
    )
    if is_fine_pitch_4l:
        # JLCPCB 4L free-tier compact via (18/12 mil = 0.457/0.305 mm) fits cleanly between 0.40-0.50mm QFN/Type-C pads!
        via_h = max(0.3048, min(profile.routing_and_vias.via_drill_mm, 0.3048))
        via_d = max(0.4572, min(profile.routing_and_vias.via_diameter_mm, 0.4572), via_h + 0.1524)
        pad_via_clear = clr + 0.08
        min_via_spacing = via_d + 0.28
    else:
        via_d = max(profile.routing_and_vias.via_diameter_mm, context.design_rules.min_via_diameter_mm)
        via_h = max(profile.routing_and_vias.via_drill_mm, context.design_rules.min_via_drill_mm)
        pad_via_clear = clr + 0.14
        min_via_spacing = via_d + 0.55
    via_r = via_d * 0.5
    safe_via_board = board_poly.buffer(-(via_r + 0.55))
    safe_pour_board = board_poly.buffer(-profile.mechanical.pour_board_inset_mm)

    hole_obs = [
        Point(h.x_mm, h.y_mm).buffer(max(h.keepout_radius_mm, h.drill_diameter_mm * 0.5 * profile.mechanical.screw_head_diameter_scale))
        for h in context.board.mounting_holes
    ]
    # Strict via-to-pad clearance (zero via-in-SMD-pad!)
    pad_obs = _build_pad_obstacles(context, legalized, clearance_mm=pad_via_clear)
    exact_pad_boxes = _build_exact_pad_boxes(context, legalized)

    # Track crystal keepout polygons so board stitching vias don't enter crystal no-pour interior
    crystal_no_pour_polys: list[Polygon] = []

    # ---------------- 1. Crystal Protection (NO_POURS on TOP + NO_WIRES on Ref Layer + GND Via Fence) ----------------
    if profile.routing_and_vias.enable_crystal_protection:
        # Discover crystal groups from plan directives or auto-detect CRYSTAL components
        xtal_directives = list(plan.crystal_protections)
        covered_xtals = {d.crystal_designator for d in xtal_directives}
        for c in context.components:
            if c.category_hint == "CRYSTAL" and c.designator not in covered_xtals and c.designator in legalized.placements:
                # Find paired load caps from proximity_groups or nets
                xtal_nets = {p.net for p in c.pins if p.net and p.net.upper() != "GND"}
                load_caps = [
                    oc.designator
                    for oc in context.components
                    if oc.designator.startswith("C")
                    and oc.designator in legalized.placements
                    and any(p.net in xtal_nets for p in oc.pins)
                ]
                from src.schemas.layout_plan import CrystalProtectionDirective

                xtal_directives.append(
                    CrystalProtectionDirective(
                        crystal_designator=c.designator,
                        load_cap_designators=load_caps,
                    )
                )

        for xd in xtal_directives:
            xp = legalized.placements.get(xd.crystal_designator)
            if not xp:
                continue
            xtal_layer_id = 1 if xp.layer == "TOP" else 2
            # Compute adjacent reference plane layer accurately for TOP or BOTTOM crystals across 2L/4L/6L+
            if context.stackup.copper_layer_count >= 4:
                ref_layer_id = 15 if xtal_layer_id == 1 else (15 + context.stackup.copper_layer_count - 3)
            else:
                ref_layer_id = 2 if xtal_layer_id == 1 else 1
            margin = profile.routing_and_vias.crystal_no_pour_margin_mm

            # TOP/component-layer NO_POURS keepout strictly around crystal body (does NOT block OSC_IN/OUT tracks!)
            if xd.no_pour_top:
                np_poly = xp.body_polygon.buffer(margin, join_style="mitre")
                np_poly = np_poly.intersection(safe_pour_board)
                if not np_poly.is_empty and isinstance(np_poly, Polygon):
                    crystal_no_pour_polys.append(np_poly)
                    bundle.crystal_keepouts.append(
                        KeepoutZoneSpec(
                            name=f"_ZP_XTAL_NOPOUR_{xd.crystal_designator}",
                            layer_id=xtal_layer_id,
                            rule_types=[7],  # EPCB_PrimitiveRegionRuleType.NO_POURS
                            polygon_mm=_poly_to_coords(np_poly),
                        )
                    )

            # Reference layer NO_WIRES shadow strictly under crystal body (keeps ground plane underneath solid
            # without blocking neighboring MCU signal pins!)
            if xd.no_wires_underneath:
                nw_poly = xp.body_polygon.buffer(0.25, join_style="mitre").intersection(safe_pour_board)
                if not nw_poly.is_empty and isinstance(nw_poly, Polygon):
                    bundle.crystal_keepouts.append(
                        KeepoutZoneSpec(
                            name=f"_ZP_XTAL_NOWIRES_REF_{xd.crystal_designator}",
                            layer_id=ref_layer_id,
                            rule_types=[5],  # EPCB_PrimitiveRegionRuleType.NO_WIRES
                            polygon_mm=_poly_to_coords(nw_poly),
                        )
                    )

            # For 4-pad crystals with 2 diagonal GND case pins, add a short TOP bridge across the empty crystal center
            xc = comp_map.get(xd.crystal_designator)
            if xc:
                xc_gnd_pts = [
                    xp.pin_world_coords[p.pad_number]
                    for p in xc.pins
                    if p.net and p.net.upper() == "GND" and p.pad_number in xp.pin_world_coords
                ]
                if len(xc_gnd_pts) == 2:
                    bundle.crystal_gnd_bridges.append(
                        {
                            "net": "GND",
                            "layerId": xtal_layer_id,
                            "x1Mil": round(mm_to_mil(xc_gnd_pts[0][0]), 3),
                            "y1Mil": round(mm_to_mil(xc_gnd_pts[0][1]), 3),
                            "x2Mil": round(mm_to_mil(xc_gnd_pts[1][0]), 3),
                            "y2Mil": round(mm_to_mil(xc_gnd_pts[1][1]), 3),
                            "widthMil": 10.0,
                        }
                    )

            # Direct close GND return vias + stubs for crystal GND case pins (inside NO_POURS!) and load-cap GND pins
            xtal_gnd_owners = [xd.crystal_designator] + list(xd.load_cap_designators)
            for owner_des in xtal_gnd_owners:
                opl = legalized.placements.get(owner_des)
                oc = comp_map.get(owner_des)
                if not opl or not oc:
                    continue
                for gpin in [p for p in oc.pins if p.net and p.net.upper() == "GND"]:
                    gpt = opl.pin_world_coords.get(gpin.pad_number)
                    if not gpt:
                        continue
                    out_ang = math.atan2(gpt[1] - xp.y_mm, gpt[0] - xp.x_mm)
                    placed_gnd_via = False
                    for r_off in (1.05, 1.30, 1.60, 1.95):
                        for k in range(16):
                            step = ((k + 1) // 2) * (1 if k % 2 == 1 else -1) if k > 0 else 0
                            ang = out_ang + step * (math.pi / 8.0)
                            vx = gpt[0] + r_off * math.cos(ang)
                            vy = gpt[1] + r_off * math.sin(ang)
                            if _is_via_clear(
                                vx,
                                vy,
                                via_r,
                                safe_via_board,
                                hole_obs,
                                pad_obs,
                                bundle.stage1_vias + bundle.crystal_fence_vias,
                                crystal_no_pour_polys,
                                min_via_spacing,
                            ):
                                bundle.stage1_vias.append(
                                    ViaSpec(
                                        net="GND",
                                        x_mm=round(vx, 4),
                                        y_mm=round(vy, 4),
                                        drill_mm=via_h,
                                        diameter_mm=via_d,
                                        via_type=0,  # VIA
                                        role="CRYSTAL_GND_RETURN",
                                        stub_from_mm=(round(gpt[0], 4), round(gpt[1], 4)),
                                        stub_layer_id=1 if opl.layer == "TOP" else 2,
                                    )
                                )
                                placed_gnd_via = True
                                break
                        if placed_gnd_via:
                            break

            # Perimeter GND Via Fence around crystal + load caps (placed cleanly right after routing so it never deadlocks Stage 2!)
            cluster_polys = [xp.body_polygon]
            for lc in xd.load_cap_designators:
                if lc in legalized.placements:
                    cluster_polys.append(legalized.placements[lc].body_polygon)
            cluster_hull = MultiPoint([pt for p in cluster_polys for pt in p.exterior.coords]).convex_hull
            if xd.via_fence_enabled and isinstance(cluster_hull, Polygon):
                fence_ring = cluster_hull.buffer(margin + via_r + 0.55, join_style="mitre").exterior
                perim = fence_ring.length
                spacing = max(1.6, profile.routing_and_vias.crystal_via_fence_spacing_mm)
                n_pts = max(6, min(14, int(round(perim / spacing))))
                for idx in range(n_pts):
                    pt = fence_ring.interpolate((idx / n_pts) * perim)
                    if _is_via_clear(
                        pt.x,
                        pt.y,
                        via_r,
                        safe_via_board,
                        hole_obs,
                        pad_obs,
                        bundle.stage1_vias + bundle.crystal_fence_vias,
                        crystal_no_pour_polys,
                        min_via_spacing,
                    ):
                        bundle.crystal_fence_vias.append(
                            ViaSpec(
                                net="GND",
                                x_mm=round(pt.x, 4),
                                y_mm=round(pt.y, 4),
                                drill_mm=via_h,
                                diameter_mm=via_d,
                                via_type=2,  # SUTURE
                                role="CRYSTAL_FENCE",
                            )
                        )

    # ---------------- 2. Decoupling Close GND Return Vias & Power-IC Thermal Vias ----------------
    if profile.routing_and_vias.enable_decoupling_gnd_vias:
        for dp in plan.decoupling_pairings:
            cap_p = legalized.placements.get(dp.capacitor_designator)
            cap_c = comp_map.get(dp.capacitor_designator)
            ic_p = legalized.placements.get(dp.target_ic_designator)
            if not cap_p or not cap_c:
                continue
            gnd_pins = [p for p in cap_c.pins if p.net and p.net.upper() == "GND"]
            if not gnd_pins:
                continue
            gnd_pt = cap_p.pin_world_coords.get(gnd_pins[0].pad_number)
            if not gnd_pt:
                continue

            # Prefer placing GND return via slightly AWAY from the IC body so power trace faces IC cleanly
            out_dx = (gnd_pt[0] - ic_p.x_mm) if ic_p else 0.0
            out_dy = (gnd_pt[1] - ic_p.y_mm) if ic_p else 1.0
            base_ang = math.atan2(out_dy, out_dx)

            best_via: tuple[float, float] | None = None
            max_dist = float(profile.routing_and_vias.decoupling_gnd_via_max_dist_mm)
            # Build dynamic candidate radii strictly bounded by user profile's decoupling_gnd_via_max_dist_mm
            r_start = min(0.95, max_dist)
            radii: list[float] = []
            r_cur = r_start
            while r_cur <= max_dist + 1e-6:
                radii.append(round(r_cur, 3))
                r_cur += 0.22
            if not radii or (max_dist - radii[-1]) > 0.08:
                radii.append(round(max_dist, 3))

            for r_off in radii:
                for k in range(16):
                    # Sweep outward angles first (0, +22.5, -22.5, +45, -45, ...)
                    step = ((k + 1) // 2) * (1 if k % 2 == 1 else -1) if k > 0 else 0
                    ang = base_ang + step * (math.pi / 8.0)
                    vx = gnd_pt[0] + r_off * math.cos(ang)
                    vy = gnd_pt[1] + r_off * math.sin(ang)
                    if _is_via_clear(
                        vx,
                        vy,
                        via_r,
                        safe_via_board,
                        hole_obs,
                        pad_obs,
                        bundle.stage1_vias,
                        crystal_no_pour_polys,
                        min_via_spacing,
                    ):
                        best_via = (vx, vy)
                        break
                if best_via is not None:
                    break
            if best_via is not None:
                bundle.stage1_vias.append(
                    ViaSpec(
                        net="GND",
                        x_mm=round(best_via[0], 4),
                        y_mm=round(best_via[1], 4),
                        drill_mm=via_h,
                        diameter_mm=via_d,
                        via_type=0,  # VIA
                        role="DECOUPLING_GND",
                        stub_from_mm=(round(gnd_pt[0], 4), round(gnd_pt[1], 4)),
                        stub_layer_id=1 if cap_p.layer == "TOP" else 2,
                    )
                )

    if profile.routing_and_vias.enable_thermal_vias:
        for c in context.components:
            if c.category_hint != "POWER_IC" or c.designator not in legalized.placements:
                continue
            pp = legalized.placements[c.designator]
            # Place up to 2 GND return/thermal vias near POWER_IC's GND pad(s)
            gnd_pins = [p for p in c.pins if p.net and p.net.upper() == "GND"]
            placed_for_ic = 0
            for gp in gnd_pins:
                gpt = pp.pin_world_coords.get(gp.pad_number)
                if not gpt:
                    continue
                for r_off in (1.15, 1.45):
                    for k in range(12):
                        ang = k * (math.pi / 6.0)
                        vx = gpt[0] + r_off * math.cos(ang)
                        vy = gpt[1] + r_off * math.sin(ang)
                        if _is_via_clear(
                            vx,
                            vy,
                            via_r,
                            safe_via_board,
                            hole_obs,
                            pad_obs,
                            bundle.stage1_vias,
                            crystal_no_pour_polys,
                            min_via_spacing,
                        ):
                            bundle.stage1_vias.append(
                                ViaSpec(
                                    net="GND",
                                    x_mm=round(vx, 4),
                                    y_mm=round(vy, 4),
                                    drill_mm=via_h,
                                    diameter_mm=via_d,
                                    via_type=0,  # VIA (stackup-safe for ULTRA_FAST keepExisting)
                                    role="THERMAL_GND",
                                    stub_from_mm=(round(gpt[0], 4), round(gpt[1], 4)),
                                    stub_layer_id=1 if pp.layer == "TOP" else 2,
                                )
                            )
                            placed_for_ic += 1
                            break
                    if placed_for_ic >= 2:
                        break

    # ---------------- 2.4 Fine-Pitch Multi-Pin SMD IC GND Fanout Vias (prevents Stage-2 signal/power cages!) ----------------
    # Every GND/VSS pin on a multi-pin SMD IC (>= 8 pins, e.g. LQFP-48 / SOIC-16 / SSOP-24 / SOIC-8EP) gets a
    # locked Stage-1.5 via + straight inward/outward pin-axis stub BEFORE Stage-2 routing starts!
    for c in context.components:
        if c.designator not in legalized.placements:
            continue
        if c.mount_type != "SMD" or len(c.pins) < 8:
            continue
        ic_p = legalized.placements[c.designator]
        ic_layer_id = 1 if ic_p.layer == "TOP" else 2
        gnd_pins = [p for p in c.pins if p.net and p.net.upper() == "GND"]
        for gp in gnd_pins:
            gpt = ic_p.pin_world_coords.get(gp.pad_number)
            if not gpt:
                continue
            dx_in = ic_p.x_mm - gpt[0]
            dy_in = ic_p.y_mm - gpt[1]
            # Snap primary axis strictly orthogonal along the pin's inward/outward exit axis
            # so fine-pitch 0.5mm LQFP/SSOP stubs never clip neighboring pads!
            if abs(dx_in) >= abs(dy_in):
                ux, uy = (1.0 if dx_in >= 0 else -1.0), 0.0
            else:
                ux, uy = 0.0, (1.0 if dy_in >= 0 else -1.0)
            # Prefer inward into open IC belly first, then outward if belly is narrow (e.g. narrow SOIC/TSSOP)
            cand_dirs = [(ux, uy), (-ux, -uy)]
            placed_ic_via = False
            for dir_x, dir_y in cand_dirs:
                for dist_mm in (1.55, 1.85, 2.15, 1.30, 2.45):
                    vx = gpt[0] + dir_x * dist_mm
                    vy = gpt[1] + dir_y * dist_mm
                    if _is_via_clear(
                        vx,
                        vy,
                        via_r,
                        safe_via_board,
                        hole_obs,
                        pad_obs,
                        bundle.stage1_vias + bundle.crystal_fence_vias,
                        crystal_no_pour_polys,
                        min_via_spacing,
                    ) and _is_stub_clear_of_other_pads(gpt, (vx, vy), ic_layer_id, "GND", exact_pad_boxes, stub_clear_radius_mm=0.14):
                        bundle.stage1_vias.append(
                            ViaSpec(
                                net="GND",
                                x_mm=round(vx, 4),
                                y_mm=round(vy, 4),
                                drill_mm=via_h,
                                diameter_mm=via_d,
                                via_type=0,  # VIA (stackup-safe & locked at Stage 1.5!)
                                role="IC_GND_FANOUT",
                                stub_from_mm=(round(gpt[0], 4), round(gpt[1], 4)),
                                stub_layer_id=ic_layer_id,
                            )
                        )
                        placed_ic_via = True
                        break
                if placed_ic_via:
                    break

    # ---------------- 2.5 Under-MCU Interior GND Stitching Vias (grounds 4-sided QFP/QFN interior TOP GND island!) ----------------
    for c in context.components:
        if c.designator not in legalized.placements:
            continue
        if c.mount_type != "SMD" or len(c.pins) < 24:
            continue
        mp = legalized.placements[c.designator]
        # Sample IC center + small symmetric offsets (strictly clear of all perimeter pads -> zero via-in-pad!)
        for dx, dy in ((0.0, 0.0), (-1.2, 0.0), (1.2, 0.0), (0.0, -1.2), (0.0, 1.2)):
            vx, vy = mp.x_mm + dx, mp.y_mm + dy
            if _is_via_clear(
                vx,
                vy,
                via_r,
                safe_via_board,
                hole_obs,
                pad_obs,
                bundle.stage1_vias + bundle.crystal_fence_vias,
                crystal_no_pour_polys,
                min_via_spacing,
            ):
                bundle.stage1_vias.append(
                    ViaSpec(
                        net="GND",
                        x_mm=round(vx, 4),
                        y_mm=round(vy, 4),
                        drill_mm=via_h,
                        diameter_mm=via_d,
                        via_type=2,  # SUTURE
                        role="MCU_CENTER_GND",
                    )
                )

    # ---------------- 3. High-Priority Local Power Copper Pours (e.g. Type-C -> Fuse -> C1 -> LDO) ----------------
    # Build connector shell exclusion zones so local power pours never brush MIXED connector NPTH alignment slots
    mixed_shell_exclusions: list[Polygon] = []
    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp or comp.category_hint != "INTERFACE_CONN" or comp.mount_type != "MIXED":
            continue
        smd_pts = [placed.pin_world_coords[p.pad_number] for p in comp.pins if not p.is_through_hole and p.pad_number in placed.pin_world_coords]
        tht_pts = [placed.pin_world_coords[p.pad_number] for p in comp.pins if p.is_through_hole and p.pad_number in placed.pin_world_coords]
        if smd_pts and tht_pts:
            # Exclude the entire shell + NPTH alignment hole box right up to 0.15 mm shy of the SMD pin row!
            smd_xs = [pt[0] for pt in smd_pts]
            smd_ys = [pt[1] for pt in smd_pts]
            tht_xs = [pt[0] for pt in tht_pts]
            tht_ys = [pt[1] for pt in tht_pts]
            smd_cx, smd_cy = sum(smd_xs) / len(smd_xs), sum(smd_ys) / len(smd_ys)
            tht_cx, tht_cy = sum(tht_xs) / len(tht_xs), sum(tht_ys) / len(tht_ys)
            if abs(smd_cx - tht_cx) >= abs(smd_cy - tht_cy):
                y_lo, y_hi = min(min(smd_ys), min(tht_ys)) - 2.5, max(max(smd_ys), max(tht_ys)) + 2.5
                if smd_cx > tht_cx:
                    mixed_shell_exclusions.append(shapely_box(min(tht_xs) - 3.0, y_lo, min(smd_xs) - 0.15, y_hi))
                else:
                    mixed_shell_exclusions.append(shapely_box(max(smd_xs) + 0.15, y_lo, max(tht_xs) + 3.0, y_hi))
            else:
                x_lo, x_hi = min(min(smd_xs), min(tht_xs)) - 2.5, max(max(smd_xs), max(tht_xs)) + 2.5
                if smd_cy > tht_cy:
                    mixed_shell_exclusions.append(shapely_box(x_lo, min(tht_ys) - 3.0, x_hi, min(smd_ys) - 0.15))
                else:
                    mixed_shell_exclusions.append(shapely_box(x_lo, max(smd_ys) + 0.15, x_hi, max(tht_ys) + 3.0))

    # ---------------- 2.5 Exposed-Pad (EP) Opposite-Layer NO_WIRES Guard (ALL 2L & 4L+ boards!) ----------------
    # Protect footprint-embedded thermal vias inside GND exposed pads (e.g. MP1584EN / RT8289GSP SOIC-8EP,
    # QFN-EP) so opposite-layer signal traces never collide with embedded thermal vias, while preserving full
    # unbroken GND thermal heatsink copper pour on the opposite side!
    for c_ep in context.components:
        if c_ep.category_hint not in {"POWER_IC", "MCU", "IC", "USB_BRIDGE"} or c_ep.designator not in legalized.placements:
            continue
        ep_pads = [
            p
            for p in c_ep.pins
            if p.net
            and p.net.upper() == "GND"
            and (
                p.pad_number.upper() in {"9", "EP", "PAD", "EPAD", "GND_EP"}
                or (p.pad_width_mm and p.pad_height_mm and p.pad_width_mm >= 2.0 and p.pad_height_mm >= 2.0)
            )
        ]
        if not ep_pads:
            continue
        ep_pl = legalized.placements[c_ep.designator]
        opp_layer_id = 2 if ep_pl.layer == "TOP" else 1
        ep_p = next((p for p in ep_pads if p.pad_number in ep_pl.pin_world_coords), None)
        if ep_p is not None:
            ex, ey = ep_pl.pin_world_coords[ep_p.pad_number]
            ew = max(ep_p.pad_width_mm or 2.5, 2.2) * 0.5 + 0.45
            eh = max(ep_p.pad_height_mm or 2.5, 2.2) * 0.5 + 0.45
            ep_back_ko = shapely_box(ex - ew, ey - eh, ex + ew, ey + eh).intersection(safe_pour_board)
        else:
            ep_back_ko = ep_pl.body_polygon.buffer(0.15, join_style="mitre").intersection(safe_pour_board)
        if isinstance(ep_back_ko, Polygon) and not ep_back_ko.is_empty:
            # Skip opposite-layer NO_WIRES if the EP is pure SMD (no footprint-embedded through-hole vias)
            # AND active opposite-layer SMD parts (e.g. BACKSIDE_UNDER_IC decoupling caps C12..C23) sit underneath!
            opp_side_name = "BOTTOM" if ep_pl.layer == "TOP" else "TOP"
            ep_has_tht_vias = bool(ep_p is not None and ep_p.is_through_hole)
            ic_shadow = ep_pl.body_polygon.buffer(0.6)
            has_opp_smd_under = any(
                pl_o.designator != c_ep.designator
                and pl_o.layer == opp_side_name
                and pl_o.body_polygon.intersects(ic_shadow)
                for pl_o in legalized.placements.values()
            )
            if not ep_has_tht_vias and has_opp_smd_under:
                continue
            bundle.crystal_keepouts.append(
                KeepoutZoneSpec(
                    name=f"_ZP_EP_BACK_NOWIRES_{c_ep.designator}",
                    layer_id=opp_layer_id,
                    rule_types=[5],  # NO_WIRES on opposite outer layer (allows GND heatsink pour!)
                    polygon_mm=_poly_to_coords(ep_back_ko),
                )
            )

    next_priority = 1
    for pspec in power_plans:
        if pspec.delivery_mode == "LOCAL_COPPER_POUR":
            anchor_groups: list[list[tuple[float, float]]] = []
            pts: list[tuple[float, float]] = []
            for des in pspec.pour_anchor_designators:
                pl = legalized.placements.get(des)
                comp = comp_map.get(des)
                if not pl or not comp:
                    continue
                comp_pts = [
                    pl.pin_world_coords[pin.pad_number]
                    for pin in comp.pins
                    if pin.net == pspec.net_name and pin.pad_number in pl.pin_world_coords
                ]
                if comp_pts:
                    anchor_groups.append(comp_pts)
                    pts.extend(comp_pts)
            if len(pts) < 2:
                continue

            non_power_pts = [
                pl.pin_world_coords[pin.pad_number]
                for d_name, pl in legalized.placements.items()
                for pin in comp_map[d_name].pins
                if pin.net != pspec.net_name and pin.pad_number in pl.pin_world_coords
            ]
            pour_poly = _build_orthogonal_power_pour_polygon(
                anchor_groups,
                trunk_width_mm=pspec.trunk_width_mm,
                safe_pour_board=safe_pour_board,
                exclusions=hole_obs + mixed_shell_exclusions,
                non_power_pts=non_power_pts,
            )
            if pour_poly is None:
                # Fallback to convex hull if orthogonal corridor got fragmented by mounting holes
                hull = MultiPoint(pts).convex_hull
                cand = hull.buffer(0.95, join_style="mitre").intersection(safe_pour_board)
                for h in hole_obs + mixed_shell_exclusions:
                    cand = cand.difference(h)
                if isinstance(cand, Polygon) and not cand.is_empty and cand.area >= 3.5:
                    pour_poly = cand

            if pour_poly is not None:
                bundle.local_power_pours.append(
                    LocalPourSpec(
                        name=f"_ZP_PWR_{pspec.net_name}",
                        net=pspec.net_name,
                        layer_id=1,
                        priority=next_priority,
                        polygon_mm=_poly_to_coords(pour_poly),
                        pad_connection_mode=pspec.pad_connection_mode,
                    )
                )
                next_priority += 1
        elif pspec.delivery_mode == "INNER_PLANE" and context.stackup.copper_layer_count >= 4:
            # 4L+ board: dedicate INNER_2 (layer 16) to power plane with 20H extra pullback!
            # Add a native NO_POURS keepout on Layer 16 over exposed-pad GND switching/power ICs
            # (e.g. RT8289GSP / MP1584EN SOIC-8EP with footprint-embedded thermal vias) to improve
            # EMI isolation and prevent inner-plane thermal-via clearance violations!
            inset_20h = profile.mechanical.pour_board_inset_mm + profile.mechanical.inner_power_20h_extra_inset_mm
            inner_poly = board_poly.buffer(-inset_20h)
            for c_ep in context.components:
                if c_ep.category_hint != "POWER_IC" or c_ep.designator not in legalized.placements:
                    continue
                has_gnd_ep = any(
                    p.net
                    and p.net.upper() == "GND"
                    and (
                        p.pad_number.upper() in {"9", "EP", "PAD", "EPAD", "GND_EP"}
                        or (p.pad_width_mm and p.pad_height_mm and p.pad_width_mm >= 2.0 and p.pad_height_mm >= 2.0)
                    )
                    for p in c_ep.pins
                )
                if has_gnd_ep:
                    ep_pl = legalized.placements[c_ep.designator]
                    ep_ko = ep_pl.body_polygon.buffer(0.45, join_style="mitre").intersection(inner_poly)
                    if isinstance(ep_ko, Polygon) and not ep_ko.is_empty:
                        bundle.crystal_keepouts.append(
                            KeepoutZoneSpec(
                                name=f"_ZP_EP_INNER_NOPOUR_{c_ep.designator}",
                                layer_id=16,
                                rule_types=[7],  # NO_POURS on INNER_2
                                polygon_mm=_poly_to_coords(ep_ko),
                            )
                        )
            if isinstance(inner_poly, Polygon) and not inner_poly.is_empty:
                bundle.local_power_pours.append(
                    LocalPourSpec(
                        name=f"_ZP_INNER_PWR_{pspec.net_name}",
                        net=pspec.net_name,
                        layer_id=16,  # INNER_2
                        priority=next_priority,
                        polygon_mm=_poly_to_coords(inner_poly),
                        pad_connection_mode=pspec.pad_connection_mode,
                    )
                )
                next_priority += 1

                # Drop dedicated short vertical plane-drop vias from every SMD pad on this INNER_PLANE power net
                # straight down to INNER_2 (layer 16) so the router never wastes surface area drawing +5V spiderwebs!
                pwr_drop_vias: list[ViaSpec] = []
                for c_pwr in context.components:
                    if c_pwr.designator not in legalized.placements:
                        continue
                    pl_pwr = legalized.placements[c_pwr.designator]
                    p_layer_id = 2 if pl_pwr.layer == "BOTTOM" else 1
                    for pp in c_pwr.pins:
                        if pp.net != pspec.net_name or pp.is_through_hole:
                            continue
                        ppt = pl_pwr.pin_world_coords.get(pp.pad_number)
                        if not ppt:
                            continue
                        # Outward direction away from component body center
                        ox = ppt[0] - pl_pwr.x_mm
                        oy = ppt[1] - pl_pwr.y_mm
                        base_ang_p = math.atan2(oy, ox) if math.hypot(ox, oy) > 0.05 else 0.0
                        placed_pdrop = False
                        for r_off in (0.95, 1.25, 1.55, 1.90, 2.25):
                            for k in range(16):
                                step = ((k + 1) // 2) * (1 if k % 2 == 1 else -1) if k > 0 else 0
                                ang = base_ang_p + step * (math.pi / 8.0)
                                vx = ppt[0] + r_off * math.cos(ang)
                                vy = ppt[1] + r_off * math.sin(ang)
                                if not inner_poly.contains(Point(vx, vy)):
                                    continue
                                if _is_via_clear(
                                    vx,
                                    vy,
                                    via_r,
                                    safe_via_board,
                                    hole_obs,
                                    pad_obs,
                                    bundle.stage1_vias + bundle.crystal_fence_vias + pwr_drop_vias,
                                    crystal_no_pour_polys,
                                    min_via_spacing,
                                ) and _is_stub_clear_of_other_pads(
                                    ppt,
                                    (vx, vy),
                                    p_layer_id,
                                    pspec.net_name,
                                    exact_pad_boxes,
                                    stub_clear_radius_mm=0.14,
                                ):
                                    vs_p = ViaSpec(
                                        net=pspec.net_name,
                                        x_mm=round(vx, 4),
                                        y_mm=round(vy, 4),
                                        drill_mm=via_h,
                                        diameter_mm=via_d,
                                        via_type=0,  # VIA
                                        role="INNER_PLANE_DROP",
                                        stub_from_mm=(round(ppt[0], 4), round(ppt[1], 4)),
                                        stub_layer_id=p_layer_id,
                                    )
                                    pwr_drop_vias.append(vs_p)
                                    bundle.stage1_vias.append(vs_p)
                                    placed_pdrop = True
                                    break
                            if placed_pdrop:
                                break

    # ---------------- 4. Board Perimeter & Open-Area SUTURE Stitching Via Candidates ----------------
    if profile.routing_and_vias.enable_board_stitching_vias:
        comp_body_blockers = [pl.body_polygon.buffer(0.6) for pl in legalized.placements.values()]
        all_blockers = crystal_no_pour_polys + comp_body_blockers
        pitch = max(3.5, profile.routing_and_vias.stitching_via_pitch_mm)
        perim_inset = board_poly.buffer(-1.8)
        placed_all = list(bundle.stage1_vias) + list(bundle.crystal_fence_vias)

        # Perimeter stitching ring
        if isinstance(perim_inset, Polygon) and not perim_inset.is_empty:
            ring = perim_inset.exterior
            n_ring = max(8, int(round(ring.length / pitch)))
            for i in range(n_ring):
                pt = ring.interpolate((i / n_ring) * ring.length)
                if _is_via_clear(
                    pt.x,
                    pt.y,
                    via_r,
                    safe_via_board,
                    hole_obs,
                    pad_obs,
                    placed_all,
                    all_blockers,
                    max(min_via_spacing, pitch * 0.65),
                ):
                    vs = ViaSpec(
                        net="GND",
                        x_mm=round(pt.x, 4),
                        y_mm=round(pt.y, 4),
                        drill_mm=via_h,
                        diameter_mm=via_d,
                        via_type=2,  # SUTURE
                        role="BOARD_STITCH",
                    )
                    bundle.stitching_via_candidates.append(vs)
                    placed_all.append(vs)

        # Interior sparse open-copper grid
        bx = context.board.bbox_mm
        gx = bx.min_x + pitch
        while gx < bx.max_x - 2.5:
            gy = bx.min_y + pitch
            while gy < bx.max_y - 2.5:
                if _is_via_clear(
                    gx,
                    gy,
                    via_r,
                    safe_via_board,
                    hole_obs,
                    pad_obs,
                    placed_all,
                    all_blockers,
                    max(min_via_spacing, pitch * 0.65),
                ):
                    vs = ViaSpec(
                        net="GND",
                        x_mm=round(gx, 4),
                        y_mm=round(gy, 4),
                        drill_mm=via_h,
                        diameter_mm=via_d,
                        via_type=2,  # SUTURE
                        role="BOARD_STITCH",
                    )
                    bundle.stitching_via_candidates.append(vs)
                    placed_all.append(vs)
                gy += pitch
            gx += pitch

    return bundle
