"""Generic exact-OBB octilinear & coupled twin-rail differential pair router (`route-pair` / `tune-pair`).

Promotes the battle-tested geometry invariants from V3.1 into `src/` with ALL root-cause fixes:
  1. Zero hardcoded board dimensions: exact outline polygon derived from `BoardContext` / live geometry.
  2. Exact `POLYGON` pad parsing filtering command tokens (`'L'`, etc.).
  3. Per-net collision checks (`{net_p}` vs `{net_n}`) — never merges P/N in final verification or via snaps.
  4. Never drops vias inside ANY same-net `layer: 12` through-hole pad (prevents `Hole vs Hole` DRC).
  5. Footprint-embedded NPTH hole support (explicit `--npth-file` or live DRC feedback loop).
  6. Three algorithmic upgrades fixing 34/36 V3.1 `ASTAR_PAIR` fallbacks:
     - Multi-direction pad-escape pull vectors (orthogonal/octilinear fan-out instead of blind diagonal);
     - Automatic `5.0 mil -> 2.5 mil` fine-grid retry for tight 0.4–0.5 mm QFN / Type-C corridors;
     - Minimal symmetric 2-via crossover swap when P/N polarity reverses between endpoints, keeping the
       entire trunk tightly coupled at target `width/gap`!
  7. Default `strict=True`: NEVER silently falls back to uncoupled single-ended routing. When blocked,
     returns structured `{reason, blocker_net, blocker_pos_mm, tried_layers}` so the calling AI model
     can reason and choose (nudge passive, swap layer, reorder, or explicitly opt into `allow_fallback`).
"""

from __future__ import annotations

import heapq
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from shapely import contains_xy
from shapely.geometry import LineString, Point, Polygon

from src.bridge.lceda_cli import LcedaCli
from src.bridge.units import mm_to_mil
from src.engine.exoskeleton import _check_mutation_target_policy, _resolve_active_alias, open_mutation_target
from src.schemas.board_context import BoardContext

_DIRS_8 = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]
_DIR_LEN = [1.0, math.sqrt(2.0), 1.0, math.sqrt(2.0), 1.0, math.sqrt(2.0), 1.0, math.sqrt(2.0)]


def pad_polygon_mil(pad: dict[str, Any]) -> Polygon:
    """Build exact rotated Shapely polygon (mil) for RECT/OVAL/ELLIPSE/POLYGON JLCEDA pads."""
    x, y = float(pad["x"]), float(pad["y"])
    rot = float(pad.get("rot", 0.0) or 0.0)
    spec = pad.get("pad") or ["ELLIPSE", 20.0, 20.0]
    shape = str(spec[0]).upper() if spec else "ELLIPSE"
    if shape == "RECT" and len(spec) >= 3:
        w, h = float(spec[1]), float(spec[2])
        hw, hh = w * 0.5, h * 0.5
        rc, rs = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        return Polygon([(x + ux * rc - uy * rs, y + ux * rs + uy * rc) for ux, uy in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))])
    if shape in ("OVAL", "ELLIPSE") and len(spec) >= 3:
        w, h = float(spec[1]), float(spec[2])
        if shape == "ELLIPSE" and abs(w - h) < 0.5:
            return Point(x, y).buffer(w * 0.5, quad_segs=8)
        rc, rs = math.cos(math.radians(rot)), math.sin(math.radians(rot))
        if w >= h:
            r = h * 0.5
            d = max(0.0, (w - h) * 0.5)
            return LineString([(x - d * rc, y - d * rs), (x + d * rc, y + d * rs)]).buffer(r, quad_segs=6)
        r = w * 0.5
        d = max(0.0, (h - w) * 0.5)
        return LineString([(x + d * rs, y - d * rc), (x - d * rs, y + d * rc)]).buffer(r, quad_segs=6)
    if shape == "POLYGON" and len(spec) >= 2 and isinstance(spec[1], list):
        raw = [tok for tok in spec[1] if isinstance(tok, (int, float))]
        pts = [(float(raw[i]), float(raw[i + 1])) for i in range(0, len(raw) - 1, 2)]
        if len(pts) >= 3:
            return Polygon(pts).buffer(0)
    w = float(spec[1]) if len(spec) >= 2 else 20.0
    return Point(x, y).buffer(w * 0.5, quad_segs=8)


def _pt_to_seg_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _seg_dist(a1: tuple[float, float], a2: tuple[float, float], b1: tuple[float, float], b2: tuple[float, float]) -> float:
    return LineString([a1, a2]).distance(LineString([b1, b2]))


