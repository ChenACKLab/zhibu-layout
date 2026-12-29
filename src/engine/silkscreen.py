"""Module 4 B1: Deterministic Silkscreen Legalizer (zero collisions, zero upside-down text, header pinouts).

Computes uniform-font, strictly upright (e.g. 0°/90° per `EngineeringProfile.silkscreen`) silkscreen
designator positions and optional THT header pinout labels with Shapely collision avoidance against:
  - Same-side SMD pads & all THT pads
  - Mounting holes & screw keepouts
  - Pre-planned V2 vias (decoupling, thermal, crystal via fence)
  - Board outline edge margin
  - All previously placed silkscreen text boxes

Each placed spec also carries ranked `fallback_candidates` so the JLCEDA writeback script can
verify against live post-route vias (from autorouter / GND escape dropper) and automatically
promote a collision-free fallback if an autorouter via landed under the primary text box.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import Point, Polygon, box
from shapely.strtree import STRtree

from src.bridge.units import mm_to_mil
from src.engine.legalizer import LegalizedLayout, PlacedComponent
from src.engine.v2_geometry import V2GeometryBundle
from src.schemas.board_context import BoardContext, ComponentInfo
from src.schemas.engineering_profile import EngineeringProfile

TOP_SILKSCREEN_LAYER = 3
BOTTOM_SILKSCREEN_LAYER = 4

_CATEGORY_PRIORITY: dict[str, int] = {
    "MCU": 0,
    "POWER_IC": 1,
    "CRYSTAL": 2,
    "INTERFACE_CONN": 3,
    "PROTECTION": 4,
    "INDUCTOR": 5,
    "DECOUPLING_CAP": 6,
    "PASSIVE": 7,
    "LED_KEY": 8,
    "OTHER": 9,
}


@dataclass
class SilkscreenDesignatorSpec:
    primitive_id: str
    designator: str
    text: str
    layer_id: int
    x_mm: float
    y_mm: float
    rotation_deg: int
    font_size_mm: float
    line_width_mm: float
    mirror: bool = False
    visible: bool = True
    placement_mode: str = "exterior"
    fallback_candidates: list[tuple[float, float, int]] = field(default_factory=list)

    def to_eda_mil(self) -> dict[str, Any]:
        return {
            "primitiveId": self.primitive_id,
            "designator": self.designator,
            "text": self.text,
            "layerId": self.layer_id,
            "xMil": mm_to_mil(self.x_mm),
            "yMil": mm_to_mil(self.y_mm),
            "rotationDeg": int(self.rotation_deg),
            "fontSizeMil": round(mm_to_mil(self.font_size_mm), 2),
            "lineWidthMil": round(mm_to_mil(self.line_width_mm), 2),
            "mirror": bool(self.mirror),
            "visible": bool(self.visible),
            "placementMode": self.placement_mode,
            "fallbackCandidates": [
                {
                    "xMil": mm_to_mil(cx),
                    "yMil": mm_to_mil(cy),
                    "rotationDeg": int(crot),
                }
                for cx, cy, crot in self.fallback_candidates
            ],
        }


@dataclass
class HeaderPinoutLabelSpec:
    header_designator: str
    pad_number: str
    net_name: str
    text: str
    layer_id: int
    x_mm: float
    y_mm: float
    rotation_deg: int
    font_size_mm: float
    line_width_mm: float
    mirror: bool = False
    fallback_candidates: list[tuple[float, float, int]] = field(default_factory=list)

    def to_eda_mil(self) -> dict[str, Any]:
        return {
            "headerDesignator": self.header_designator,
            "padNumber": self.pad_number,
            "netName": self.net_name,
            "text": self.text,
            "layerId": self.layer_id,
            "xMil": mm_to_mil(self.x_mm),
            "yMil": mm_to_mil(self.y_mm),
            "rotationDeg": int(self.rotation_deg),
            "fontSizeMil": round(mm_to_mil(self.font_size_mm), 2),
            "lineWidthMil": round(mm_to_mil(self.line_width_mm), 2),
            "mirror": bool(self.mirror),
            "fallbackCandidates": [
                {
                    "xMil": mm_to_mil(cx),
                    "yMil": mm_to_mil(cy),
                    "rotationDeg": int(crot),
                }
                for cx, cy, crot in self.fallback_candidates
            ],
        }


@dataclass
class SilkscreenPlan:
    enabled: bool = True
    designators: list[SilkscreenDesignatorSpec] = field(default_factory=list)
    pinout_labels: list[HeaderPinoutLabelSpec] = field(default_factory=list)
    port_labels: list[HeaderPinoutLabelSpec] = field(default_factory=list)
    hidden_crowded_count: int = 0
    fallback_count: int = 0

    def to_eda_mil(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "designators": [d.to_eda_mil() for d in self.designators],
            "pinoutLabels": [p.to_eda_mil() for p in self.pinout_labels],
            "portLabels": [p.to_eda_mil() for p in self.port_labels],
            "hiddenCrowdedCount": int(self.hidden_crowded_count),
            "fallbackCount": int(self.fallback_count),
        }


def silkscreen_text_extents_mm(
    text: str,
    font_size_mm: float,
    rotation_deg: float,
    *,
    pad_margin_mm: float = 0.0,
) -> tuple[float, float]:
    """Return unrotated (width_mm, height_mm) of a stroke-font silkscreen label, or axis-aligned at 0/90."""
    clean = text.strip() or "X"
    n_chars = max(1, len(clean))
    # Conservative stroke-font metric matching JLCEDA Pro default vector font
    base_w = max(font_size_mm * 0.82, n_chars * font_size_mm * 0.78) + 2.0 * pad_margin_mm
    base_h = font_size_mm * 1.08 + 2.0 * pad_margin_mm
    rot_mod = abs(round(rotation_deg)) % 180
    if rot_mod == 90:
        return (base_h, base_w)
    return (base_w, base_h)


def silkscreen_box_polygon(
    x_mm: float,
    y_mm: float,
    text: str,
    font_size_mm: float,
    rotation_deg: float,
    *,
    pad_margin_mm: float = 0.0,
) -> Polygon:
    """Return the exact world-space bounding polygon of a centered silkscreen text box."""
    clean = text.strip() or "X"
    n_chars = max(1, len(clean))
    hw = (max(font_size_mm * 0.82, n_chars * font_size_mm * 0.78) + 2.0 * pad_margin_mm) * 0.5
    hh = (font_size_mm * 1.08 + 2.0 * pad_margin_mm) * 0.5

    rot_norm = rotation_deg % 360.0
    if abs(rot_norm) < 1e-6 or abs(rot_norm - 180.0) < 1e-6:
        return box(x_mm - hw, y_mm - hh, x_mm + hw, y_mm + hh)
    if abs(rot_norm - 90.0) < 1e-6 or abs(rot_norm - 270.0) < 1e-6:
        return box(x_mm - hh, y_mm - hw, x_mm + hh, y_mm + hw)

    rad = math.radians(rot_norm)
    ca, sa = math.cos(rad), math.sin(rad)
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    pts = [(x_mm + cx * ca - cy * sa, y_mm + cx * sa + cy * ca) for cx, cy in corners]
    return Polygon(pts)


def abbreviate_pin_net_label(net_name: str | None) -> str | None:
    """Shorten a net name into a crisp PCB header pinout silkscreen label (<= 4 chars)."""
    if not net_name:
        return None
    raw = net_name.strip()
    if not raw:
        return None
    u = raw.upper()
    if u.startswith("NET(") or u.startswith("$") or u in {"NC", "N/C", "NO_CONNECT", "UNCONNECTED"}:
        return None

    # Ground nets
    if u in {"GND", "VSS", "PGND", "DGND", "GND_REF", "GNDA", "GNDD"}:
        return "GND"
    if u == "AGND":
        return "AGND"

    # 5V / USB VBUS rails
    if u in {"VBUS", "VBUS_PROT", "VBUS_IN", "VBUS_5V", "USB_5V", "5V", "+5V", "VCC_5V", "VDD_5V", "5V0", "+5V0"}:
        return "5V"
    if u.startswith("VBUS"):
        return "5V"

    # 3.3V rails
    if u in {"3V3", "+3V3", "3.3V", "+3.3V", "VCC_3V3", "VDD_3V3", "VDD3V3", "3V3_OUT", "3V3_SW"}:
        return "3V3"

    # Other explicit rails
    if u in {"VIN", "VCC", "VDD", "VBAT", "12V", "+12V", "24V", "+24V", "1V8", "2V5"}:
        return u.lstrip("+")

    # UART
    if re.search(r"(^|_)TXD?\d*$", u):
        return "TX"
    if re.search(r"(^|_)RXD?\d*$", u):
        return "RX"

    # SWD / JTAG / Reset
    if "SWDIO" in u or u in {"DIO", "JTMS"}:
        return "DIO"
    if "SWCLK" in u or u in {"SWDCLK", "JTCK"}:
        return "CLK"
    if u in {"NRST", "RESET", "RST", "RST_N", "SWD_RST", "MCU_RST"} or u.endswith("_RST") or u.endswith("_NRST"):
        return "RST"

    # I2C / SPI / USB
    if u == "SDA" or u.endswith("_SDA"):
        return "SDA"
    if u == "SCL" or u.endswith("_SCL"):
        return "SCL"
    if u == "MOSI" or u.endswith("_MOSI"):
        return "MOSI"
    if u == "MISO" or u.endswith("_MISO"):
        return "MISO"
    if u in {"SCK", "SCLK"} or u.endswith("_SCK") or u.endswith("_SCLK"):
        return "SCK"
    if u in {"CS", "NSS", "CS_N"} or u.endswith("_CS"):
        return "CS"
    if u in {"USB_DP", "USB_D+", "DP", "D+"}:
        return "D+"
    if u in {"USB_DM", "USB_D-", "DM", "D-"}:
        return "D-"

    # Generic fallback: strip noisy prefixes and cap at 4 chars
    cleaned = re.sub(r"^(GPIO_|MCU_|IO_|PIN_|SIG_|HDR_)", "", u)
    cleaned = re.sub(r"[^A-Z0-9+-]", "", cleaned)
    if not cleaned:
        return None
    return cleaned[:4]


def infer_led_function_label(comp: ComponentInfo) -> str | None:
    """Infer crisp functional silkscreen text (PWR/TX/RX/USR/STAT/CHG/ERR) for an indicator LED."""
    des_u = comp.designator.upper()
    name_u = f"{comp.name} {comp.value or ''}".upper()
    if not (des_u.startswith("LED") or (comp.category_hint == "LED_KEY" and "LED" in name_u)):
        return None
    nets = " ".join(str(p.net or "").upper() for p in comp.pins)
    for kw, lbl in (
        ("PWR", "PWR"),
        ("POWER", "PWR"),
        ("TX", "TX"),
        ("RX", "RX"),
        ("USR", "USR"),
        ("USER", "USR"),
        ("STAT", "STAT"),
        ("CHG", "CHG"),
        ("ERR", "ERR"),
        ("RUN", "RUN"),
    ):
        if re.search(rf"(^|_|LED){kw}($|_|[0-9AK])", nets):
            return lbl
    return None


def infer_port_function_label(comp: ComponentInfo) -> str | None:
    """Infer crisp human-readable functional port silkscreen (HOST / 5V IN / P1..P4 / TYPE-C / USB / DC IN)
    for external interface connectors so assembled boards are immediately self-documenting!
    """
    if comp.category_hint != "INTERFACE_CONN" or not comp.pins:
        return None
    text = f"{comp.name} {comp.footprint}".upper()
    nets_list = [str(p.net or "").upper() for p in comp.pins if p.net]
    if not nets_list:
        return None
    nets_str = " ".join(nets_list)
    has_data = any(
        re.search(r"(DP|DM|D\+|D-|SSTX|SSRX|TC_TX|TC_RX|TXD|RXD|SWD|CAN|ETH|HDMI)", n)
        for n in nets_list
    )

    if any(k in nets_str for k in ("VBUS_HOST", "UP_TC", "UP_DP", "UP_DM", "UP_SS")):
        return "HOST"
    if any(k in nets_str for k in ("VBUS_AUX", "AUX_CC", "DC_IN", "PWR_IN")) and not has_data:
        return "5V IN" if ("5V" in nets_str or "VBUS" in nets_str or "TYPE-C" in text or "USB" in text) else "PWR IN"
    m_port = re.search(r"(?:^| )(?:VBUS_|)P([1-8])(?:_|$| )", nets_str)
    if m_port:
        pnum = m_port.group(1)
        if "TYPE-C" in text or "USB-C" in text or "USBC" in text:
            return f"C-P{pnum}"
        return f"USB{pnum}"
    if "TYPE-C" in text or "USB-C" in text or "USBC" in text:
        return "5V IN" if not has_data else "USB-C"
    if "USB" in text:
        return "USB"
    if any(k in text for k in ("DC-005", "XT30", "XT60")):
        return "PWR IN"
    return None


def _min_pin_pitch_mm(placed: PlacedComponent) -> float | None:
    pts = list(placed.pin_world_coords.values())
    if len(pts) < 2:
        return None
    best = float("inf")
    for i in range(len(pts)):
        x1, y1 = pts[i]
        for j in range(i + 1, len(pts)):
            x2, y2 = pts[j]
            d = math.hypot(x2 - x1, y2 - y1)
            if d > 1e-3 and d < best:
                best = d
    return best if best < float("inf") else None


def _intersects_any(poly: Polygon, tree: STRtree | None, geoms: list[Polygon]) -> bool:
    if not geoms or tree is None:
        return False
    hits = tree.query(poly, predicate="intersects")
    return len(hits) > 0


def _collect_designator_candidates(
    placed: PlacedComponent,
    text: str,
    font_size_mm: float,
    allowed_rotations: list[int],
) -> list[tuple[float, float, int, str]]:
    """Generate ordered (x, y, rot, mode) candidates around a placed component body."""
    minx, miny, maxx, maxy = placed.body_polygon.bounds
    bw = maxx - minx
    bh = maxy - miny
    cx = (minx + maxx) * 0.5
    cy = (miny + maxy) * 0.5

    candidates: list[tuple[float, float, int, str]] = []
    seen: set[tuple[int, int, int]] = set()

    def _add(x: float, y: float, rot: int, mode: str) -> None:
        key = (round(x * 20), round(y * 20), rot)
        if key not in seen:
            seen.add(key)
            candidates.append((round(x, 3), round(y, 3), rot, mode))

    # Ring distances outward from component body edges (start at 0.55 mm to clear footprint silkscreen strokes)
    ring_gaps = [0.55, 0.90, 1.35, 1.90, 2.55, 3.40, 4.40, 5.60, 7.00]
    slides = [0.0, -1.0, 1.0, -2.0, 2.0, -3.2, 3.2]

    for rot in allowed_rotations:
        tw, th = silkscreen_text_extents_mm(text, font_size_mm, rot)
        thw, thh = tw * 0.5, th * 0.5

        for gap in ring_gaps:
            # 4 cardinal edges + along-edge shifts
            for s in slides:
                if abs(s) > max(bw * 0.5 + 2.0, 3.5) and gap < 2.0:
                    continue
                _add(cx + s, maxy + thh + gap, rot, "exterior")  # North
                _add(cx + s, miny - thh - gap, rot, "exterior")  # South
            for s in slides:
                if abs(s) > max(bh * 0.5 + 2.0, 3.5) and gap < 2.0:
                    continue
                _add(maxx + thw + gap, cy + s, rot, "exterior")  # East
                _add(minx - thw - gap, cy + s, rot, "exterior")  # West

            # 4 diagonal corners
            _add(maxx + thw + gap * 0.75, maxy + thh + gap * 0.75, rot, "exterior")
            _add(minx - thw - gap * 0.75, maxy + thh + gap * 0.75, rot, "exterior")
            _add(maxx + thw + gap * 0.75, miny - thh - gap * 0.75, rot, "exterior")
            _add(minx - thw - gap * 0.75, miny - thh - gap * 0.75, rot, "exterior")

        # Interior center option ONLY for large ICs (used only if exterior is completely blocked)
        if bw >= 3.8 and bh >= 3.8:
            _add(cx, cy, rot, "interior_large_ic")

    return candidates


def build_silkscreen_plan(
    context: BoardContext,
    legalized: LegalizedLayout,
    v2_geom: V2GeometryBundle | None,
    profile: EngineeringProfile,
    *,
    live_vias_mm: list[tuple[float, float, float]] | None = None,
) -> SilkscreenPlan:
    """Compute zero-collision, zero-upside-down silkscreen plan for all components and THT headers."""
    cfg = profile.silkscreen
    if not cfg.enable_legalizer:
        return SilkscreenPlan(enabled=False)

    allowed_rots = [int(r) % 360 for r in cfg.allowed_rotations_deg] or [0, 90]
    font_mm = float(cfg.designator_height_mm)
    line_w_mm = float(cfg.designator_line_width_mm)

    board_poly = Polygon(context.board.outline_polygon_mm)
    if not board_poly.is_valid:
        board_poly = board_poly.buffer(0)
    safe_board = board_poly.buffer(-0.30)
    if safe_board.is_empty:
        safe_board = board_poly.buffer(-0.10)
    if safe_board.is_empty:
        safe_board = board_poly
    board_cx, board_cy = board_poly.centroid.x, board_poly.centroid.y

    comp_map: dict[str, ComponentInfo] = {c.designator: c for c in context.components}

    # 1. Static hard obstacles per silkscreen layer (3 = TOP_SILKSCREEN, 4 = BOTTOM_SILKSCREEN)
    static_obs: dict[int, list[Polygon]] = {TOP_SILKSCREEN_LAYER: [], BOTTOM_SILKSCREEN_LAYER: []}
    body_polys_by_layer: dict[int, list[tuple[str, Polygon]]] = {
        TOP_SILKSCREEN_LAYER: [],
        BOTTOM_SILKSCREEN_LAYER: [],
    }

    for des, placed in legalized.placements.items():
        comp = comp_map.get(des)
        if not comp:
            continue
        silk_layer = BOTTOM_SILKSCREEN_LAYER if placed.layer == "BOTTOM" else TOP_SILKSCREEN_LAYER
        body_polys_by_layer[silk_layer].append((des, placed.body_polygon))

        for pin in comp.pins:
            pt = placed.pin_world_coords.get(pin.pad_number)
            if not pt:
                continue
            rad = max(pin.pad_width_mm or 0.8, pin.pad_height_mm or 0.8) * 0.5 + 0.22
            disk = Point(pt[0], pt[1]).buffer(rad, quad_segs=6)
            if pin.is_through_hole:
                static_obs[TOP_SILKSCREEN_LAYER].append(disk)
                static_obs[BOTTOM_SILKSCREEN_LAYER].append(disk)
            else:
                static_obs[silk_layer].append(disk)

    # Mounting holes (block both sides; cover full copper pad + screw-head keepout consistently with Module 5)
    for h in context.board.mounting_holes:
        h_rad = max(h.keepout_radius_mm, h.drill_diameter_mm * 0.5 + 1.25)
        hdisk = Point(h.x_mm, h.y_mm).buffer(h_rad, quad_segs=8)
        static_obs[TOP_SILKSCREEN_LAYER].append(hdisk)
        static_obs[BOTTOM_SILKSCREEN_LAYER].append(hdisk)

    # Hard V2 vias (stage1 + crystal fence) + live board vias block both sides
    hard_vias = (v2_geom.stage1_vias + v2_geom.crystal_fence_vias) if v2_geom is not None else []
    for v in hard_vias:
        vdisk = Point(v.x_mm, v.y_mm).buffer(v.diameter_mm * 0.5 + 0.18, quad_segs=6)
        static_obs[TOP_SILKSCREEN_LAYER].append(vdisk)
        static_obs[BOTTOM_SILKSCREEN_LAYER].append(vdisk)
    for vx, vy, vdia in live_vias_mm or []:
        vdisk = Point(vx, vy).buffer(max(0.3, vdia) * 0.5 + 0.18, quad_segs=6)
        static_obs[TOP_SILKSCREEN_LAYER].append(vdisk)
        static_obs[BOTTOM_SILKSCREEN_LAYER].append(vdisk)

    # Soft obstacles: candidate stitching vias (may or may not be placed)
    stitch_disks = (
        [
            Point(v.x_mm, v.y_mm).buffer(v.diameter_mm * 0.5 + 0.15, quad_segs=5)
            for v in v2_geom.stitching_via_candidates
        ]
        if v2_geom is not None
        else []
    )
    stitch_tree = STRtree(stitch_disks) if stitch_disks else None

    static_trees: dict[int, STRtree | None] = {
        lid: (STRtree(obs) if obs else None) for lid, obs in static_obs.items()
    }

    # Dynamic already-placed silkscreen boxes per layer (with 0.18 mm visual air gap)
    placed_silk_boxes: dict[int, list[Polygon]] = {
        TOP_SILKSCREEN_LAYER: [],
        BOTTOM_SILKSCREEN_LAYER: [],
    }

    def _hits_placed_silk(tb: Polygon, layer_id: int) -> bool:
        tb_gap = tb.buffer(0.18)
        return any(tb_gap.intersects(prev) for prev in placed_silk_boxes[layer_id])

    # 2. Sort target components deterministically
    target_items: list[tuple[ComponentInfo, PlacedComponent]] = []
    for comp in context.components:
        if comp.category_hint == "MOUNTING":
            continue
        placed = legalized.placements.get(comp.designator)
        if not placed:
            continue
        target_items.append((comp, placed))

    target_items.sort(
        key=lambda item: (
            _CATEGORY_PRIORITY.get(item[0].category_hint, 99),
            item[0].designator,
        )
    )

    designator_specs: list[SilkscreenDesignatorSpec] = []
    hidden_crowded_count = 0
    fallback_count = 0
    is_dense_board = len(target_items) >= 35
    hide_crowded_passives = bool(cfg.hide_crowded_passive_designators and is_dense_board)
    max_passive_drift = float(cfg.max_passive_designator_drift_mm)

    for comp, placed in target_items:
        layer_id = BOTTOM_SILKSCREEN_LAYER if placed.layer == "BOTTOM" else TOP_SILKSCREEN_LAYER
        is_mirror = layer_id == BOTTOM_SILKSCREEN_LAYER
        text = comp.designator
        bw_c = placed.body_polygon.bounds[2] - placed.body_polygon.bounds[0]
        bh_c = placed.body_polygon.bounds[3] - placed.body_polygon.bounds[1]
        is_small_passive = (
            comp.category_hint in {"PASSIVE", "DECOUPLING_CAP"}
            and comp.mount_type == "SMD"
            and max(bw_c, bh_c) <= 2.8
        )

        candidates = _collect_designator_candidates(placed, text, font_mm, allowed_rots)
        scored_valid: list[tuple[float, float, float, int, str, Polygon]] = []

        # Hard shadow of OTHER components on the same side: never hide silkscreen under another part's body!
        other_body_hard = [
            poly.buffer(0.12)
            for d_name, poly in body_polys_by_layer[layer_id]
            if d_name != comp.designator
        ]
        other_body_soft = [
            poly.buffer(0.42)
            for d_name, poly in body_polys_by_layer[layer_id]
            if d_name != comp.designator
        ]
        own_body_silk = placed.body_polygon.buffer(0.32)

        for cx, cy, rot, mode in candidates:
            tb = silkscreen_box_polygon(cx, cy, text, font_mm, rot)
            if not safe_board.covers(tb):
                continue
            if _intersects_any(tb, static_trees[layer_id], static_obs[layer_id]):
                continue
            if _hits_placed_silk(tb, layer_id):
                continue
            # Hard-forbid placing silkscreen underneath another component's soldered body!
            if any(tb.intersects(ob) for ob in other_body_hard):
                continue

            dist_edge = tb.distance(placed.body_polygon)
            if hide_crowded_passives and is_small_passive and dist_edge > max_passive_drift:
                continue

            # Soft cost (prefer close to own body, outside all silkscreen outlines, 0° strongly preferred over 90°)
            cost = dist_edge * 1.25
            if mode == "interior_large_ic":
                cost += 8.5
            elif tb.intersects(own_body_silk):
                cost += 6.0
            if any(tb.intersects(ob) for ob in other_body_soft):
                cost += 12.0
            if rot != allowed_rots[0]:
                cost += 2.8
            if _intersects_any(tb, stitch_tree, stitch_disks):
                cost += 2.2
            # For THT pin headers with pinout labels enabled, nudge the header's own designator toward
            # the North/South (or East/West) end caps so the inward pinout label column stays uncluttered!
            if (
                cfg.add_header_pinout_labels
                and comp.category_hint == "INTERFACE_CONN"
                and comp.mount_type == "THT"
                and 2 <= len(comp.pins) <= 10
            ):
                bminx, bminy, bmaxx, bmaxy = placed.body_polygon.bounds
                if (bmaxy - bminy) >= (bmaxx - bminx):
                    if bminy - 0.5 <= cy <= bmaxy + 0.5:
                        cost += 4.0
                else:
                    if bminx - 0.5 <= cx <= bmaxx + 0.5:
                        cost += 4.0
            cost += 0.015 * math.hypot(cx - board_cx, cy - board_cy)

            scored_valid.append((cost, cx, cy, rot, mode, tb))

        # High-density factory-clean policy: if a tiny SMD 0402/0603 passive has NO clean non-covered spot
        # within `max_passive_designator_drift_mm` (e.g. C12..C23 under QFN-64), hide its silkscreen cleanly
        # instead of drifting 10mm across the board!
        if not scored_valid and hide_crowded_passives and is_small_passive:
            hidden_crowded_count += 1
            fx = min(max(placed.x_mm, board_poly.bounds[0] + 1.0), board_poly.bounds[2] - 1.0)
            fy = min(max(placed.y_mm, board_poly.bounds[1] + 1.0), board_poly.bounds[3] - 1.0)
            designator_specs.append(
                SilkscreenDesignatorSpec(
                    primitive_id=placed.primitive_id,
                    designator=comp.designator,
                    text=text,
                    layer_id=layer_id,
                    x_mm=round(fx, 3),
                    y_mm=round(fy, 3),
                    rotation_deg=allowed_rots[0],
                    font_size_mm=font_mm,
                    line_width_mm=line_w_mm,
                    mirror=is_mirror,
                    visible=False,
                    placement_mode="hidden_crowded_passive",
                )
            )
            continue

        # Ultimate fallback for key components (or sparse boards): wider spiral search avoiding other bodies first!
        if not scored_valid:
            bminx, bminy, bmaxx, bmaxy = placed.body_polygon.bounds
            pcx, pcy = (bminx + bmaxx) * 0.5, (bminy + bmaxy) * 0.5
            for enforce_body_clear in (True, False):
                for r_mm in (1.5, 3.0, 4.8, 6.8, 9.0, 11.5, 14.0):
                    for deg in range(0, 360, 20):
                        rad = math.radians(deg)
                        tx = round(pcx + r_mm * math.cos(rad), 3)
                        ty = round(pcy + r_mm * math.sin(rad), 3)
                        for rot in allowed_rots:
                            tb = silkscreen_box_polygon(tx, ty, text, font_mm, rot)
                            if not board_poly.covers(tb):
                                continue
                            if _intersects_any(tb, static_trees[layer_id], static_obs[layer_id]):
                                continue
                            if _hits_placed_silk(tb, layer_id):
                                continue
                            if enforce_body_clear and any(tb.intersects(ob) for ob in other_body_hard):
                                continue
                            cost = r_mm * 1.5 + (0.75 if rot != allowed_rots[0] else 0.0)
                            scored_valid.append((cost, tx, ty, rot, "fallback", tb))
                    if scored_valid:
                        break
                if scored_valid:
                    break

        if scored_valid:
            scored_valid.sort(key=lambda item: item[0])
            _, best_x, best_y, best_rot, best_mode, best_tb = scored_valid[0]
            if best_mode == "fallback":
                fallback_count += 1

            # Pick up to 10 spatially diverse fallback candidates for JS live-via checks
            fallbacks: list[tuple[float, float, int]] = []
            for _, fx, fy, frot, _, _ in scored_valid[1:]:
                if len(fallbacks) >= 10:
                    break
                if all(math.hypot(fx - ox, fy - oy) >= 0.45 or frot != orot for ox, oy, orot in fallbacks):
                    if math.hypot(fx - best_x, fy - best_y) >= 0.35 or frot != best_rot:
                        fallbacks.append((fx, fy, frot))

            placed_silk_boxes[layer_id].append(best_tb)
            designator_specs.append(
                SilkscreenDesignatorSpec(
                    primitive_id=placed.primitive_id,
                    designator=comp.designator,
                    text=text,
                    layer_id=layer_id,
                    x_mm=best_x,
                    y_mm=best_y,
                    rotation_deg=best_rot,
                    font_size_mm=font_mm,
                    line_width_mm=line_w_mm,
                    mirror=is_mirror,
                    placement_mode=best_mode,
                    fallback_candidates=fallbacks,
                )
            )
        else:
            # Extremely dense worst-case: clamp inside board centroid near component with allowed rotation
            fallback_count += 1
            fx = min(max(placed.x_mm, board_poly.bounds[0] + 1.5), board_poly.bounds[2] - 1.5)
            fy = min(max(placed.y_mm, board_poly.bounds[1] + 1.5), board_poly.bounds[3] - 1.5)
            best_rot = allowed_rots[0]
            placed_silk_boxes[layer_id].append(silkscreen_box_polygon(fx, fy, text, font_mm, best_rot))
            designator_specs.append(
                SilkscreenDesignatorSpec(
                    primitive_id=placed.primitive_id,
                    designator=comp.designator,
                    text=text,
                    layer_id=layer_id,
                    x_mm=round(fx, 3),
                    y_mm=round(fy, 3),
                    rotation_deg=best_rot,
                    font_size_mm=font_mm,
                    line_width_mm=line_w_mm,
                    mirror=is_mirror,
                    placement_mode="fallback",
                )
            )

    # 3. Optional THT Header Pinout Labels (2.54mm / 2.0mm headers only; skip fine-pitch MIXED USB-C!)
    pinout_specs: list[HeaderPinoutLabelSpec] = []
    if cfg.add_header_pinout_labels:
        pin_font_mm = min(0.75, font_mm)
        pin_lw_mm = min(0.14, line_w_mm)

        for comp, placed in target_items:
            if comp.category_hint != "INTERFACE_CONN":
                continue
            if comp.mount_type != "THT":
                continue
            if not (2 <= len(comp.pins) <= 10):
                continue
            pitch = _min_pin_pitch_mm(placed)
            if pitch is not None and pitch < 1.8:
                continue

            layer_id = BOTTOM_SILKSCREEN_LAYER if placed.layer == "BOTTOM" else TOP_SILKSCREEN_LAYER
            is_mirror = layer_id == BOTTOM_SILKSCREEN_LAYER

            # Determine header row axis vs normal vector pointing inward toward board center
            pts = [placed.pin_world_coords[p.pad_number] for p in comp.pins if p.pad_number in placed.pin_world_coords]
            if len(pts) < 2:
                continue
            xs = [pt[0] for pt in pts]
            ys = [pt[1] for pt in pts]
            span_x = max(xs) - min(xs)
            span_y = max(ys) - min(ys)
            bminx, bminy, bmaxx, bmaxy = placed.body_polygon.bounds
            hcx = (bminx + bmaxx) * 0.5
            hcy = (bminy + bmaxy) * 0.5
            other_bodies_hdr = [poly.buffer(0.30) for d_name, poly in body_polys_by_layer[layer_id] if d_name != comp.designator]
            is_dual_row = min(span_x, span_y) >= 1.5
            is_vertical = span_y >= span_x

            # Compute uniform max half-extent across this header's labels so all pins align on one clean line!
            pin_labels_all = [
                (pin, placed.pin_world_coords[pin.pad_number], abbreviate_pin_net_label(pin.net))
                for pin in comp.pins
                if pin.pad_number in placed.pin_world_coords
            ]
            valid_texts = [lbl for _, _, lbl in pin_labels_all if lbl]
            if not valid_texts:
                continue

            if is_vertical:
                inward_dx = 1.0 if board_cx >= hcx else -1.0
                default_normals = [(inward_dx, 0.0), (-inward_dx, 0.0)]
                preferred_rots = allowed_rots  # 0° horizontal reads cleanly beside vertical header!
            else:
                inward_dy = 1.0 if board_cy >= hcy else -1.0
                default_normals = [(0.0, inward_dy), (0.0, -inward_dy)]
                # On horizontal headers, prefer 0° when labels fit side-by-side within pin pitch;
                # switch to 90° first only if horizontal text width exceeds inter-pin pitch!
                max_tw_0 = max(silkscreen_text_extents_mm(t, pin_font_mm, 0)[0] for t in valid_texts)
                if pitch is not None and (max_tw_0 + 0.25) > pitch and 90 in allowed_rots:
                    preferred_rots = [90] + [r for r in allowed_rots if r != 90]
                else:
                    preferred_rots = allowed_rots

            # Evaluate candidate rotations HEADER-WIDE so all pins on the same header share ONE uniform rotation!
            best_rot_plan: list[tuple[Any, str, tuple[float, float, int, Polygon], list[tuple[float, float, int]]]] = []
            best_rot_score: tuple[int, int, float] = (-1, -999, float("inf"))

            for rot_idx, hdr_rot in enumerate(preferred_rots):
                max_tw = max(silkscreen_text_extents_mm(t, pin_font_mm, hdr_rot)[0] for t in valid_texts)
                max_th = max(silkscreen_text_extents_mm(t, pin_font_mm, hdr_rot)[1] for t in valid_texts)
                temp_boxes: list[Polygon] = []
                trial_entries: list[tuple[Any, str, tuple[float, float, int, Polygon], list[tuple[float, float, int]]]] = []
                total_cost = 0.0

                for pin, (px, py), lbl in pin_labels_all:
                    if not lbl:
                        continue
                    if is_dual_row:
                        if is_vertical:
                            out_dx = 1.0 if px >= hcx else -1.0
                            pin_normals = [(out_dx, 0.0)]
                        else:
                            out_dy = 1.0 if py >= hcy else -1.0
                            pin_normals = [(0.0, out_dy)]
                    else:
                        pin_normals = default_normals

                    valid_pin_cands: list[tuple[float, float, float, int, Polygon]] = []
                    for side_idx, (nx, ny) in enumerate(pin_normals):
                        if nx > 0.5:
                            edge_ref = bmaxx
                        elif nx < -0.5:
                            edge_ref = bminx
                        elif ny > 0.5:
                            edge_ref = bmaxy
                        else:
                            edge_ref = bminy

                        half_along_normal = (max_tw * 0.5) if abs(nx) > 0.5 else (max_th * 0.5)
                        for extra_gap in (0.65, 1.05, 1.55, 2.15, 2.85):
                            if abs(nx) > 0.5:
                                tx = round(edge_ref + nx * (half_along_normal + extra_gap), 3)
                                ty = round(py, 3)
                            else:
                                tx = round(px, 3)
                                ty = round(edge_ref + ny * (half_along_normal + extra_gap), 3)
                            tb = silkscreen_box_polygon(tx, ty, lbl, pin_font_mm, hdr_rot)
                            if not safe_board.covers(tb):
                                continue
                            if _intersects_any(tb, static_trees[layer_id], static_obs[layer_id]):
                                continue
                            if _hits_placed_silk(tb, layer_id):
                                continue
                            tb_gap = tb.buffer(0.18)
                            if any(tb_gap.intersects(prev) for prev in temp_boxes):
                                continue
                            cost = extra_gap + side_idx * 5.0
                            if any(tb.intersects(ob) for ob in other_bodies_hdr):
                                cost += 8.0
                            if _intersects_any(tb, stitch_tree, stitch_disks):
                                cost += 2.0
                            valid_pin_cands.append((cost, tx, ty, hdr_rot, tb))

                    if valid_pin_cands:
                        valid_pin_cands.sort(key=lambda item: item[0])
                        bcost, bx, by, brot, btb = valid_pin_cands[0]
                        pin_fallbacks = [(fx, fy, frot) for _, fx, fy, frot, _ in valid_pin_cands[1:7]]
                        temp_boxes.append(btb)
                        total_cost += bcost
                        trial_entries.append((pin, lbl, (bx, by, brot, btb), pin_fallbacks))

                rot_rank = (len(trial_entries), -rot_idx, -total_cost)
                if rot_rank > best_rot_score:
                    best_rot_score = rot_rank
                    best_rot_plan = trial_entries

            for pin, lbl, (bx, by, brot, btb), pin_fallbacks in best_rot_plan:
                placed_silk_boxes[layer_id].append(btb)
                pinout_specs.append(
                    HeaderPinoutLabelSpec(
                        header_designator=comp.designator,
                        pad_number=pin.pad_number,
                        net_name=pin.net or "",
                        text=lbl,
                        layer_id=layer_id,
                        x_mm=bx,
                        y_mm=by,
                        rotation_deg=brot,
                        font_size_mm=pin_font_mm,
                        line_width_mm=pin_lw_mm,
                        mirror=is_mirror,
                        fallback_candidates=pin_fallbacks,
                    )
                )

        # 3.5 Functional indicator LED silkscreen labels (PWR / TX / RX / USR)
        led_font_mm = min(0.72, font_mm)
        led_lw_mm = min(0.14, line_w_mm)
        for comp, placed in target_items:
            led_lbl = infer_led_function_label(comp)
            if not led_lbl:
                continue
            layer_id = BOTTOM_SILKSCREEN_LAYER if placed.layer == "BOTTOM" else TOP_SILKSCREEN_LAYER
            is_mirror = layer_id == BOTTOM_SILKSCREEN_LAYER
            other_bodies_led = [poly.buffer(0.35) for d_name, poly in body_polys_by_layer[layer_id] if d_name != comp.designator]
            own_led_silk = placed.body_polygon.buffer(0.28)
            led_cands = _collect_designator_candidates(placed, led_lbl, led_font_mm, allowed_rots)
            valid_led: list[tuple[float, float, float, int, Polygon]] = []
            for lx, ly, lrot, lmode in led_cands:
                if lmode != "exterior":
                    continue
                tb = silkscreen_box_polygon(lx, ly, led_lbl, led_font_mm, lrot)
                if not safe_board.covers(tb):
                    continue
                if _intersects_any(tb, static_trees[layer_id], static_obs[layer_id]):
                    continue
                if _hits_placed_silk(tb, layer_id):
                    continue
                dist_edge = tb.distance(placed.body_polygon)
                if dist_edge > 3.2:
                    continue
                cost = dist_edge * 1.4 + (2.5 if lrot != allowed_rots[0] else 0.0)
                if tb.intersects(own_led_silk):
                    cost += 6.0
                if any(tb.intersects(ob) for ob in other_bodies_led):
                    cost += 14.0
                if _intersects_any(tb, stitch_tree, stitch_disks):
                    cost += 2.0
                valid_led.append((cost, lx, ly, lrot, tb))

            if valid_led:
                valid_led.sort(key=lambda item: item[0])
                _, bx, by, brot, btb = valid_led[0]
                led_fbs = [(fx, fy, frot) for _, fx, fy, frot, _ in valid_led[1:6]]
                placed_silk_boxes[layer_id].append(btb)
                pinout_specs.append(
                    HeaderPinoutLabelSpec(
                        header_designator=comp.designator,
                        pad_number="LED",
                        net_name=led_lbl,
                        text=led_lbl,
                        layer_id=layer_id,
                        x_mm=bx,
                        y_mm=by,
                        rotation_deg=brot,
                        font_size_mm=led_font_mm,
                        line_width_mm=led_lw_mm,
                        mirror=is_mirror,
                        fallback_candidates=led_fbs,
                    )
                )

    # 4. Human-readable functional port labels (HOST / 5V IN / USB1..3 / C-P4 / USB-C)
    port_specs: list[HeaderPinoutLabelSpec] = []
    if cfg.add_port_function_labels:
        port_font_mm = max(0.85, min(1.05, font_mm))
        port_lw_mm = max(0.15, line_w_mm)
        for comp, placed in target_items:
            plbl = infer_port_function_label(comp)
            if not plbl:
                continue
            layer_id = BOTTOM_SILKSCREEN_LAYER if placed.layer == "BOTTOM" else TOP_SILKSCREEN_LAYER
            is_mirror = layer_id == BOTTOM_SILKSCREEN_LAYER
            other_bodies_port = [
                poly.buffer(0.15)
                for d_name, poly in body_polys_by_layer[layer_id]
                if d_name != comp.designator
            ]
            # Place functional label cleanly inward from the connector inside the board outline
            cands_p = _collect_designator_candidates(placed, plbl, port_font_mm, allowed_rots)
            valid_p: list[tuple[float, float, float, int, Polygon]] = []
            for px_c, py_c, prot, pmode in cands_p:
                if pmode != "exterior":
                    continue
                tb = silkscreen_box_polygon(px_c, py_c, plbl, port_font_mm, prot)
                if not safe_board.covers(tb):
                    continue
                if _intersects_any(tb, static_trees[layer_id], static_obs[layer_id]):
                    continue
                if _hits_placed_silk(tb, layer_id):
                    continue
                if any(tb.intersects(ob) for ob in other_bodies_port):
                    continue
                dist_edge = tb.distance(placed.body_polygon)
                if dist_edge > 4.5:
                    continue
                # Prefer inward toward board center and horizontal 0° orientation
                cost = (
                    dist_edge * 1.2
                    + (2.5 if prot != allowed_rots[0] else 0.0)
                    + 0.06 * math.hypot(px_c - board_cx, py_c - board_cy)
                )
                if _intersects_any(tb, stitch_tree, stitch_disks):
                    cost += 2.0
                valid_p.append((cost, px_c, py_c, prot, tb))

            if valid_p:
                valid_p.sort(key=lambda item: item[0])
                _, bx_p, by_p, brot_p, btb_p = valid_p[0]
                p_fbs = [(fx, fy, frot) for _, fx, fy, frot, _ in valid_p[1:6]]
                placed_silk_boxes[layer_id].append(btb_p)
                port_specs.append(
                    HeaderPinoutLabelSpec(
                        header_designator=comp.designator,
                        pad_number="PORT",
                        net_name=plbl,
                        text=plbl,
                        layer_id=layer_id,
                        x_mm=bx_p,
                        y_mm=by_p,
                        rotation_deg=brot_p,
                        font_size_mm=port_font_mm,
                        line_width_mm=port_lw_mm,
                        mirror=is_mirror,
                        fallback_candidates=p_fbs,
                    )
                )

    return SilkscreenPlan(
        enabled=True,
        designators=designator_specs,
        pinout_labels=pinout_specs,
        port_labels=port_specs,
        hidden_crowded_count=hidden_crowded_count,
        fallback_count=fallback_count,
    )


def build_silkscreen_plan_from_live(
    context: BoardContext,
    profile: EngineeringProfile,
    *,
    persisted_components: list[dict[str, Any]] | None = None,
    live_vias_mm: list[tuple[float, float, float]] | None = None,
) -> SilkscreenPlan:
    """Compute a zero-collision, zero-upside-down silkscreen plan directly from any existing board (plan-free)."""
    from src.engine.topology_discovery import legalized_from_live_board

    live_layout = legalized_from_live_board(context, persisted_components=persisted_components)
    return build_silkscreen_plan(
        context,
        live_layout,
        None,
        profile,
        live_vias_mm=live_vias_mm,
    )