def _simplify_path(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return list(pts)
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        ax, ay = out[-1]
        bx, by = pts[i]
        cx, cy = pts[i + 1]
        v1x, v1y = bx - ax, by - ay
        v2x, v2y = cx - bx, cy - by
        if abs(v1x * v2y - v1y * v2x) < 1e-4 and (v1x * v2x + v1y * v2y) > 0:
            continue
        out.append((bx, by))
    out.append(pts[-1])
    return out


def _offset_polyline(pts: list[tuple[float, float]], offset: float) -> list[tuple[float, float]]:
    pts = _simplify_path(pts)
    n = len(pts)
    if n < 2:
        return list(pts)
    normals: list[tuple[float, float]] = []
    for i in range(n - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        seg_l = math.hypot(dx, dy)
        normals.append((0.0, 0.0) if seg_l < 1e-6 else (-dy / seg_l, dx / seg_l))
    out = [(pts[0][0] + normals[0][0] * offset, pts[0][1] + normals[0][1] * offset)]
    for i in range(1, n - 1):
        n1, n2 = normals[i - 1], normals[i]
        mx, my = n1[0] + n2[0], n1[1] + n2[1]
        m2 = mx * mx + my * my
        if m2 < 1e-6:
            out.append((pts[i][0] + n1[0] * offset, pts[i][1] + n1[1] * offset))
        else:
            denom = n1[0] * mx + n1[1] * my
            scale = offset / denom if abs(denom) > 0.2 else offset / math.sqrt(m2)
            if abs(scale * math.sqrt(m2)) > abs(offset) * 1.8:
                scale = math.copysign(abs(offset) * 1.4 / math.sqrt(m2), scale)
            out.append((pts[i][0] + mx * scale, pts[i][1] + my * scale))
    out.append((pts[-1][0] + normals[-1][0] * offset, pts[-1][1] + normals[-1][1] * offset))
    return out


def _board_polygon_from_context(context: BoardContext | None, live_geom: dict[str, Any] | None = None) -> Polygon:
    if live_geom and live_geom.get("outlineMil"):
        pts = [(float(p[0]), float(p[1])) for p in live_geom["outlineMil"]]
        if len(pts) >= 3:
            poly = Polygon(pts).buffer(0)
            if not poly.is_empty and poly.area > 100.0:
                return poly
    if context is not None and len(context.board.outline_polygon_mm) >= 3:
        pts = [(mm_to_mil(x), mm_to_mil(y)) for x, y in context.board.outline_polygon_mm]
        poly = Polygon(pts).buffer(0)
        if not poly.is_empty and poly.area > 100.0:
            return poly
    # Safe bounding-box fallback from components
    xs: list[float] = []
    ys: list[float] = []
    for c in (live_geom or {}).get("comps", []):
        xs.append(float(c["x"]))
        ys.append(float(c["y"]))
    if xs and ys:
        return Polygon([
            (min(xs) - 200, min(ys) - 200),
            (max(xs) + 200, min(ys) - 200),
            (max(xs) + 200, max(ys) + 200),
            (min(xs) - 200, max(ys) + 200),
        ])
    return Polygon([(0, 0), (4000, 0), (4000, 4000), (0, 4000)])


@dataclass
class BoardScene:
    comps: dict[str, dict[str, Any]]
    pads: list[dict[str, Any]]
    vias: list[dict[str, Any]]
    segs: list[dict[str, Any]]
    board_poly: Polygon
    _safe_board_cache: dict[float, Polygon]

    @classmethod
    def from_live(
        cls,
        live_geom: dict[str, Any],
        *,
        context: BoardContext | None = None,
        npth_holes_mil: list[tuple[float, float, float]] | None = None,
    ) -> "BoardScene":
        comps: dict[str, dict[str, Any]] = {}
        pads: list[dict[str, Any]] = []
        for c in live_geom.get("comps", []):
            comps[c["des"]] = c
            for p in c.get("pins", []):
                rec = dict(p)
                rec["des"] = c["des"]
                rec["poly"] = pad_polygon_mil(p)
                pads.append(rec)
        for sp in live_geom.get("standalone", []):
            rec = dict(sp)
            rec["des"] = "_STANDALONE_"
            rec["poly"] = pad_polygon_mil(sp)
            pads.append(rec)
        for hx, hy, hr in npth_holes_mil or []:
            pads.append(
                {
                    "des": "_NPTH_",
                    "num": "H",
                    "net": "_NPTH_",
                    "x": float(hx),
                    "y": float(hy),
                    "layer": 12,
                    "rot": 0.0,
                    "pad": ["ELLIPSE", float(hr) * 2.0, float(hr) * 2.0],
                    "hole": ["ROUND", float(hr) * 2.0],
                    "poly": Point(float(hx), float(hy)).buffer(float(hr), quad_segs=8),
                }
            )
        vias = [dict(v) for v in live_geom.get("vias", [])]
        segs = [dict(s) for s in live_geom.get("lines", [])]
        poly = _board_polygon_from_context(context, live_geom)
        return cls(comps=comps, pads=pads, vias=vias, segs=segs, board_poly=poly, _safe_board_cache={})

    def pad_of(self, des: str, num: str) -> dict[str, Any]:
        for p in self.comps[des]["pins"]:
            if str(p["num"]) == str(num):
                return {**p, "des": des, "poly": pad_polygon_mil(p), "x": float(p["x"]), "y": float(p["y"])}
        raise KeyError(f"Pad {des}.{num} not found")

    def add_npth_keepout(self, x_mil: float, y_mil: float, radius_mil: float = 17.0) -> None:
        self.pads.append(
            {
                "des": "_NPTH_",
                "num": "H",
                "net": "_NPTH_",
                "x": float(x_mil),
                "y": float(y_mil),
                "layer": 12,
                "rot": 0.0,
                "pad": ["ELLIPSE", radius_mil * 2.0, radius_mil * 2.0],
                "hole": ["ROUND", radius_mil * 2.0],
                "poly": Point(x_mil, y_mil).buffer(radius_mil, quad_segs=8),
            }
        )

    def _safe_board(self, margin: float) -> Polygon:
        key = round(float(margin), 2)
        if key not in self._safe_board_cache:
            eroded = self.board_poly.buffer(-key)
            self._safe_board_cache[key] = eroded if not eroded.is_empty else self.board_poly
        return self._safe_board_cache[key]

    def inside_board(self, x: float, y: float, margin: float = 14.0) -> bool:
        return bool(self._safe_board(margin).covers(Point(x, y)))

    def first_seg_blocker(
        self,
        net: str,
        layer: int,
        p1: tuple[float, float],
        p2: tuple[float, float],
        width: float,
        *,
        allowed_nets: set[str] | None = None,
        pad_clr: float = 5.2,
        track_clr: float = 4.6,
        via_clr: float = 5.2,
        board_margin: float = 14.0,
    ) -> dict[str, Any] | None:
        """Return `None` if clear, otherwise exact blocker dict `{kind, net, pos_mm, detail}`."""
        if not self.inside_board(p1[0], p1[1], board_margin) or not self.inside_board(p2[0], p2[1], board_margin):
            bx = p1 if not self.inside_board(p1[0], p1[1], board_margin) else p2
            return {"kind": "BOARD_EDGE", "net": "", "pos_mm": (round(bx[0] * 0.0254, 2), round(bx[1] * 0.0254, 2)), "detail": "outside board margin"}
        skip_nets = allowed_nets if allowed_nets is not None else {net}
        ls = LineString([p1, p2])
        minx, miny, maxx, maxy = ls.bounds
        hw = width * 0.5
        pad_lim = hw + pad_clr
        trk_lim_base = hw + track_clr
        via_lim = hw + via_clr

        for pd in self.pads:
            if pd["net"] in skip_nets:
                continue
            pl = int(pd["layer"])
            if pl != 12 and pl != layer:
                continue
            bx0, by0, bx1, by1 = pd["poly"].bounds
            if bx1 < minx - pad_lim or bx0 > maxx + pad_lim or by1 < miny - pad_lim or by0 > maxy + pad_lim:
                continue
            if ls.distance(pd["poly"]) < pad_lim:
                return {
                    "kind": "PAD",
                    "net": str(pd.get("net") or ""),
                    "designator": f"{pd.get('des', '?')}.{pd.get('num', '?')}",
                    "pos_mm": (round(float(pd["x"]) * 0.0254, 2), round(float(pd["y"]) * 0.0254, 2)),
                    "layer": layer,
                }
        for v in self.vias:
            if v["net"] in skip_nets:
                continue
            r = float(v["d"]) * 0.5
            vx, vy = float(v["x"]), float(v["y"])
            if vx < minx - via_lim - r or vx > maxx + via_lim + r or vy < miny - via_lim - r or vy > maxy + via_lim + r:
                continue
            if _pt_to_seg_dist(vx, vy, p1[0], p1[1], p2[0], p2[1]) < via_lim + r:
                return {
                    "kind": "VIA",
                    "net": str(v.get("net") or ""),
                    "pos_mm": (round(vx * 0.0254, 2), round(vy * 0.0254, 2)),
                    "layer": layer,
                }
        for s in self.segs:
            if int(s["layer"]) != layer or s["net"] in skip_nets:
                continue
            lim = trk_lim_base + float(s["w"]) * 0.5
            sx0, sx1 = (s["x1"], s["x2"]) if s["x1"] <= s["x2"] else (s["x2"], s["x1"])
            sy0, sy1 = (s["y1"], s["y2"]) if s["y1"] <= s["y2"] else (s["y2"], s["y1"])
            if sx1 < minx - lim or sx0 > maxx + lim or sy1 < miny - lim or sy0 > maxy + lim:
                continue
            if _seg_dist(p1, p2, (float(s["x1"]), float(s["y1"])), (float(s["x2"]), float(s["y2"]))) < lim:
                mx, my = 0.5 * (float(s["x1"]) + float(s["x2"])), 0.5 * (float(s["y1"]) + float(s["y2"]))
                return {"kind": "TRACK", "net": str(s.get("net") or ""), "pos_mm": (round(mx * 0.0254, 2), round(my * 0.0254, 2)), "layer": layer}
        return None

    def seg_clear(self, net: str, layer: int, p1: tuple[float, float], p2: tuple[float, float], width: float, **kw: Any) -> bool:
        return self.first_seg_blocker(net, layer, p1, p2, width, **kw) is None

    def via_clear(
        self,
        net: str,
        x: float,
        y: float,
        dia: float = 16.0,
        *,
        allowed_nets: set[str] | None = None,
        pad_clr: float = 5.3,
        track_clr: float = 5.3,
        via_clr: float = 10.5,
        board_margin: float = 18.0,
    ) -> bool:
        """Check via clearance across ALL vias (same-net included) to respect `holeToHole >= 10 mil`."""
        if not self.inside_board(x, y, board_margin):
            return False
        skip_nets = allowed_nets if allowed_nets is not None else {net}
        r = dia * 0.5
        pt = Point(x, y)
        pad_lim = r + pad_clr
        for pd in self.pads:
            is_th = int(pd["layer"]) == 12
            if pd["net"] in skip_nets and not is_th:
                continue
            bx0, by0, bx1, by1 = pd["poly"].bounds
            if bx1 < x - pad_lim or bx0 > x + pad_lim or by1 < y - pad_lim or by0 > y + pad_lim:
                continue
            if is_th and pd["net"] in skip_nets:
                # Never drop a via inside/touching ANY same-net through-hole pad (Hole vs Hole DRC!)
                if pt.distance(pd["poly"]) < r + 5.0:
                    return False
            elif pt.distance(pd["poly"]) < pad_lim:
                return False
        for v in self.vias:
            # Enforce hole-to-hole / annular clearance against ALL vias, including same-net vias.
            if math.hypot(x - float(v["x"]), y - float(v["y"])) < r + float(v["d"]) * 0.5 + via_clr:
                return False
        for s in self.segs:
            if s["net"] in skip_nets:
                continue
            if _pt_to_seg_dist(x, y, float(s["x1"]), float(s["y1"]), float(s["x2"]), float(s["y2"])) < r + float(s["w"]) * 0.5 + track_clr:
                return False
        return True

    def add_seg(self, net: str, layer: int, p1: tuple[float, float], p2: tuple[float, float], width: float = 5.0) -> None:
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 0.05:
            return
        self.segs.append(
            {
                "net": net,
                "layer": int(layer),
                "x1": round(float(p1[0]), 3),
                "y1": round(float(p1[1]), 3),
                "x2": round(float(p2[0]), 3),
                "y2": round(float(p2[1]), 3),
                "w": float(width),
            }
        )

    def add_via(self, net: str, x: float, y: float, hole: float = 8.0, dia: float = 16.0) -> None:
        self.vias.append({"net": net, "x": round(float(x), 3), "y": round(float(y), 3), "h": float(hole), "d": float(dia)})

    def net_length(self, net: str) -> float:
        return sum(math.hypot(float(s["x2"]) - float(s["x1"]), float(s["y2"]) - float(s["y1"])) for s in self.segs if s["net"] == net)


def astar_single(
    scene: BoardScene,
    net: str,
    start: tuple[float, float],
    goal: tuple[float, float],
    *,
    width: float = 5.0,
    allowed_layers: tuple[int, ...] = (1, 2),
    start_layer: int = 1,
    goal_layer: int = 1,
    pitch: float = 5.0,
    bbox_pad: float = 350.0,
    pad_clr: float = 5.2,
    track_clr: float = 4.4,
    via_clr: float = 10.5,
    via_dia: float = 16.0,
    via_hole: float = 8.0,
    via_cost: float = 65.0,
    max_expansions: int = 90000,
    allow_vias: bool = True,
    prefer_layer: int | None = None,
    layer_penalty: float = 0.0,
) -> tuple[list[tuple[int, float, float]], list[tuple[float, float]]] | None:
    """Fast bounded octilinear A* with exact OBB clearance & TH-pad via protection."""
    bminx, bminy, bmaxx, bmaxy = scene.board_poly.bounds
    minx = max(bminx, min(start[0], goal[0]) - bbox_pad)
    maxx = min(bmaxx, max(start[0], goal[0]) + bbox_pad)
    miny = max(bminy, min(start[1], goal[1]) - bbox_pad)
    maxy = min(bmaxy, max(start[1], goal[1]) + bbox_pad)

    nx = max(2, int(math.ceil((maxx - minx) / pitch)) + 1)
    ny = max(2, int(math.ceil((maxy - miny) / pitch)) + 1)
    layer_idx_map = {lid: i for i, lid in enumerate(allowed_layers)}
    nl = len(allowed_layers)
    blocked = np.zeros((nl, ny, nx), dtype=bool)
    via_blocked = np.zeros((ny, nx), dtype=bool)

    xs = minx + np.arange(nx) * pitch
    ys = miny + np.arange(ny) * pitch
    xx, yy = np.meshgrid(xs, ys)
    safe_poly = scene._safe_board(15.0)
    edge_bad = ~contains_xy(safe_poly, xx, yy)
    blocked[:, edge_bad] = True
    via_blocked |= edge_bad

    hw = width * 0.5
    trk_inf = hw + pad_clr
    via_inf = via_dia * 0.5 + pad_clr
    s_trk_inf = hw + track_clr

    def mark_poly(arr: np.ndarray, poly: Polygon, inf: float) -> None:
        p = poly.buffer(inf, quad_segs=3) if inf > 0 else poly
        bx0, by0, bx1, by1 = p.bounds
        if bx1 < minx or bx0 > maxx or by1 < miny or by0 > maxy:
            return
        ix0 = max(0, int(math.floor((bx0 - minx) / pitch)))
        ix1 = min(nx - 1, int(math.ceil((bx1 - minx) / pitch)))
        iy0 = max(0, int(math.floor((by0 - miny) / pitch)))
        iy1 = min(ny - 1, int(math.ceil((by1 - miny) / pitch)))
        if ix0 > ix1 or iy0 > iy1:
            return
        arr[iy0:iy1 + 1, ix0:ix1 + 1] |= contains_xy(p, xx[iy0:iy1 + 1, ix0:ix1 + 1], yy[iy0:iy1 + 1, ix0:ix1 + 1])

    for pd in scene.pads:
        pl = int(pd["layer"])
        if pd["net"] == net:
            if pl == 12:
                mark_poly(via_blocked, pd["poly"], via_dia * 0.5 + 5.0)
            continue
        mark_poly(via_blocked, pd["poly"], via_inf)
        for li, lid in enumerate(allowed_layers):
            if pl == 12 or pl == lid:
                mark_poly(blocked[li], pd["poly"], trk_inf)

    for v in scene.vias:
        if v["net"] == net:
            continue
        vp = Point(float(v["x"]), float(v["y"])).buffer(float(v["d"]) * 0.5, quad_segs=5)
        mark_poly(via_blocked, vp, via_dia * 0.5 + via_clr)
        for li in range(nl):
            mark_poly(blocked[li], vp, hw + pad_clr)

    for s in scene.segs:
        if s["net"] == net:
            continue
        sp = LineString([(float(s["x1"]), float(s["y1"])), (float(s["x2"]), float(s["y2"]))]).buffer(float(s["w"]) * 0.5, quad_segs=2)
        mark_poly(via_blocked, sp, via_dia * 0.5 + 5.2)
        li = layer_idx_map.get(int(s["layer"]))
        if li is not None:
            mark_poly(blocked[li], sp, s_trk_inf)

    def to_grid(pt: tuple[float, float]) -> tuple[int, int]:
        return (
            max(0, min(nx - 1, round((pt[0] - minx) / pitch))),
            max(0, min(ny - 1, round((pt[1] - miny) / pitch))),
        )

    def to_world(ix: int, iy: int) -> tuple[float, float]:
        return (minx + ix * pitch, miny + iy * pitch)

    sli, gli = layer_idx_map[start_layer], layer_idx_map[goal_layer]
    six, siy = to_grid(start)
    gix, giy = to_grid(goal)

    for ix, iy, li in ((six, siy, sli), (gix, giy, gli)):
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                nx_, ny_ = ix + dx, iy + dy
                if 0 <= nx_ < nx and 0 <= ny_ < ny:
                    wp = to_world(nx_, ny_)
                    if scene.seg_clear(net, allowed_layers[li], wp, wp, width, pad_clr=max(4.5, pad_clr - 0.3), track_clr=max(4.0, track_clr - 0.2), via_clr=max(4.5, pad_clr - 0.3)):
                        blocked[li, ny_, nx_] = False

    if sli == gli and scene.seg_clear(net, start_layer, start, goal, width, pad_clr=pad_clr, track_clr=track_clr, via_clr=pad_clr):
        return ([(start_layer, start[0], start[1]), (goal_layer, goal[0], goal[1])], [])

    def heur(ix: int, iy: int, li: int) -> float:
        dx, dy = abs(ix - gix), abs(iy - giy)
        return (dx + dy + (math.sqrt(2.0) - 2.0) * min(dx, dy)) * pitch + (via_cost if li != gli else 0.0)

    g_score: dict[tuple[int, int, int], float] = {(sli, six, siy): 0.0}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {(sli, six, siy): None}
    pq: list[tuple[float, float, int, int, int]] = [(heur(six, siy, sli), 0.0, sli, six, siy)]
    closed: set[tuple[int, int, int]] = set()
    expansions = 0

    while pq and expansions < max_expansions:
        _f, g, li, ix, iy = heapq.heappop(pq)
        key = (li, ix, iy)
        if key in closed:
            continue
        closed.add(key)
        expansions += 1
        if key == (gli, gix, giy) or (
            li == gli
            and max(abs(ix - gix), abs(iy - giy)) <= 1
            and scene.seg_clear(net, goal_layer, to_world(ix, iy), goal, width, pad_clr=pad_clr, track_clr=track_clr, via_clr=pad_clr)
        ):
            raw_path: list[tuple[int, int, int]] = []
            cur: tuple[int, int, int] | None = key
            while cur is not None:
                raw_path.append(cur)
                cur = parent[cur]
            raw_path.reverse()
            nodes = [(allowed_layers[s[0]], to_world(s[1], s[2])[0], to_world(s[1], s[2])[1]) for s in raw_path]
            nodes[0] = (start_layer, start[0], start[1])
            nodes[-1] = (goal_layer, goal[0], goal[1])
            vias = [(nodes[i][1], nodes[i][2]) for i in range(1, len(nodes)) if nodes[i][0] != nodes[i - 1][0]]
            return (nodes, vias)

        lid = allowed_layers[li]
        l_pen = layer_penalty if (prefer_layer is not None and lid != prefer_layer) else 0.0
        for d_idx, (dx, dy) in enumerate(_DIRS_8):
            nx_, ny_ = ix + dx, iy + dy
            if not (0 <= nx_ < nx and 0 <= ny_ < ny) or blocked[li, ny_, nx_]:
                continue
            nk = (li, nx_, ny_)
            if nk in closed:
                continue
            ng = g + _DIR_LEN[d_idx] * pitch + l_pen
            pk = parent[key]
            if pk is not None and pk[0] == li and (ix - pk[1], iy - pk[2]) != (dx, dy):
                ng += 0.8
            if ng < g_score.get(nk, 1e18):
                g_score[nk] = ng
                parent[nk] = key
                heapq.heappush(pq, (ng + heur(nx_, ny_, li), ng, li, nx_, ny_))

        if allow_vias and not via_blocked[iy, ix]:
            for nli in range(nl):
                if nli == li or blocked[nli, iy, ix]:
                    continue
                nk = (nli, ix, iy)
                if nk in closed:
                    continue
                ng = g + via_cost
                if ng < g_score.get(nk, 1e18):
                    g_score[nk] = ng
                    parent[nk] = key
                    heapq.heappush(pq, (ng + heur(ix, iy, nli), ng, nli, ix, iy))

    return None


def commit_path(
    scene: BoardScene,
    net: str,
    nodes: list[tuple[int, float, float]],
    vias: list[tuple[float, float]],
    width: float = 5.0,
    via_hole: float = 8.0,
    via_dia: float = 16.0,
) -> None:
    if not nodes:
        return
    run_layer = nodes[0][0]
    run_pts = [(nodes[0][1], nodes[0][2])]
    for ly, x, y in nodes[1:]:
        if ly != run_layer:
            simp = _simplify_path(run_pts)
            for j in range(len(simp) - 1):
                scene.add_seg(net, run_layer, simp[j], simp[j + 1], width)
            run_layer = ly
            run_pts = [(x, y)]
        else:
            run_pts.append((x, y))
    simp = _simplify_path(run_pts)
    for j in range(len(simp) - 1):
        scene.add_seg(net, run_layer, simp[j], simp[j + 1], width)
    for vx, vy in vias:
        scene.add_via(net, vx, vy, hole=via_hole, dia=via_dia)


def _pad_has_layer(scene: BoardScene, net_nm: str, pt: tuple[float, float], target_ly: int) -> bool:
    for pd in scene.pads:
        if pd["net"] == net_nm and math.hypot(float(pd["x"]) - pt[0], float(pd["y"]) - pt[1]) < 3.0:
            pl = int(pd["layer"])
            return pl == 12 or pl == target_ly
    return True


def _pad_escape_axes(p_pt: tuple[float, float], n_pt: tuple[float, float], ux: float, uy: float) -> list[tuple[float, float]]:
    """Return candidate unit escape vectors: axis perpendicular to pad pair first, then span direction."""
    pdx, pdy = n_pt[0] - p_pt[0], n_pt[1] - p_pt[1]
    plen = math.hypot(pdx, pdy)
    cands: list[tuple[float, float]] = [(ux, uy)]
    if plen > 1.0:
        nx, ny = -pdy / plen, pdx / plen
        if nx * ux + ny * uy < 0:
            nx, ny = -nx, -ny
        # Perpendicular to pad row is the cleanest real-PCB escape!
        cands.insert(0, (nx, ny))
    # Add pure cardinal axis nearest to (ux, uy)
    if abs(ux) >= abs(uy):
        cands.append((1.0 if ux >= 0 else -1.0, 0.0))
    else:
        cands.append((0.0, 1.0 if uy >= 0 else -1.0))
    return cands


def _crossover_underpass(
    scene: BoardScene,
    net_n: str,
    main_layer: int,
    alt_layer: int,
    anchor: tuple[float, float],
    target: tuple[float, float],
    *,
    width: float,
    pad_clr: float,
    track_clr: float,
    via_clr: float,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Drop net_n briefly to `alt_layer` with 2 safe vias so P/N cleanly swap sides without losing trunk coupling."""
    dx, dy = target[0] - anchor[0], target[1] - anchor[1]
    dist = math.hypot(dx, dy)
    if dist < 24.0:
        return None
    vx1, vy1 = anchor[0], anchor[1]
    vx2, vy2 = target[0], target[1]
    if not scene.via_clear(net_n, vx1, vy1, 16.0, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
        return None
    if not scene.via_clear(net_n, vx2, vy2, 16.0, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
        return None
    if math.hypot(vx2 - vx1, vy2 - vy1) < 26.5:
        return None
    if not scene.seg_clear(net_n, alt_layer, (vx1, vy1), (vx2, vy2), width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr):
        return None
    return ((vx1, vy1), (vx2, vy2))


def route_coupled_pair(
    scene: BoardScene,
    net_p: str,
    net_n: str,
    p_start: tuple[float, float],
    n_start: tuple[float, float],
    p_goal: tuple[float, float],
    n_goal: tuple[float, float],
    *,
    width: float = 5.0,
    gap: float = 5.0,
    allowed_layers: tuple[int, ...] = (1, 2),
    pitch_candidates: tuple[float, ...] = (5.0, 2.5),
    bbox_pad: float = 380.0,
    pad_clr: float = 5.1,
    track_clr: float = 4.6,
    via_clr: float = 10.5,
    via_cost: float = 70.0,
    prefer_layer: int | None = 1,
    max_expansions: int = 90000,
    allow_crossover_via: bool = True,
    strict: bool = True,
) -> dict[str, Any]:
    """Route a twin-rail coupled differential pair. Default `strict=True` NEVER silently falls back to uncoupled A*."""
    half_cc = (width + gap) * 0.5
    ribbon_w = width * 2.0 + gap
    cs = ((p_start[0] + n_start[0]) * 0.5, (p_start[1] + n_start[1]) * 0.5)
    cg = ((p_goal[0] + n_goal[0]) * 0.5, (p_goal[1] + n_goal[1]) * 0.5)
    dx_all, dy_all = cg[0] - cs[0], cg[1] - cs[1]
    dist_all = max(1.0, math.hypot(dx_all, dy_all))
    ux, uy = dx_all / dist_all, dy_all / dist_all
    nx_u, ny_u = -uy, ux

    sp_side = (p_start[0] - cs[0]) * nx_u + (p_start[1] - cs[1]) * ny_u
    gp_side = (p_goal[0] - cg[0]) * nx_u + (p_goal[1] - cg[1]) * ny_u
    polarity_reversed = (sp_side * gp_side) < -1.0

    s_sep = math.hypot(p_start[0] - n_start[0], p_start[1] - n_start[1])
    g_sep = math.hypot(p_goal[0] - n_goal[0], p_goal[1] - n_goal[1])
    base_s_pull = min(70.0, max(12.0, s_sep * 0.65))
    base_g_pull = min(70.0, max(12.0, g_sep * 0.65))

    s_axes = _pad_escape_axes(p_start, n_start, ux, uy)
    g_axes = [(-ax, -ay) for ax, ay in _pad_escape_axes(p_goal, n_goal, ux, uy)]

    last_blocker: dict[str, Any] | None = None
    failure_reasons: list[str] = []

    def try_commit_pair_on_layer(
        lid: int,
        c0: tuple[float, float],
        c1: tuple[float, float],
        pitch: float,
        *,
        swap_at_goal: bool = False,
    ) -> bool:
        nonlocal last_blocker
        if math.hypot(c1[0] - c0[0], c1[1] - c0[1]) < 4.0:
            c0, c1 = cs, cg

        p_sign = 1.0 if (sp_side >= 0) else -1.0
        n_sign = -p_sign
        need_s_via = not (_pad_has_layer(scene, net_p, p_start, lid) and _pad_has_layer(scene, net_n, n_start, lid))
        need_g_via = not (_pad_has_layer(scene, net_p, p_goal, lid) and _pad_has_layer(scene, net_n, n_goal, lid))

        s_start_ly = 1 if _pad_has_layer(scene, net_p, p_start, 1) and _pad_has_layer(scene, net_n, n_start, 1) else 2
        g_goal_ly = 1 if _pad_has_layer(scene, net_p, p_goal, 1) and _pad_has_layer(scene, net_n, n_goal, 1) else 2

        def _snap_via_pair(anchor: tuple[float, float], pull_x: float, pull_y: float) -> tuple[tuple[float, float], tuple[float, float]] | None:
            for extra in (0.0, 14.0, 28.0, 44.0, 62.0):
                ac = (anchor[0] + pull_x * extra, anchor[1] + pull_y * extra)
                for sep in (13.5, 15.5, 18.0, 21.0):
                    vp = (ac[0] + nx_u * sep * p_sign, ac[1] + ny_u * sep * p_sign)
                    vn = (ac[0] + nx_u * sep * n_sign, ac[1] + ny_u * sep * n_sign)
                    if not scene.via_clear(net_p, vp[0], vp[1], 16.0, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
                        continue
                    if not scene.via_clear(net_n, vn[0], vn[1], 16.0, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
                        continue
                    if math.hypot(vp[0] - vn[0], vp[1] - vn[1]) < 16.0 + via_clr:
                        continue
                    return (vp, vn)
            return None

        s_vias = None
        g_vias = None
        eff_c0 = c0
        eff_c1 = c1
        if need_s_via:
            s_vias = _snap_via_pair(c0, ux, uy)
            if s_vias is None:
                failure_reasons.append(f"L{lid}:START_VIA_BLOCKED")
                return False
            if not scene.seg_clear(net_p, s_start_ly, p_start, s_vias[0], width, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr):
                last_blocker = scene.first_seg_blocker(net_p, s_start_ly, p_start, s_vias[0], width, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr)
                return False
            if not scene.seg_clear(net_n, s_start_ly, n_start, s_vias[1], width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr):
                last_blocker = scene.first_seg_blocker(net_n, s_start_ly, n_start, s_vias[1], width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr)
                return False
            if _seg_dist(p_start, s_vias[0], n_start, s_vias[1]) < width + 4.6:
                return False
            eff_c0 = (0.5 * (s_vias[0][0] + s_vias[1][0]), 0.5 * (s_vias[0][1] + s_vias[1][1]))
        if need_g_via:
            g_vias = _snap_via_pair(c1, -ux, -uy)
            if g_vias is None:
                failure_reasons.append(f"L{lid}:GOAL_VIA_BLOCKED")
                return False
            if not scene.seg_clear(net_p, g_goal_ly, g_vias[0], p_goal, width, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr):
                last_blocker = scene.first_seg_blocker(net_p, g_goal_ly, g_vias[0], p_goal, width, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr)
                return False
            if not scene.seg_clear(net_n, g_goal_ly, g_vias[1], n_goal, width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr):
                last_blocker = scene.first_seg_blocker(net_n, g_goal_ly, g_vias[1], n_goal, width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr)
                return False
            if _seg_dist(g_vias[0], p_goal, g_vias[1], n_goal) < width + 4.6:
                return False
            eff_c1 = (0.5 * (g_vias[0][0] + g_vias[1][0]), 0.5 * (g_vias[0][1] + g_vias[1][1]))

        p_ep0 = s_vias[0] if s_vias else p_start
        n_ep0 = s_vias[1] if s_vias else n_start
        p_ep1 = g_vias[0] if g_vias else p_goal
        n_ep1 = g_vias[1] if g_vias else n_goal

        def validate_and_commit(c_pts: list[tuple[float, float]]) -> bool:
            nonlocal last_blocker
            c_pts = _simplify_path(c_pts)
            p_off = _offset_polyline(c_pts, half_cc * p_sign)
            n_off = _offset_polyline(c_pts, half_cc * n_sign)

            alt_layer = 2 if lid == 1 else 1
            xover_info: dict[str, Any] | None = None
            p_full = _simplify_path([p_ep0] + p_off + [p_ep1])
            n_full_main = _simplify_path([n_ep0] + n_off + [n_ep1])

            if swap_at_goal:
                if not allow_crossover_via:
                    return False
                # Try placing a clean 2-via underpass (never via-in-SMD-pad!) at the wider end first,
                # and try ducking EITHER N or P underneath the partner!
                def _try_end_swap(
                    duck_net: str,
                    keep_net: str,
                    duck_ep0: tuple[float, float],
                    duck_off: list[tuple[float, float]],
                    duck_ep1: tuple[float, float],
                    keep_ep0: tuple[float, float],
                    keep_off: list[tuple[float, float]],
                    keep_ep1: tuple[float, float],
                    at_start: bool,
                ) -> tuple[list[tuple[float, float]], list[tuple[float, float]], dict[str, Any]] | None:
                    keep_full = _simplify_path([keep_ep0] + keep_off + [keep_ep1])
                    # Back off from the swapped pad slightly so v2 lands on clear copper outside the pad
                    ep_t = duck_ep0 if at_start else duck_ep1
                    off_t = duck_off[0] if at_start else duck_off[-1]
                    off_prev = (duck_off[1] if len(duck_off) >= 2 else off_t) if at_start else (duck_off[-2] if len(duck_off) >= 2 else off_t)
                    # Vector from pad into trunk
                    dx_in, dy_in = off_t[0] - ep_t[0], off_t[1] - ep_t[1]
                    lin = math.hypot(dx_in, dy_in)
                    if lin < 1e-4:
                        return None
                    # Unit along trunk away from swapped end
                    dt_x, dt_y = off_prev[0] - off_t[0], off_prev[1] - off_t[1]
                    lt = math.hypot(dt_x, dt_y)
                    ux_t, uy_t = (dt_x / lt, dt_y / lt) if lt > 1.0 else (dx_in / lin, dy_in / lin)
                    # Side normal perpendicular to trunk pointing from duck_off toward keep_off
                    kx_ref = (keep_off[0][0] if at_start else keep_off[-1][0]) - off_t[0]
                    ky_ref = (keep_off[0][1] if at_start else keep_off[-1][1]) - off_t[1]
                    snx, sny = -uy_t, ux_t
                    if snx * kx_ref + sny * ky_ref < 0:
                        snx, sny = -snx, -sny

                    # Keep keep_full clean on main layer; offset v1 outward on duck's entry side,
                    # dive under keep_full on alt_layer, pop up at v2 outward on duck's exit side!
                    # (Never tries to squeeze a 16mil via inside a 20mil pad gap!)
                    stub_dx, stub_dy = ep_t[0] - off_t[0], ep_t[1] - off_t[1]
                    if at_start:
                        duck_main_from_v1 = lambda v1_pt, bk: _simplify_path(
                            [v1_pt] + [pt for pt in duck_off if (pt[0] - off_t[0]) * ux_t + (pt[1] - off_t[1]) * uy_t > bk + 2.0] + [duck_ep1]
                        )
                        duck_stub_fn = lambda v2_pt: [duck_ep0, v2_pt]
                    else:
                        duck_main_from_v1 = lambda v1_pt, bk: _simplify_path(
                            [duck_ep0] + [pt for pt in duck_off if (pt[0] - off_t[0]) * ux_t + (pt[1] - off_t[1]) * uy_t > bk + 2.0] + [v1_pt]
                        )
                        duck_stub_fn = lambda v2_pt: [v2_pt, duck_ep1]

                    # Check keep_full lead-in: if straight segment clips the opposite pad, route via a clean 45° knee around it!
                    def _clean_keep_candidates() -> list[list[tuple[float, float]]]:
                        base_k = _simplify_path([keep_ep0] + keep_off + [keep_ep1])
                        cands_k = [base_k]
                        k_ep = keep_ep0 if at_start else keep_ep1
                        k_off = keep_off[0] if at_start else keep_off[-1]
                        # Knee pushes keep slightly outward away from duck pad (along +snx,+sny or -snx,-sny)
                        for side_k in (1.0, -1.0):
                            for back_k in (24.0, 40.0):
                                knee = (
                                    k_ep[0] + ux_t * back_k + snx * side_k * 16.0,
                                    k_ep[1] + uy_t * back_k + sny * side_k * 16.0,
                                )
                                if at_start:
                                    k_alt = _simplify_path([keep_ep0, knee] + [pt for pt in keep_off if (pt[0] - k_off[0]) * ux_t + (pt[1] - k_off[1]) * uy_t > back_k] + [keep_ep1])
                                else:
                                    k_alt = _simplify_path([keep_ep0] + [pt for pt in keep_off if (pt[0] - k_off[0]) * ux_t + (pt[1] - k_off[1]) * uy_t > back_k] + [knee, keep_ep1])
                                cands_k.append(k_alt)
                        return cands_k

                    valid_keep = None
                    for cand_k in _clean_keep_candidates():
                        if all(scene.first_seg_blocker(keep_net, lid, cand_k[k], cand_k[k + 1], width, allowed_nets={keep_net}, pad_clr=pad_clr, track_clr=track_clr) is None for k in range(len(cand_k) - 1)):
                            valid_keep = cand_k
                            break
                    if valid_keep is None:
                        return None
                    keep_full = valid_keep

                    for v1_back in (28.0, 48.0, 72.0, 96.0, 14.0):
                        if v1_back > lt - 2.0 and len(duck_off) >= 2:
                            continue
                        for v1_out in (14.0, 22.0, 8.0, 0.0):
                            v1 = (
                                off_t[0] + ux_t * v1_back - snx * v1_out,
                                off_t[1] + uy_t * v1_back - sny * v1_out,
                            )
                            if not scene.via_clear(duck_net, v1[0], v1[1], 16.0, allowed_nets={duck_net}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
                                continue
                            if any(_pt_to_seg_dist(v1[0], v1[1], keep_full[k][0], keep_full[k][1], keep_full[k + 1][0], keep_full[k + 1][1]) < 8.0 + width * 0.5 + 4.8 for k in range(len(keep_full) - 1)):
                                continue
                            for v2_back in (16.0, 28.0, 42.0, 60.0):
                                for v2_out in (16.0, 26.0, 36.0, 8.0):
                                    # v2 pops up on the OPPOSITE side of keep_full (+snx, +sny)!
                                    v2 = (
                                        ep_t[0] + ux_t * v2_back + snx * v2_out,
                                        ep_t[1] + uy_t * v2_back + sny * v2_out,
                                    )
                                    if math.hypot(v2[0] - v1[0], v2[1] - v1[1]) < 27.0:
                                        continue
                                    if not scene.via_clear(duck_net, v2[0], v2[1], 16.0, allowed_nets={duck_net}, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr):
                                        continue
                                    if not scene.seg_clear(duck_net, alt_layer, v1, v2, width, allowed_nets={duck_net}, pad_clr=pad_clr, track_clr=track_clr):
                                        continue
                                    duck_stub = duck_stub_fn(v2)
                                    if not scene.seg_clear(duck_net, lid, duck_stub[0], duck_stub[1], width, allowed_nets={duck_net}, pad_clr=pad_clr, track_clr=track_clr):
                                        continue
                                    duck_main = duck_main_from_v1(v1, v1_back)
                                    if any(_pt_to_seg_dist(v2[0], v2[1], keep_full[k][0], keep_full[k][1], keep_full[k + 1][0], keep_full[k + 1][1]) < 8.0 + width * 0.5 + 4.8 for k in range(len(keep_full) - 1)):
                                        continue
                                    if any(_seg_dist(duck_stub[0], duck_stub[1], keep_full[k], keep_full[k + 1]) < width + 4.5 for k in range(len(keep_full) - 1)):
                                        continue
                                    if any(_seg_dist(duck_main[a], duck_main[a + 1], keep_full[k], keep_full[k + 1]) < width + 4.5 for a in range(len(duck_main) - 1) for k in range(len(keep_full) - 1)):
                                        continue
                                    return (keep_full, duck_main, {"net": duck_net, "v1": v1, "v2": v2, "stub": duck_stub})
                    return None

                end_order = (True, False) if s_sep >= g_sep else (False, True)
                chosen = None
                for at_start in end_order:
                    chosen = _try_end_swap(net_n, net_p, n_ep0, n_off, n_ep1, p_ep0, p_off, p_ep1, at_start)
                    if chosen is not None:
                        p_full, n_full_main, xover_info = chosen
                        break
                    chosen = _try_end_swap(net_p, net_n, p_ep0, p_off, p_ep1, n_ep0, n_off, n_ep1, at_start)
                    if chosen is not None:
                        n_full_main, p_full, xover_info = chosen
                        break
                if chosen is None:
                    failure_reasons.append(f"L{lid}:CROSSOVER_VIA_BLOCKED")
                    return False

            for i in range(len(p_full) - 1):
                blk = scene.first_seg_blocker(net_p, lid, p_full[i], p_full[i + 1], width, allowed_nets={net_p}, pad_clr=pad_clr, track_clr=track_clr)
                if blk is not None:
                    last_blocker = blk
                    return False
            for i in range(len(n_full_main) - 1):
                blk = scene.first_seg_blocker(net_n, lid, n_full_main[i], n_full_main[i + 1], width, allowed_nets={net_n}, pad_clr=pad_clr, track_clr=track_clr)
                if blk is not None:
                    last_blocker = blk
                    return False
            for i in range(len(p_full) - 1):
                for j in range(len(n_full_main) - 1):
                    if _seg_dist(p_full[i], p_full[i + 1], n_full_main[j], n_full_main[j + 1]) < width + 4.5:
                        return False

            if s_vias:
                scene.add_seg(net_p, s_start_ly, p_start, s_vias[0], width)
                scene.add_seg(net_n, s_start_ly, n_start, s_vias[1], width)
                scene.add_via(net_p, s_vias[0][0], s_vias[0][1], 8.0, 16.0)
                scene.add_via(net_n, s_vias[1][0], s_vias[1][1], 8.0, 16.0)
            if g_vias:
                scene.add_seg(net_p, g_goal_ly, g_vias[0], p_goal, width)
                scene.add_seg(net_n, g_goal_ly, g_vias[1], n_goal, width)
                scene.add_via(net_p, g_vias[0][0], g_vias[0][1], 8.0, 16.0)
                scene.add_via(net_n, g_vias[1][0], g_vias[1][1], 8.0, 16.0)
            for i in range(len(p_full) - 1):
                scene.add_seg(net_p, lid, p_full[i], p_full[i + 1], width)
            for i in range(len(n_full_main) - 1):
                scene.add_seg(net_n, lid, n_full_main[i], n_full_main[i + 1], width)
            if xover_info is not None:
                dnet = xover_info["net"]
                scene.add_via(dnet, xover_info["v1"][0], xover_info["v1"][1], 8.0, 16.0)
                scene.add_via(dnet, xover_info["v2"][0], xover_info["v2"][1], 8.0, 16.0)
                scene.add_seg(dnet, alt_layer, xover_info["v1"], xover_info["v2"], width)
                scene.add_seg(dnet, lid, xover_info["stub"][0], xover_info["stub"][1], width)
            return True

        # 1) Direct + 2 octilinear doglegs
        if validate_and_commit([eff_c0, eff_c1]):
            return True
        ddx, ddy = eff_c1[0] - eff_c0[0], eff_c1[1] - eff_c0[1]
        adx, ady = abs(ddx), abs(ddy)
        for mode in (0, 1):
            if adx > ady:
                mid = (eff_c0[0] + math.copysign(adx - ady, ddx), eff_c0[1]) if mode == 0 else (eff_c0[0] + math.copysign(ady, ddx), eff_c1[1])
            else:
                mid = (eff_c0[0], eff_c0[1] + math.copysign(ady - adx, ddy)) if mode == 0 else (eff_c1[0], eff_c0[1] + math.copysign(adx, ddy))
            if validate_and_commit([eff_c0, mid, eff_c1]):
                return True

        # 2) Single-layer ribbon A* (skip huge 2.5 mil grids on long spans for speed!)
        if pitch < 4.0 and math.hypot(ddx, ddy) > 900.0:
            return False
        bminx, bminy, bmaxx, bmaxy = scene.board_poly.bounds
        minx = max(bminx, min(eff_c0[0], eff_c1[0]) - bbox_pad)
        maxx = min(bmaxx, max(eff_c0[0], eff_c1[0]) + bbox_pad)
        miny = max(bminy, min(eff_c0[1], eff_c1[1]) - bbox_pad)
        maxy = min(bmaxy, max(eff_c0[1], eff_c1[1]) + bbox_pad)
        nx_g = max(2, int(math.ceil((maxx - minx) / pitch)) + 1)
        ny_g = max(2, int(math.ceil((maxy - miny) / pitch)) + 1)
        xs = minx + np.arange(nx_g) * pitch
        ys = miny + np.arange(ny_g) * pitch
        xx, yy = np.meshgrid(xs, ys)
        blocked = ~contains_xy(scene._safe_board(18.0), xx, yy)

        rhw = ribbon_w * 0.5
        allowed = {net_p, net_n}

        def mark(poly: Polygon, inf: float) -> None:
            p = poly.buffer(inf, quad_segs=3)
            bx0, by0, bx1, by1 = p.bounds
            if bx1 < minx or bx0 > maxx or by1 < miny or by0 > maxy:
                return
            ix0 = max(0, int(math.floor((bx0 - minx) / pitch)))
            ix1 = min(nx_g - 1, int(math.ceil((bx1 - minx) / pitch)))
            iy0 = max(0, int(math.floor((by0 - miny) / pitch)))
            iy1 = min(ny_g - 1, int(math.ceil((by1 - miny) / pitch)))
            blocked[iy0:iy1 + 1, ix0:ix1 + 1] |= contains_xy(p, xx[iy0:iy1 + 1, ix0:ix1 + 1], yy[iy0:iy1 + 1, ix0:ix1 + 1])

        for pd in scene.pads:
            if pd["net"] in allowed:
                continue
            pl = int(pd["layer"])
            if pl == 12 or pl == lid:
                mark(pd["poly"], rhw + pad_clr)
        for v in scene.vias:
            if v["net"] in allowed:
                continue
            mark(Point(float(v["x"]), float(v["y"])).buffer(float(v["d"]) * 0.5, quad_segs=4), rhw + pad_clr)
        for s in scene.segs:
            if int(s["layer"]) != lid or s["net"] in allowed:
                continue
            sp = LineString([(float(s["x1"]), float(s["y1"])), (float(s["x2"]), float(s["y2"]))]).buffer(float(s["w"]) * 0.5, quad_segs=2)
            mark(sp, rhw + track_clr)

        six = max(0, min(nx_g - 1, round((eff_c0[0] - minx) / pitch)))
        siy = max(0, min(ny_g - 1, round((eff_c0[1] - miny) / pitch)))
        gix = max(0, min(nx_g - 1, round((eff_c1[0] - minx) / pitch)))
        giy = max(0, min(ny_g - 1, round((eff_c1[1] - miny) / pitch)))
        blocked[siy, six] = False
        blocked[giy, gix] = False

        def heur(ix: int, iy: int) -> float:
            dx_, dy_ = abs(ix - gix), abs(iy - giy)
            return (dx_ + dy_ + (math.sqrt(2.0) - 2.0) * min(dx_, dy_)) * pitch

        pq = [(heur(six, siy), 0.0, six, siy)]
        gs = {(six, siy): 0.0}
        par: dict[tuple[int, int], tuple[int, int] | None] = {(six, siy): None}
        closed: set[tuple[int, int]] = set()
        exp = 0
        while pq and exp < max_expansions:
            _, g, ix, iy = heapq.heappop(pq)
            k = (ix, iy)
            if k in closed:
                continue
            closed.add(k)
            exp += 1
            if k == (gix, giy):
                pts: list[tuple[float, float]] = []
                cur: tuple[int, int] | None = k
                while cur is not None:
                    pts.append((minx + cur[0] * pitch, miny + cur[1] * pitch))
                    cur = par[cur]
                pts.reverse()
                pts[0] = eff_c0
                pts[-1] = eff_c1
                if validate_and_commit(pts):
                    return True
                return False
            for d_idx, (dx_, dy_) in enumerate(_DIRS_8):
                nx_, ny_ = ix + dx_, iy + dy_
                if 0 <= nx_ < nx_g and 0 <= ny_ < ny_g and not blocked[ny_, nx_]:
                    nk = (nx_, ny_)
                    if nk in closed:
                        continue
                    ng = g + _DIR_LEN[d_idx] * pitch
                    pk = par[k]
                    if pk is not None and (ix - pk[0], iy - pk[1]) != (dx_, dy_):
                        ng += 1.2
                    if ng < gs.get(nk, 1e18):
                        gs[nk] = ng
                        par[nk] = k
                        heapq.heappush(pq, (ng + heur(nx_, ny_), ng, nx_, ny_))
        failure_reasons.append(f"L{lid}:RIBBON_NO_PATH_P{pitch}")
        return False

    layer_order = (
        [prefer_layer] + [l for l in allowed_layers if l != prefer_layer]
        if prefer_layer in allowed_layers
        else list(allowed_layers)
    )
    swap_flag = polarity_reversed and allow_crossover_via
    if polarity_reversed and not allow_crossover_via:
        return {
            "ok": False,
            "mode": "BLOCKED_POLARITY_REVERSED",
            "layer": None,
            "reason": "POLARITY_REVERSED (P/N swap sides between start and goal; allow_crossover_via=False)",
            "blocker": None,
            "tried_layers": list(layer_order),
        }

    for lid in layer_order:
        for pitch in pitch_candidates:
            # Try perpendicular pad-escape first, then direct span direction, across pull factors
            for mult in (1.0, 0.45, 1.5):
                for s_ax in s_axes[:2]:
                    for g_ax in g_axes[:2]:
                        c0 = (cs[0] + s_ax[0] * base_s_pull * mult, cs[1] + s_ax[1] * base_s_pull * mult)
                        c1 = (cg[0] + g_ax[0] * base_g_pull * mult, cg[1] + g_ax[1] * base_g_pull * mult)
                        if try_commit_pair_on_layer(lid, c0, c1, pitch, swap_at_goal=swap_flag):
                            mode = f"COUPLED_SWAP_L{lid}" if swap_flag else f"COUPLED_L{lid}"
                            return {"ok": True, "mode": mode, "layer": lid, "pitch_mil": pitch}

    if strict:
        return {
            "ok": False,
            "mode": "BLOCKED_STRICT",
            "layer": None,
            "reason": "; ".join(dict.fromkeys(failure_reasons)) or "NO_COUPLED_CORRIDOR",
            "blocker": last_blocker,
            "tried_layers": list(layer_order),
            "polarity_reversed": polarity_reversed,
        }

    # Explicit opt-in fallback ONLY when strict=False
    saved_segs, saved_vias = len(scene.segs), len(scene.vias)
    s_l1 = 1 if _pad_has_layer(scene, net_p, p_start, 1) else 2
    g_l1 = 1 if _pad_has_layer(scene, net_p, p_goal, 1) else 2
    rp = astar_single(scene, net_p, p_start, p_goal, width=width, allowed_layers=allowed_layers, start_layer=s_l1, goal_layer=g_l1, pitch=2.5 if dist_all < 700 else 5.0, bbox_pad=450.0, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr, via_cost=via_cost, prefer_layer=prefer_layer, layer_penalty=1.0)
    if rp is None:
        return {"ok": False, "mode": "FAILED_P", "layer": None, "reason": "FALLBACK_P_NO_PATH", "blocker": last_blocker}
    commit_path(scene, net_p, rp[0], rp[1], width=width)
    rn = astar_single(scene, net_n, n_start, n_goal, width=width, allowed_layers=allowed_layers, start_layer=s_l1, goal_layer=g_l1, pitch=2.5 if dist_all < 700 else 5.0, bbox_pad=450.0, pad_clr=pad_clr, track_clr=track_clr, via_clr=via_clr, via_cost=via_cost, prefer_layer=prefer_layer, layer_penalty=1.0)
    if rn is None:
        del scene.segs[saved_segs:]
        del scene.vias[saved_vias:]
        return {"ok": False, "mode": "FAILED_N", "layer": None, "reason": "FALLBACK_N_NO_PATH", "blocker": last_blocker}
    commit_path(scene, net_n, rn[0], rn[1], width=width)
    return {"ok": True, "mode": "ASTAR_FALLBACK", "layer": None}


def tune_pair_skew_in_scene(
    scene: BoardScene,
    net_p: str,
    net_n: str,
    *,
    target_skew_mil: float = 3.0,  # ~0.076 mm
    width: float = 5.0,
    allowed_layers: tuple[int, ...] = (1, 2),
    pad_clr: float = 5.2,
    track_clr: float = 4.6,
) -> dict[str, Any]:
    """Add compact 45-deg chamfered trombone bumps on the shorter leg (in-memory prototype ONLY).

    WARNING: Do NOT wire directly to live JLCEDA primitive commits without tracking deleted
    primitive IDs and calling `pcb_PrimitiveLine.delete(...)` — popping from `scene.segs` shifts
    existing indices and leaves overlapping live copper tracks.
    """
    lp = scene.net_length(net_p)
    ln = scene.net_length(net_n)
    diff = abs(lp - ln)
    if diff <= target_skew_mil:
        return {"ok": True, "tuned": False, "before_skew_mm": round(diff * 0.0254, 4), "after_skew_mm": round(diff * 0.0254, 4)}

    shorter = net_p if lp < ln else net_n
    needed = diff
    added_total = 0.0
    bumps = 0
    cand_segs = [
        s
        for s in scene.segs
        if s["net"] == shorter and int(s["layer"]) in allowed_layers and math.hypot(s["x2"] - s["x1"], s["y2"] - s["y1"]) >= 55.0
    ]
    cand_segs.sort(key=lambda seg: -math.hypot(seg["x2"] - seg["x1"], seg["y2"] - seg["y1"]))

    for seg in cand_segs:
        if needed <= target_skew_mil:
            break
        if seg not in scene.segs:
            continue
        idx = scene.segs.index(seg)
        x1, y1, x2, y2 = float(seg["x1"]), float(seg["y1"]), float(seg["x2"]), float(seg["y2"])
        ly = int(seg["layer"])
        seg_l = math.hypot(x2 - x1, y2 - y1)
        ux, uy = (x2 - x1) / seg_l, (y2 - y1) / seg_l
        nx, ny = -uy, ux
        seg_bumps = 0
        for side in (1.0, -1.0):
            if needed <= target_skew_mil:
                break
            max_amp = min(40.0, needed / (2.0 * (math.sqrt(2.0) - 1.0)))
            for amp in (max_amp, max_amp * 0.7, 16.0, 12.0, 8.0):
                if amp < 5.0:
                    continue
                gain = 2.0 * amp * (math.sqrt(2.0) - 1.0)
                if gain > needed + target_skew_mil:
                    continue
                flat = max(8.0, min(26.0, seg_l - 2.0 * amp - 16.0))
                span = 2.0 * amp + flat
                if span > seg_l - 10.0:
                    continue
                mid_t = 0.5
                a0 = (x1 + ux * (seg_l * mid_t - span * 0.5), y1 + uy * (seg_l * mid_t - span * 0.5))
                a1 = (a0[0] + ux * amp + nx * side * amp, a0[1] + uy * amp + ny * side * amp)
                a2 = (a1[0] + ux * flat, a1[1] + uy * flat)
                a3 = (a2[0] + ux * amp - nx * side * amp, a2[1] + uy * amp - ny * side * amp)
                new_pts = [(x1, y1), a0, a1, a2, a3, (x2, y2)]
                saved = scene.segs.pop(idx)
                ok_all = all(
                    scene.seg_clear(shorter, ly, new_pts[k], new_pts[k + 1], width, pad_clr=pad_clr, track_clr=track_clr)
                    for k in range(len(new_pts) - 1)
                )
                if ok_all:
                    for k in range(len(new_pts) - 1):
                        scene.add_seg(shorter, ly, new_pts[k], new_pts[k + 1], width)
                    needed -= gain
                    added_total += gain
                    bumps += 1
                    seg_bumps += 1
                    break
                scene.segs.insert(idx, saved)
            if seg_bumps > 0:
                break

    after = abs(scene.net_length(net_p) - scene.net_length(net_n))
    return {
        "ok": after <= target_skew_mil,
        "tuned": bumps > 0,
        "shorter_net": shorter,
        "bumps": bumps,
        "added_mm": round(added_total * 0.0254, 4),
        "before_skew_mm": round(diff * 0.0254, 4),
        "after_skew_mm": round(after * 0.0254, 4),
    }


OPEN_POPULATED_PCB_JS = """
let __proj = null;
for (let __i = 0; __i < 30; __i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  __proj = await eda.dmt_Project.getCurrentProjectInfo();
  if (__proj && __proj.uuid) break;
  await new Promise((r) => setTimeout(r, 250));
}
if (!__proj || !__proj.uuid) throw new Error('No active project loaded');
await eda.dmt_Project.waitForReady(__proj.uuid, 30000);
const __pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!__pcbs.length) throw new Error('Project has no PCB document');
const __ordered = [];
for (const p of __pcbs) {
  if (!p.parentBoardName || p.name === 'PCB1' || p.parentBoardName === 'Board1') __ordered.push(p);
}
for (const p of __pcbs) {
  if (!__ordered.includes(p)) __ordered.push(p);
}
for (const cand of __ordered) {
  const tab = await eda.dmt_EditorControl.openDocument(cand.uuid);
  if (tab) {
    await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000);
    await eda.dmt_EditorControl.activateDocument(tab);
  }
  const probe = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (probe.length > 0 || __ordered.length === 1) break;
}
"""


def fetch_live_board_geom(cli: LcedaCli, session_id: str) -> dict[str, Any]:
    """Fetch complete live components/pads/standalone pads/vias/copper lines/outline from open JLCEDA session."""
    return cli.invoke_code(
        session_id,
        OPEN_POPULATED_PCB_JS + """
const rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const comps = [];
const compPadIds = new Set();
for (const c of rawComps) {
  const pid = c.getState_PrimitiveId ? c.getState_PrimitiveId() : '';
  const pinsRaw = pid ? ((await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid)) || []) : [];
  const pins = pinsRaw.map((p) => {
    const padId = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
    if (padId) compPadIds.add(padId);
    return {
      id: padId,
      num: p.getState_PadNumber ? String(p.getState_PadNumber() || '') : '',
      net: p.getState_Net ? String(p.getState_Net() || '') : '',
      x: Number(p.getState_X ? p.getState_X() : 0) || 0,
      y: Number(p.getState_Y ? p.getState_Y() : 0) || 0,
      rot: Number(p.getState_Rotation ? p.getState_Rotation() : 0) || 0,
      layer: Number(p.getState_Layer ? p.getState_Layer() : 1) || 1,
      pad: p.getState_Pad ? p.getState_Pad() : null,
      hole: p.getState_Hole ? p.getState_Hole() : null,
    };
  });
  comps.push({
    id: pid,
    des: c.getState_Designator ? String(c.getState_Designator() || '') : '',
    x: Number(c.getState_X ? c.getState_X() : 0) || 0,
    y: Number(c.getState_Y ? c.getState_Y() : 0) || 0,
    rot: Number(c.getState_Rotation ? c.getState_Rotation() : 0) || 0,
    layer: Number(c.getState_Layer ? c.getState_Layer() : 1) || 1,
    pins,
  });
}
const allPads = (await eda.pcb_PrimitivePad.getAll()) || [];
const standalone = [];
for (const p of allPads) {
  const padId = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
  if (padId && compPadIds.has(padId)) continue;
  standalone.push({
    id: padId,
    num: p.getState_PadNumber ? String(p.getState_PadNumber() || '') : '',
    net: p.getState_Net ? String(p.getState_Net() || '') : '',
    x: Number(p.getState_X ? p.getState_X() : 0) || 0,
    y: Number(p.getState_Y ? p.getState_Y() : 0) || 0,
    rot: Number(p.getState_Rotation ? p.getState_Rotation() : 0) || 0,
    layer: Number(p.getState_Layer ? p.getState_Layer() : 1) || 1,
    pad: p.getState_Pad ? p.getState_Pad() : null,
    hole: p.getState_Hole ? p.getState_Hole() : null,
  });
}
const vias = ((await eda.pcb_PrimitiveVia.getAll()) || []).map((v) => ({
  id: v.getState_PrimitiveId ? v.getState_PrimitiveId() : '',
  net: v.getState_Net ? String(v.getState_Net() || '') : '',
  x: Number(v.getState_X ? v.getState_X() : 0) || 0,
  y: Number(v.getState_Y ? v.getState_Y() : 0) || 0,
  h: Number(v.getState_HoleDiameter ? v.getState_HoleDiameter() : 8) || 8,
  d: Number(v.getState_Diameter ? v.getState_Diameter() : 16) || 16,
}));
const lines = ((await eda.pcb_PrimitiveLine.getAll()) || [])
  .filter((l) => [1, 2, 15, 16].includes(Number(l.getState_Layer ? l.getState_Layer() : 0)))
  .map((l) => ({
    id: l.getState_PrimitiveId ? l.getState_PrimitiveId() : '',
    net: l.getState_Net ? String(l.getState_Net() || '') : '',
    layer: Number(l.getState_Layer()),
    x1: Number(l.getState_StartX()),
    y1: Number(l.getState_StartY()),
    x2: Number(l.getState_EndX()),
    y2: Number(l.getState_EndY()),
    w: Number(l.getState_LineWidth()),
  }));
return { comps, standalone, vias, lines };
""",
        timeout_ms=60000,
    )


def run_route_pairs_cli(
    *,
    project_path: str | Path,
    edges_json_path: str | Path,
    in_place: bool = False,
    clone_name: str | None = None,
    context_path: str | Path | None = None,
    npth_json_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    width_mil: float = 5.0,
    gap_mil: float = 5.0,
    allowed_layers: tuple[int, ...] = (1, 2),
    strict: bool = True,
    allow_crossover_via: bool = True,
    tune_skew_mm: float | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Commit caller-specified coupled differential edges (plus optional bridges/tuning) in one live session."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)
    guard_err = _check_mutation_target_policy(
        resolved, in_place=in_place, clone_name=clone_name, command_name="route-pair"
    )
    if guard_err is not None:
        return guard_err

    if tune_skew_mm is not None:
        return {
            "ok": False,
            "exit_code": 2,
            "error": (
                "`--tune-skew-mm` is disabled in `zhibu-layout route-pair` because it pops existing "
                "live segments without calling `pcb_PrimitiveLine.delete(...)` (risks overlapping double tracks). "
                "Route coupled pairs first, then tune skew directly in-place via official `easyeda-cli`."
            ),
        }

    spec = json.loads(Path(edges_json_path).read_text(encoding="utf-8-sig"))
    edges = list(spec.get("edges") or [])
    bridges = list(spec.get("bridges") or [])
    ctx = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig")) if context_path else None
    npth_holes: list[tuple[float, float, float]] = []
    if npth_json_path:
        raw_h = json.loads(Path(npth_json_path).read_text(encoding="utf-8-sig"))
        npth_holes = [(float(h[0]), float(h[1]), float(h[2]) if len(h) >= 3 else 17.0) for h in raw_h]

    with open_mutation_target(
        active_cli,
        resolved,
        in_place=in_place,
        clone_name=clone_name,
        out_dir=out_dir,
        default_copy_subdir="route_pair_project",
        headless=headless,
    ) as opened:
        sid = opened.session_id
        target_ref = opened.target_ref
        live = fetch_live_board_geom(active_cli, sid)
        scene = BoardScene.from_live(live, context=ctx, npth_holes_mil=npth_holes)
        seg0, via0 = len(scene.segs), len(scene.vias)

        for br in bridges:
            p1 = scene.pad_of(br["from"][0], br["from"][1])
            p2 = scene.pad_of(br["to"][0], br["to"][1])
            scene.add_seg(str(br.get("net") or p1["net"]), int(br.get("layer", 1)), (p1["x"], p1["y"]), (p2["x"], p2["y"]), float(br.get("width_mil", width_mil)))

        results: list[dict[str, Any]] = []
        blocked_items: list[dict[str, Any]] = []
        for ed in edges:
            ps = scene.pad_of(ed["p_start"][0], ed["p_start"][1])
            ns = scene.pad_of(ed["n_start"][0], ed["n_start"][1])
            pg = scene.pad_of(ed["p_goal"][0], ed["p_goal"][1])
            ng = scene.pad_of(ed["n_goal"][0], ed["n_goal"][1])
            pref = int(ed["prefer_layer"]) if ed.get("prefer_layer") is not None else 1
            r = route_coupled_pair(
                scene,
                str(ps["net"]),
                str(ns["net"]),
                (ps["x"], ps["y"]),
                (ns["x"], ns["y"]),
                (pg["x"], pg["y"]),
                (ng["x"], ng["y"]),
                width=float(ed.get("width_mil", width_mil)),
                gap=float(ed.get("gap_mil", gap_mil)),
                allowed_layers=tuple(int(x) for x in (ed.get("allowed_layers") or allowed_layers)),
                prefer_layer=pref,
                allow_crossover_via=bool(ed.get("allow_crossover_via", allow_crossover_via)),
                strict=bool(ed.get("strict", strict)),
            )
            entry = {"name": ed.get("name", f"{ps['net']}/{ns['net']}"), **r}
            results.append(entry)
            if not r.get("ok"):
                blocked_items.append(entry)

        new_segs = scene.segs[seg0:]
        new_vias = scene.vias[via0:]
        if new_segs or new_vias:
            active_cli.invoke_code(
                sid,
                """
const { segs, vias } = __CLI__.args;
const cg = await eda.pcb_Document.beginCommandGroup('zhibu-route-pair');
try {
  for (const s of segs) await eda.pcb_PrimitiveLine.create(s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w, false);
  for (const v of vias) await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.h, v.d, 0, null, null, false);
  if (cg && cg.groupId) await eda.pcb_Document.commitCommandGroup(cg.groupId);
} catch (e) {
  if (cg && cg.groupId) { try { await eda.pcb_Document.rollbackCommandGroup(cg.groupId); } catch (_) {} }
  throw e;
}
await eda.pcb_Document.save();
return true;
""",
                args={"segs": new_segs, "vias": new_vias},
                timeout_ms=60000,
            )

    coupled_ok = sum(1 for r in results if str(r.get("mode", "")).startswith("COUPLED"))
    payload = {
        "ok": len(blocked_items) == 0,
        "exit_code": 0 if len(blocked_items) == 0 else 2,
        "target_ref": target_ref,
        "total_edges": len(edges),
        "coupled_count": coupled_ok,
        "blocked_count": len(blocked_items),
        "added_segs": len(new_segs),
        "added_vias": len(new_vias),
        "results": results,
        "blocked": blocked_items,
        "tune_results": [],
        "elapsed_sec": round(time.perf_counter() - t0, 3),
    }
    if out_dir is not None:
        out_root = Path(out_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        (out_root / "route_pair_report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload
