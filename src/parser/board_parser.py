"""Module 1: Normalize raw JLCEDA Pro board data into validated `BoardContext` (mm)."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.bridge.lceda_cli import (
    EdaCliError,
    LcedaCli,
    extract_cloud_uuid,
    is_cloud_project_ref,
    parse_project_ref,
    resolve_eprj3_entry,
)
from src.bridge.units import MIL_TO_MM, mil_to_mm, point_mil_to_mm
from src.schemas.board_context import (
    BBoxMm,
    BoardContext,
    BoardGeometry,
    CanvasOriginMil,
    ComponentCategory,
    ComponentInfo,
    DesignRules,
    DiffPairSpec,
    EdaMeta,
    KeepoutRegion,
    MountingHole,
    NetInfo,
    PinInfo,
    PoseMm,
    ProjectMeta,
    SchematicCluster,
    SizeMm,
    StackupInfo,
    StackupLayer,
)

from src.paths import get_bridge_script_path

PARSE_SCRIPT = get_bridge_script_path("parse_board.js")

# Standard SMD package size lookup (length_mm, width_mm) as fallback when pad span is tight
PACKAGE_SIZE_HINTS_MM: dict[str, tuple[float, float]] = {
    "0201": (0.8, 0.5),
    "0402": (1.2, 0.7),
    "0603": (1.8, 1.0),
    "0805": (2.2, 1.4),
    "1206": (3.4, 1.8),
    "1210": (3.4, 2.7),
    "SOT-23": (3.0, 2.5),
    "SOT-223": (6.7, 7.0),
    "SOP-8": (5.2, 6.2),
    "SOIC-8": (5.2, 6.2),
    "TSSOP-20": (6.7, 6.6),
    "LQFP-48": (9.2, 9.2),
    "LQFP-64": (12.2, 12.2),
    "QFN-32": (5.4, 5.4),
    "HC-49": (11.5, 4.8),
    "3225": (3.4, 2.7),
    "5032": (5.2, 3.4),
    "TYPE-C": (9.2, 7.5),
    "USB-C": (9.2, 7.5),
    "DB301V": (7.4, 7.4),
    "KF301": (7.8, 7.6),
    "XH2.54-6P": (17.5, 7.6),
    "XH2.54-4P": (12.5, 7.6),
    "XH2.54-2P": (7.5, 7.6),
    "XH2.54": (10.5, 7.6),
    "RVT1E221": (9.2, 6.8),
    "0630": (7.4, 6.8),
    "FXL0630": (7.4, 6.8),
    "SLO0630": (7.4, 6.8),
    "SMBJ": (7.2, 3.8),
    "SMAJ": (6.8, 3.0),
    "SS54": (7.5, 3.8),
    "SS34": (6.8, 3.0),
}

LAYER_ID_MAP = {
    1: "TOP",
    2: "BOTTOM",
}


def _extract_polygon_points_mil(poly_obj: Any) -> list[tuple[float, float]]:
    """Extract (x, y) pairs in mil from EasyEDA IPCB_Polygon source arrays.

    Handles:
    - Rectangle command: `["R", x, y, width, height, rotation_deg, corner_radius]`
      where `(x, y)` is top-left in EasyEDA Y-up coordinates (`y - height` is bottom).
    - Polyline / line command sequences: `[x1, y1, "L", x2, y2, ...]` or `["L", x1, y1, ...]`.
    - Nested complex polygon arrays: `[[...], [...]]`.
    """
    pts: list[tuple[float, float]] = []
    if not poly_obj:
        return pts

    def _rect_to_pts(x: float, y: float, w: float, h: float, rot_deg: float = 0.0) -> list[tuple[float, float]]:
        corners = [(0.0, 0.0), (w, 0.0), (w, -h), (0.0, -h)]
        rad = math.radians(rot_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        return [(x + dx * ca - dy * sa, y + dx * sa + dy * ca) for dx, dy in corners]

    def walk(seq: Any) -> None:
        if not isinstance(seq, list) or not seq:
            return
        if all(isinstance(el, list) for el in seq):
            # Take outer boundary (first ring) for complex polygon
            walk(seq[0])
            return
        if isinstance(seq[0], str) and seq[0].upper() == "R" and len(seq) >= 5:
            x, y, w, h = float(seq[1]), float(seq[2]), float(seq[3]), float(seq[4])
            rot = float(seq[5]) if len(seq) >= 6 and isinstance(seq[5], (int, float)) else 0.0
            pts.extend(_rect_to_pts(x, y, w, h, rot))
            return
        nums: list[float] = []
        i = 0
        while i < len(seq):
            item = seq[i]
            if isinstance(item, str):
                opcode = item.upper()
                if opcode == "R" and i + 4 < len(seq):
                    x, y, w, h = float(seq[i + 1]), float(seq[i + 2]), float(seq[i + 3]), float(seq[i + 4])
                    rot = float(seq[i + 5]) if i + 5 < len(seq) and isinstance(seq[i + 5], (int, float)) else 0.0
                    pts.extend(_rect_to_pts(x, y, w, h, rot))
                    i += 7
                    continue
                if opcode in {"L", "M"}:
                    i += 1
                    continue
                if opcode in {"ARC", "A"}:
                    # Skip arc angle parameter if followed by (angle, x, y)
                    i += 2
                    continue
                i += 1
                continue
            if isinstance(item, (int, float)):
                nums.append(float(item))
            i += 1
        for k in range(0, len(nums) - 1, 2):
            pts.append((nums[k], nums[k + 1]))

    walk(poly_obj)
    # Deduplicate consecutive identical points
    dedup: list[tuple[float, float]] = []
    for p in pts:
        if not dedup or math.hypot(p[0] - dedup[-1][0], p[1] - dedup[-1][1]) > 1e-3:
            dedup.append(p)
    if len(dedup) >= 2 and math.hypot(dedup[0][0] - dedup[-1][0], dedup[0][1] - dedup[-1][1]) <= 1e-3:
        dedup.pop()
    return dedup


def _chain_outline_lines_mil(lines: list[dict[str, Any]]) -> list[tuple[float, float]]:
    """Reconstruct a closed outline polygon from individual BOARD_OUTLINE line segments."""
    if not lines:
        return []
    segs = [
        ((float(ln["x1"]), float(ln["y1"])), (float(ln["x2"]), float(ln["y2"])))
        for ln in lines
    ]
    used = [False] * len(segs)
    chain: list[tuple[float, float]] = [segs[0][0], segs[0][1]]
    used[0] = True

    tol = 2.0  # 2 mil (~0.05 mm) endpoint snap tolerance
    for _ in range(len(segs) - 1):
        tail = chain[-1]
        found_idx = -1
        next_pt: tuple[float, float] | None = None
        for idx, (a, b) in enumerate(segs):
            if used[idx]:
                continue
            if math.hypot(a[0] - tail[0], a[1] - tail[1]) <= tol:
                found_idx = idx
                next_pt = b
                break
            if math.hypot(b[0] - tail[0], b[1] - tail[1]) <= tol:
                found_idx = idx
                next_pt = a
                break
        if found_idx < 0 or next_pt is None:
            break
        used[found_idx] = True
        chain.append(next_pt)

    if len(chain) >= 2 and math.hypot(chain[0][0] - chain[-1][0], chain[0][1] - chain[-1][1]) <= tol:
        chain.pop()
    return chain


def _extract_hole_diameter_mm(hole_obj: Any) -> float:
    if not hole_obj:
        return 0.0
    if isinstance(hole_obj, (int, float)):
        return mil_to_mm(float(hole_obj)) if hole_obj > 0 else 0.0
    if isinstance(hole_obj, list):
        # EasyEDA pad hole format: e.g. ["ROUND", dia_mil] or ["SLOT", w_mil, h_mil]
        nums = [float(x) for x in hole_obj if isinstance(x, (int, float)) and float(x) > 0]
        return mil_to_mm(max(nums)) if nums else 0.0
    if isinstance(hole_obj, dict):
        for key in ("diameter", "holeDiameter", "width", "radius"):
            val = hole_obj.get(key)
            if isinstance(val, (int, float)) and val > 0:
                return mil_to_mm(val * 2.0 if key == "radius" else val)
    return 0.0


def _extract_pad_extent_mm(pad_obj: Any) -> tuple[float, float]:
    """Extract approximate pad (width_mm, height_mm) from EasyEDA pad geometry."""
    if isinstance(pad_obj, list):
        nums = [float(x) for x in pad_obj if isinstance(x, (int, float)) and float(x) > 0]
        if len(nums) >= 2:
            return (mil_to_mm(nums[0]), mil_to_mm(nums[1]))
        if len(nums) == 1:
            d = mil_to_mm(nums[0])
            return (d, d)
    if isinstance(pad_obj, dict):
        w = pad_obj.get("width") or pad_obj.get("diameter") or 0
        h = pad_obj.get("height") or pad_obj.get("diameter") or 0
        if w > 0 and h > 0:
            return (mil_to_mm(w), mil_to_mm(h))
    return (0.6, 0.6)


def extract_footprint_local_bbox_mm(elib_bytes: bytes) -> tuple[float, float, float, float] | None:
    """Extract exact unrotated component-local housing bounds `(min_x, min_y, max_x, max_y)` in mm
    from a JLCEDA Pro `.elib` zip (`.elibu` Layer 48 COMPONENT_SHAPE / silkscreen + copper pads).

    Explicitly ignores Layer 49 (pin-1 dot marks), Layer 13 (document notes/dimensions), and text attrs.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(elib_bytes))
    except Exception:
        return None
    elibu_names = [n for n in zf.namelist() if n.lower().endswith(".elibu")]
    if not elibu_names:
        return None

    try:
        txt = zf.read(elibu_names[0]).decode("utf-8", errors="replace")
    except Exception:
        return None

    # Separate buckets so Layer 48 (COMPONENT_SHAPE) is preferred when present, falling back to silkscreen/assembly
    shape_pts: list[tuple[float, float]] = []
    silk_pts: list[tuple[float, float]] = []
    pad_pts: list[tuple[float, float]] = []

    def _collect_path_pts(path_obj: Any, bucket: list[tuple[float, float]]) -> None:
        if not isinstance(path_obj, list) or not path_obj:
            return
        if all(isinstance(el, list) for el in path_obj):
            for sub in path_obj:
                _collect_path_pts(sub, bucket)
            return
        first = path_obj[0]
        if isinstance(first, str):
            op = first.upper()
            if op == "CIRCLE" and len(path_obj) >= 4:
                cx, cy, r = float(path_obj[1]), float(path_obj[2]), abs(float(path_obj[3]))
                bucket.extend([(cx - r, cy - r), (cx + r, cy + r)])
                return
            if op == "R" and len(path_obj) >= 5:
                pts = _extract_polygon_points_mil(path_obj)
                bucket.extend(pts)
                return
        pts = _extract_polygon_points_mil(path_obj)
        bucket.extend(pts)

    for ln in txt.splitlines():
        if "||" not in ln:
            continue
        hdr_s, body_s = ln.split("||", 1)
        body_s = body_s.rstrip("|").strip()
        try:
            hdr = json.loads(hdr_s)
            rec_type = str(hdr.get("type") or "").upper()
            if rec_type not in {"POLY", "LINE", "ARC", "CIRCLE", "PAD"}:
                continue
            body = json.loads(body_s)
        except Exception:
            continue

        layer_id = int(body.get("layerId", 0) or 0)
        if rec_type == "PAD":
            cx = body.get("centerX")
            cy = body.get("centerY")
            if not isinstance(cx, (int, float)) or not isinstance(cy, (int, float)):
                continue
            dp = body.get("defaultPad") or {}
            pw = float(dp.get("width") or 0.0)
            ph = float(dp.get("height") or pw)
            ang = float(body.get("padAngle") or 0.0) % 180.0
            if 45.0 <= ang <= 135.0:
                pw, ph = ph, pw
            pad_pts.extend(
                [
                    (float(cx) - pw * 0.5, float(cy) - ph * 0.5),
                    (float(cx) + pw * 0.5, float(cy) + ph * 0.5),
                ]
            )
            continue

        # Target bucket by layer: 48 = COMPONENT_SHAPE; 3/4 = Silkscreen; 9/10 = Assembly
        if layer_id == 48:
            target = shape_pts
        elif layer_id in {3, 4, 9, 10}:
            target = silk_pts
        else:
            continue

        if rec_type == "POLY" and "path" in body:
            _collect_path_pts(body["path"], target)
        elif rec_type == "LINE":
            x1, y1 = body.get("startX"), body.get("startY")
            x2, y2 = body.get("endX"), body.get("endY")
            if all(isinstance(v, (int, float)) for v in (x1, y1, x2, y2)):
                target.extend([(float(x1), float(y1)), (float(x2), float(y2))])
        elif rec_type == "CIRCLE":
            cx, cy, r = body.get("centerX"), body.get("centerY"), body.get("radius")
            if all(isinstance(v, (int, float)) for v in (cx, cy, r)):
                rf = abs(float(r))
                target.extend([(float(cx) - rf, float(cy) - rf), (float(cx) + rf, float(cy) + rf)])

    body_pts = (shape_pts if shape_pts else silk_pts) + pad_pts
    if len(body_pts) < 2:
        return None

    xs = [mil_to_mm(p[0]) for p in body_pts]
    ys = [mil_to_mm(p[1]) for p in body_pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    # Sanity guard against corrupted or massive stray drawing primitives (> 120mm)
    if (max_x - min_x) > 120.0 or (max_y - min_y) > 120.0 or (max_x - min_x) < 0.2 or (max_y - min_y) < 0.2:
        return None
    return (round(min_x, 4), round(min_y, 4), round(max_x, 4), round(max_y, 4))


def _estimate_body_size_mm(
    footprint: str,
    name: str,
    pins: list[PinInfo],
    raw_pins: list[dict[str, Any]],
    rotation_deg: float,
) -> SizeMm:
    """Compute rotation-normalized (unrotated) component body size in mm."""
    # Rotate pin offsets back by -rotation_deg into local footprint frame
    rad = math.radians(-rotation_deg)
    cos_a, sin_a = math.cos(rad), math.sin(rad)

    xs: list[float] = []
    ys: list[float] = []
    for p, rp in zip(pins, raw_pins):
        lx = p.rel_x_mm * cos_a - p.rel_y_mm * sin_a
        ly = p.rel_x_mm * sin_a + p.rel_y_mm * cos_a
        pw, ph = _extract_pad_extent_mm(rp.get("pad"))
        xs.extend([lx - pw / 2.0, lx + pw / 2.0])
        ys.extend([ly - ph / 2.0, ly + ph / 2.0])

    pad_w = (max(xs) - min(xs)) if len(xs) >= 2 else 0.0
    pad_h = (max(ys) - min(ys)) if len(ys) >= 2 else 0.0

    # Add small silkscreen/courtyard margin around pads (0.4 mm total)
    est_w = pad_w + 0.4 if pad_w > 0.2 else 0.0
    est_h = pad_h + 0.4 if pad_h > 0.2 else 0.0

    # Apply package hint floor if footprint/name matches standard package
    text = f"{footprint} {name}".upper()
    for pkg_key, (hw, hh) in PACKAGE_SIZE_HINTS_MM.items():
        if pkg_key in text:
            est_w = max(est_w, hw)
            est_h = max(est_h, hh)
            break

    # Final safe lower bound
    est_w = max(round(est_w, 3), 1.2)
    est_h = max(round(est_h, 3), 1.0)
    return SizeMm(width=est_w, height=est_h)


def parse_capacitance_farads(text: str | None) -> float | None:
    """Parse common SMD/THT capacitor value strings (e.g. '100nF', '0.1uF', '10uF', '18pF', '104') into Farads."""
    if not text:
        return None
    s = str(text).strip()
    if not s:
        return None
    # Explicit unit form: e.g. 100nF, 0.1uF, 4.7µF, 22u, 18pF, 100p, 1mF
    m = re.search(
        r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(p|n|u|µ|μ|m)f?(?![A-Za-z0-9])",
        s,
        flags=re.IGNORECASE,
    )
    if m:
        val = float(m.group(1))
        unit = m.group(2).lower()
        scale = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3}.get(unit)
        if scale and val > 0:
            return val * scale
    # RKM shorthand: e.g. 4u7, 2n2, 100p0, 0u1
    m_rkm = re.search(
        r"(?<![A-Za-z0-9.])(\d+)(p|n|u|µ|μ)(\d+)(?![A-Za-z0-9])",
        s,
        flags=re.IGNORECASE,
    )
    if m_rkm:
        val = float(f"{m_rkm.group(1)}.{m_rkm.group(3)}")
        unit = m_rkm.group(2).lower()
        scale = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6}.get(unit)
        if scale and val > 0:
            return val * scale
    # 3-digit EIA code (e.g. '104' = 100nF, '106' = 10uF) when standalone
    m_eia = re.fullmatch(r"([1-9]\d)([0-7])", s)
    if m_eia:
        return int(m_eia.group(1)) * (10 ** int(m_eia.group(2))) * 1e-12
    return None


def _classify_net(net_name: str, diff_net_set: set[str]) -> str:
    upper = net_name.upper()
    if upper in diff_net_set or re.search(r"(_DP|_DM|_P|_N|D\+|D-|TX\+|TX-|RX\+|RX-)$", upper):
        if any(k in upper for k in ("USB", "ETH", "CAN", "HDMI", "LVDS", "DIFF", "D+", "D-", "DP", "DM")):
            return "DIFF"
    if re.search(r"(^|_)(GND|VSS|AGND|DGND|PGND)($|_)", upper):
        return "GROUND"
    if upper.startswith("LED_"):
        return "SIGNAL"
    if re.search(r"_(DET|SENSE|MON|FB|PG|EN|STAT|FLT|OC|ISET|OVCURJ|PWREN)$", upper):
        return "SIGNAL"
    if (
        re.search(
            r"(^|_)(VCC|VDD|VBUS|VIN\d*|VOUT\d*|VBAT|VM|VSYS|PVCC|5V0?|3V3|3\.3V|1V8|12V|24V|AVDD|DVDD|PWR_IN|PWR_OUT)($|_)",
            upper,
        )
        or re.match(r"^[+-]?\d+V\d+([_-][A-Z0-9]+)*$", upper)
        or upper in {"PWR", "POWER", "IN+", "OUT+", "VIN+", "VOUT+", "+5V", "+3V3", "+3.3V", "+12V", "+24V"}
    ):
        return "POWER"
    if re.search(r"(SWCLK|SWDIO|JTAG|TCK|TMS|TDI|TDO)", upper):
        return "SIGNAL"
    if re.search(r"(CLK|XTAL|OSC|HSE|LSE|MCLK|SCLK|SCK)", upper):
        return "CLOCK"
    if re.search(r"(ADC|AIN|VREF|ANALOG|MIC|DAC)", upper):
        return "ANALOG"
    return "SIGNAL"


def _classify_component(
    designator: str,
    name: str,
    footprint: str,
    pins: list[PinInfo],
    net_types: dict[str, str],
) -> tuple[ComponentCategory, bool]:
    des = designator.upper()
    text = f"{name} {footprint}".upper()
    fp_u = footprint.upper()
    pin_nets = {p.net for p in pins if p.net}

    conn_keywords = (
        "USB", "TYPE-C", "HDR", "HEADER", "CONN", "JACK", "DC-005",
        "XH", "PH2.0", "SWD", "TERMINAL", "SCREW", "DB301", "KF301",
        "KF128", "WJ350", "JST", "SH1.0", "GH1.25", "XT30", "XT60", "DS1023",
    )
    ic_pkg_keywords = (
        "QFN", "DFN", "LQFP", "TQFP", "QFP", "SOP-", "SOIC", "TSSOP", "SSOP",
        "MSOP", "SOT-23", "SOT23", "SOT-223", "SOT-363", "BGA", "WSON", "SON-",
        "WLCSP", "TO-252", "TO-263", "DIP-",
    )
    if (
        des.startswith("MH")
        or "MOUNT" in text
        or "HOLE" in text
        or (des.startswith("H") and len(pins) <= 1 and not any(k in text for k in conn_keywords))
    ):
        return ("MOUNTING", False)
    if des.startswith(("J", "P", "CN", "CON", "FPC", "FFC")):
        return ("INTERFACE_CONN", True)
    if des.startswith("C"):
        has_power = any(net_types.get(n) == "POWER" for n in pin_nets)
        has_gnd = any(net_types.get(n) == "GROUND" for n in pin_nets)
        if has_power and has_gnd:
            return ("DECOUPLING_CAP", False)
        return ("PASSIVE", False)
    if des.startswith(("R", "RN", "FB")):
        return ("PASSIVE", False)
    if (
        re.match(r"^F\d+$", des)
        or des.startswith(("FU", "PTC", "TVS", "ESD"))
        or any(
            k in text
            for k in ("FUSE", "PTC", "PPTC", "TVS", "ESD", "USBLC", "SRV05", "SMBJ", "SMAJ", "SMCJ", "POLY", "TPD2E", "TPD4E", "PESD")
        )
    ):
        return ("PROTECTION", False)
    # Prevent IC packages (e.g. TUSB321 in X2QFN-12 whose description mentions "USB Type-C")
    # from being misclassified as edge connectors, while still preserving OSHWHub U*-designated
    # screw terminals (DB301V) & XH2.54 headers!
    is_ic_package = des.startswith("U") and any(k in fp_u for k in ic_pkg_keywords)
    if (
        not is_ic_package
        and (
            des.startswith("USB")
            or (des.startswith("H") and len(pins) >= 2)
            or any(k in text for k in conn_keywords)
        )
    ):
        return ("INTERFACE_CONN", True)
    if des.startswith(("SW", "KEY", "BTN")) or (
        des.startswith(("K", "S")) and any(k in text for k in ("SW", "SWITCH", "KEY", "BUTTON", "TACT", "TS-"))
    ):
        return ("LED_KEY", True)
    if des.startswith("LED") or (des.startswith("D") and "LED" in text):
        return ("LED_KEY", False)
    if des.startswith(("Y", "X")) or any(k in text for k in ("XTAL", "CRYSTAL", "OSC", "MHZ", "KHZ")):
        return ("CRYSTAL", False)
    if des.startswith("L") or "IND" in text:
        return ("INDUCTOR", False)
    if des.startswith("U"):
        if any(k in text for k in ("SI23", "AO34", "PMOS", "NMOS", "MOSFET", "IRF")):
            return ("OTHER", False)
        if any(
            k in text
            for k in (
                "1117", "LDO", "BUCK", "BOOST", "MP1584", "MP23", "MP24", "TPS",
                "SY80", "ME6211", "LM25", "LM78", "RT9013", "RT82", "XC6206",
                "HT7333", "AP2112", "XL40", "XL60", "MT3608", "SX1308", "REG",
            )
        ):
            return ("POWER_IC", False)
        if any(
            k in text
            for k in ("STM32", "ESP32", "RP2040", "CH32", "ATMEGA", "GD32", "NRF", "MCU", "MSP430", "PIC", "STC")
        ) or len(pins) >= 16:
            return ("MCU", False)
    return ("OTHER", False)


def _cluster_schematic_components(
    sch_comps: list[dict[str, Any]],
    valid_designators: set[str],
    distance_threshold_sch: float = 220.0,
) -> list[SchematicCluster]:
    """Single-linkage spatial clustering on schematic coordinates per sheet."""
    by_sheet: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sc in sch_comps:
        des = str(sc.get("designator") or "").strip()
        if des and des in valid_designators:
            by_sheet[str(sc.get("sheetName") or "P1")].append(sc)

    clusters: list[SchematicCluster] = []
    cluster_idx = 1
    for sheet_name, items in sorted(by_sheet.items()):
        n = len(items)
        parent = list(range(n))

        def find(a: int) -> int:
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for i in range(n):
            for j in range(i + 1, n):
                dx = float(items[i]["x"]) - float(items[j]["x"])
                dy = float(items[i]["y"]) - float(items[j]["y"])
                if math.hypot(dx, dy) <= distance_threshold_sch:
                    ri, rj = find(i), find(j)
                    if ri != rj:
                        parent[ri] = rj

        groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for i in range(n):
            groups[find(i)].append(items[i])

        for grp in groups.values():
            des_list = sorted({str(it["designator"]) for it in grp})
            cx = round(sum(float(it["x"]) for it in grp) / len(grp), 2)
            cy = round(sum(float(it["y"]) for it in grp) / len(grp), 2)
            clusters.append(
                SchematicCluster(
                    cluster_id=f"SCH-C{cluster_idx:02d}",
                    sheet_name=sheet_name,
                    label_hint=None,
                    designators=des_list,
                    centroid_sch=(cx, cy),
                )
            )
            cluster_idx += 1
    return clusters


def _extract_design_rules(raw_rules: dict[str, Any]) -> DesignRules:
    cfg = raw_rules.get("config") or {}
    # Conservative JLC 2/4-layer defaults in mm when rule keys vary across EDA builds
    min_clearance_mm = 0.15
    min_trace_width_mm = 0.15
    min_via_drill_mm = 0.30
    min_via_diameter_mm = 0.60

    def _find_numeric(obj: Any, keys: tuple[str, ...]) -> float | None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k.lower() in keys and isinstance(v, (int, float)) and v > 0:
                    return float(v)
            for v in obj.values():
                hit = _find_numeric(v, keys)
                if hit is not None:
                    return hit
        elif isinstance(obj, list):
            for item in obj:
                hit = _find_numeric(item, keys)
                if hit is not None:
                    return hit
        return None

    c_mil = _find_numeric(cfg, ("clearance", "minclearance", "tracktotrack"))
    w_mil = _find_numeric(cfg, ("trackwidth", "mintrackwidth", "linewidth"))
    vd_mil = _find_numeric(cfg, ("viadrill", "viaborediameter", "minviadrill"))
    vo_mil = _find_numeric(cfg, ("viadiameter", "minviadiameter"))
    if c_mil:
        min_clearance_mm = max(0.08, mil_to_mm(c_mil))
    if w_mil:
        min_trace_width_mm = max(0.08, mil_to_mm(w_mil))
    if vd_mil:
        min_via_drill_mm = max(0.15, mil_to_mm(vd_mil))
    if vo_mil:
        min_via_diameter_mm = max(min_via_drill_mm + 0.15, mil_to_mm(vo_mil))

    # JLCEDA Pro v4.1+ stores native via rules under Physics["Via Size"].viaSize.form (typically unit="mm")
    via_size_bucket = (cfg.get("Physics") or {}).get("Via Size") or {}
    if isinstance(via_size_bucket, dict):
        vs_obj = next(
            (v for v in via_size_bucket.values() if isinstance(v, dict) and v.get("isSetDefault")),
            next((v for v in via_size_bucket.values() if isinstance(v, dict)), None),
        )
        if isinstance(vs_obj, dict) and isinstance(vs_obj.get("form"), dict):
            vs_unit = str(vs_obj.get("unit") or "mm").lower()
            vs_form = vs_obj["form"]
            to_mm = (lambda x: mil_to_mm(float(x))) if vs_unit == "mil" else (lambda x: float(x))
            v_in_min = vs_form.get("viaInnerdiameterMin") or vs_form.get("viaInnerdiameterDefault")
            v_out_min = vs_form.get("viaOuterdiameterMin") or vs_form.get("viaOuterdiameterDefault")
            if isinstance(v_in_min, (int, float)) and v_in_min > 0:
                min_via_drill_mm = max(0.15, to_mm(v_in_min))
            if isinstance(v_out_min, (int, float)) and v_out_min > 0:
                min_via_diameter_mm = max(min_via_drill_mm + 0.15, to_mm(v_out_min))

    diff_pairs: list[DiffPairSpec] = []
    for dp in raw_rules.get("diffPairs") or []:
        if isinstance(dp, dict) and dp.get("positiveNet") and dp.get("negativeNet"):
            diff_pairs.append(
                DiffPairSpec(
                    name=str(dp.get("name") or f"{dp['positiveNet']}/{dp['negativeNet']}"),
                    pos_net=str(dp["positiveNet"]),
                    neg_net=str(dp["negativeNet"]),
                    max_skew_mm=None,
                )
            )

    return DesignRules(
        rule_config_name=str(raw_rules.get("configName") or "Default"),
        min_clearance_mm=round(min_clearance_mm, 4),
        min_trace_width_mm=round(min_trace_width_mm, 4),
        min_via_drill_mm=round(min_via_drill_mm, 4),
        min_via_diameter_mm=round(min_via_diameter_mm, 4),
        net_classes=list(raw_rules.get("netClasses") or []),
        diff_pairs=diff_pairs,
        equal_length_groups=list(raw_rules.get("eqGroups") or []),
    )


def normalize_raw_board(
    raw: dict[str, Any],
    *,
    project_path: str | Path,
    cli_version: str,
    run_mode: str = "ONLINE",
) -> BoardContext:
    """Convert raw mil JSON emitted by `parse_board.js` into a validated `BoardContext`."""
    origin_raw = raw.get("canvasOrigin") or {}
    origin = CanvasOriginMil(
        offset_x=float(origin_raw.get("offsetX", 0.0)),
        offset_y=float(origin_raw.get("offsetY", 0.0)),
    )

    rules = _extract_design_rules(raw.get("rules") or {})
    diff_net_set = {n for dp in rules.diff_pairs for n in (dp.pos_net, dp.neg_net)}

    # 1. Build net map & classify net types first
    net_to_pins: dict[str, list[str]] = defaultdict(list)
    for rc in raw.get("components") or []:
        des = str(rc.get("designator") or rc.get("primitiveId"))
        for rp in rc.get("pins") or []:
            net_name = rp.get("net")
            if net_name:
                net_to_pins[str(net_name)].append(f"{des}.{rp.get('padNumber', '')}")

    all_net_uppers = {n.upper() for n in net_to_pins}
    has_hbridge_motor_bus = bool(all_net_uppers & {"BIN1", "BIN2", "PWMA", "PWMB", "STBY", "AO1", "BO1"})
    net_types = {}
    for n in net_to_pins:
        nt = _classify_net(n, diff_net_set)
        if nt == "ANALOG" and has_hbridge_motor_bus and re.match(r"^AIN[12]$", n.upper()):
            nt = "SIGNAL"
        net_types[n] = nt
    nets = [
        NetInfo(name=n, net_type=net_types[n], pin_refs=sorted(set(prefs)))  # type: ignore[arg-type]
        for n, prefs in sorted(net_to_pins.items())
    ]

    # 2. Pre-extract true asymmetric local footprint bounds from embedded `.elib` files
    fp_bounds_cache: dict[str, tuple[float, float, float, float]] = {}
    for fp_uuid, fp_b64 in (raw.get("footprintFiles") or {}).items():
        if not fp_uuid or not fp_b64:
            continue
        try:
            bounds = extract_footprint_local_bbox_mm(base64.b64decode(str(fp_b64)))
            if bounds is not None:
                fp_bounds_cache[str(fp_uuid)] = bounds
        except Exception:
            pass

    # 2b. Build components
    components: list[ComponentInfo] = []
    mounting_holes: list[MountingHole] = []

    for rc in raw.get("components") or []:
        cx_mm, cy_mm = point_mil_to_mm(rc.get("x", 0.0), rc.get("y", 0.0))
        rot = float(rc.get("rotation", 0.0)) % 360.0
        raw_pins = rc.get("pins") or []
        pins: list[PinInfo] = []
        tht_count = 0
        smd_count = 0
        for rp in raw_pins:
            px_mm, py_mm = point_mil_to_mm(rp.get("x", 0.0), rp.get("y", 0.0))
            hole_dia = _extract_hole_diameter_mm(rp.get("hole"))
            is_tht = hole_dia > 0.05 or int(rp.get("layer", 1)) == 12
            if is_tht:
                tht_count += 1
            else:
                smd_count += 1
            pw_mm, ph_mm = _extract_pad_extent_mm(rp.get("pad"))
            pins.append(
                PinInfo(
                    pad_number=str(rp.get("padNumber", "")),
                    pin_name=None,
                    net=str(rp["net"]) if rp.get("net") else None,
                    rel_x_mm=round(px_mm - cx_mm, 4),
                    rel_y_mm=round(py_mm - cy_mm, 4),
                    abs_x_mm=px_mm,
                    abs_y_mm=py_mm,
                    pad_width_mm=round(pw_mm, 4) if pw_mm > 0 else None,
                    pad_height_mm=round(ph_mm, 4) if ph_mm > 0 else None,
                    is_through_hole=is_tht,
                )
            )

        # Compute minimum center-to-center pitch to nearest different-net pin on the same component
        if len(pins) >= 2:
            for idx_a, pa in enumerate(pins):
                min_d: float | None = None
                for idx_b, pb in enumerate(pins):
                    if idx_a == idx_b:
                        continue
                    if pa.net and pb.net and pa.net == pb.net:
                        continue
                    d = math.hypot(pa.rel_x_mm - pb.rel_x_mm, pa.rel_y_mm - pb.rel_y_mm)
                    if d > 0.05 and (min_d is None or d < min_d):
                        min_d = d
                if min_d is not None:
                    pa.min_adj_pitch_mm = round(min_d, 4)

        if tht_count > 0 and smd_count > 0:
            mount_type = "MIXED"
        elif tht_count > 0:
            mount_type = "THT"
        elif smd_count > 0:
            mount_type = "SMD"
        else:
            mount_type = "UNKNOWN"

        other_props = rc.get("otherProperty") or {}
        lcsc_part = rc.get("supplierId") or other_props.get("Supplier Part") or other_props.get("LCSC Part")
        if lcsc_part is not None:
            lcsc_part = str(lcsc_part).strip() or None
        mpn = rc.get("manufacturerId") or other_props.get("Manufacturer Part")
        if mpn is not None:
            mpn = str(mpn).strip() or None
        value = other_props.get("Value") or other_props.get("value")
        if value is not None:
            value = str(value).strip() or None

        des = str(rc.get("designator") or rc.get("primitiveId"))
        raw_name = str(rc.get("name") or "").strip()
        if raw_name.startswith("={") and raw_name.endswith("}"):
            ref_key = raw_name[2:-1].strip()
            resolved = (
                other_props.get(ref_key)
                or (mpn if "manufacturer part" in ref_key.lower() else None)
                or (value if ref_key.lower() == "value" else None)
                or (lcsc_part if "supplier" in ref_key.lower() else None)
                or mpn
                or value
            )
            name = str(resolved).strip() if resolved else des
        else:
            name = raw_name or mpn or value or des
        footprint = str(rc.get("footprint") or "")
        fp_uuid = str(rc.get("footprintUuid") or "")
        body_bounds_local = fp_bounds_cache.get(fp_uuid)
        if body_bounds_local is not None:
            bminx, bminy, bmaxx, bmaxy = body_bounds_local
            body_size = SizeMm(
                width=round(max(0.5, bmaxx - bminx), 3),
                height=round(max(0.5, bmaxy - bminy), 3),
            )
        else:
            body_size = _estimate_body_size_mm(footprint, name, pins, raw_pins, rot)
        cat_hint, is_edge = _classify_component(des, name, footprint, pins, net_types)
        layer_str = LAYER_ID_MAP.get(int(rc.get("layer", 1)), "TOP")

        # Treat single-hole mounting footprint components as mounting holes too
        if cat_hint == "MOUNTING" and len(raw_pins) == 1:
            hole_d = _extract_hole_diameter_mm(raw_pins[0].get("hole")) or 3.2
            mounting_holes.append(
                MountingHole(
                    id=des,
                    x_mm=cx_mm,
                    y_mm=cy_mm,
                    drill_diameter_mm=round(hole_d, 3),
                    keepout_radius_mm=round(max(hole_d * 0.9, hole_d / 2.0 + 1.2), 3),
                    net=pins[0].net if pins else None,
                )
            )

        components.append(
            ComponentInfo(
                primitive_id=str(rc["primitiveId"]),
                designator=des,
                name=name,
                value=value,
                lcsc_part=lcsc_part,
                manufacturer=str(rc["manufacturer"]) if rc.get("manufacturer") else None,
                mpn=mpn,
                footprint=footprint,
                mount_type=mount_type,  # type: ignore[arg-type]
                layer=layer_str,  # type: ignore[arg-type]
                current_pose=PoseMm(x_mm=cx_mm, y_mm=cy_mm, rotation_deg=round(rot, 2)),
                body_size_mm=body_size,
                body_bounds_local_mm=body_bounds_local,
                pins=pins,
                category_hint=cat_hint,
                is_edge_candidate=is_edge,
                locked=bool(rc.get("locked", False)),
            )
        )

    # 3. Standalone mounting holes (through-hole pads with drill >= 1.5 mm)
    for sp in raw.get("standalonePads") or []:
        hole_d = _extract_hole_diameter_mm(sp.get("hole"))
        if hole_d >= 1.5:
            hx, hy = point_mil_to_mm(sp.get("x", 0.0), sp.get("y", 0.0))
            mounting_holes.append(
                MountingHole(
                    id=str(sp.get("id") or f"MH-{len(mounting_holes) + 1}"),
                    x_mm=hx,
                    y_mm=hy,
                    drill_diameter_mm=round(hole_d, 3),
                    keepout_radius_mm=round(max(hole_d * 0.9, hole_d / 2.0 + 1.2), 3),
                    net=str(sp["net"]) if sp.get("net") else None,
                )
            )

    # 4. Reconstruct board outline polygon in mm
    outline_pts_mil: list[tuple[float, float]] = []
    for pl in raw.get("outlinePolylines") or []:
        pts = _extract_polygon_points_mil(pl.get("polygon"))
        if len(pts) >= 3 and len(pts) > len(outline_pts_mil):
            outline_pts_mil = pts
    if len(outline_pts_mil) < 3:
        chained = _chain_outline_lines_mil(raw.get("outlineLines") or [])
        if len(chained) >= 3:
            outline_pts_mil = chained

    if len(outline_pts_mil) >= 3:
        outline_mm = [point_mil_to_mm(x, y) for x, y in outline_pts_mil]
    else:
        # Fallback bounding box around components/holes with 5 mm margin
        xs = [c.current_pose.x_mm for c in components] + [h.x_mm for h in mounting_holes]
        ys = [c.current_pose.y_mm for c in components] + [h.y_mm for h in mounting_holes]
        if xs and ys:
            x0, x1 = min(xs) - 10.0, max(xs) + 10.0
            y0, y1 = min(ys) - 10.0, max(ys) + 10.0
        else:
            x0, y0, x1, y1 = 0.0, 0.0, 50.0, 40.0
        outline_mm = [(round(x0, 3), round(y0, 3)), (round(x1, 3), round(y0, 3)), (round(x1, 3), round(y1, 3)), (round(x0, 3), round(y1, 3))]

    ox = [p[0] for p in outline_mm]
    oy = [p[1] for p in outline_mm]
    bbox = BBoxMm(
        min_x=round(min(ox), 4),
        min_y=round(min(oy), 4),
        max_x=round(max(ox), 4),
        max_y=round(max(oy), 4),
        width=round(max(max(ox) - min(ox), 1.0), 4),
        height=round(max(max(oy) - min(oy), 1.0), 4),
    )

    # 5. Keepout regions
    keepouts: list[KeepoutRegion] = []
    for kr in raw.get("keepoutRegions") or []:
        pts_mil = _extract_polygon_points_mil(kr.get("polygon"))
        if len(pts_mil) >= 3:
            keepouts.append(
                KeepoutRegion(
                    id=str(kr.get("id") or f"KO-{len(keepouts) + 1}"),
                    layer=str(kr.get("layer", "ALL")),
                    rule_type=str(kr.get("ruleType", "KEEPOUT")),
                    polygon_mm=[point_mil_to_mm(x, y) for x, y in pts_mil],
                )
            )

    # 6. Stackup layers (multi-layer ready; strictly respect active copperLayerCount)
    copper_count = max(1, int(raw.get("copperLayerCount") or 2))
    active_copper_ids = {1} if copper_count == 1 else ({1, 2} | set(range(15, 15 + max(0, copper_count - 2))))
    stack_layers: list[StackupLayer] = []
    for lyr in raw.get("allLayers") or []:
        lid = int(lyr.get("id", 0))
        if lid in active_copper_ids:
            stack_layers.append(
                StackupLayer(
                    layer_id=lid,
                    name=str(lyr.get("name") or f"Layer{lid}"),
                    type=str(lyr.get("type") or "SIGNAL"),
                    thickness_mm=None,
                )
            )

    # 7. Schematic clusters
    valid_des = {c.designator for c in components}
    clusters = _cluster_schematic_components(raw.get("schematicComponents") or [], valid_des)

    proj = raw.get("project") or {}
    norm_mode = run_mode if run_mode in {"ONLINE", "HALF_OFFLINE", "OFFLINE"} else "ONLINE"

    if is_cloud_project_ref(project_path):
        norm_project_path = str(project_path).strip()
        fallback_name = extract_cloud_uuid(project_path) or "cloud_project"
    else:
        norm_project_path = str(Path(project_path).resolve()).replace("\\", "/")
        fallback_name = Path(project_path).stem

    return BoardContext(
        schema_version="1.0",
        project=ProjectMeta(
            name=str(proj.get("name") or fallback_name),
            project_path=norm_project_path,
            project_uuid=str(proj.get("uuid") or ""),
            board_name=str(proj.get("boardName") or "Board1"),
            pcb_uuid=str(proj.get("pcbUuid") or ""),
            parsed_at=datetime.now(timezone.utc),
        ),
        eda_meta=EdaMeta(
            cli_version=cli_version,
            run_mode=norm_mode,  # type: ignore[arg-type]
            internal_unit="mm",
            eda_data_unit="mil",
            mil_to_mm=MIL_TO_MM,
            canvas_origin_mil=origin,
        ),
        board=BoardGeometry(
            outline_polygon_mm=outline_mm,
            bbox_mm=bbox,
            mounting_holes=mounting_holes,
            keepout_regions=keepouts,
        ),
        stackup=StackupInfo(copper_layer_count=copper_count, layers=stack_layers),
        design_rules=rules,
        components=components,
        nets=nets,
        schematic_clusters=clusters,
    )


def parse_eprj3_project(
    project_path: str | Path,
    *,
    board_name: str | None = None,
    cli: LcedaCli | None = None,
    headless: bool = True,
    skip_schematic: bool = False,
) -> BoardContext:
    """Open a `.eprj3`, `.epro2`, or `cloud:<uuid>` project via `lceda-pro` and return `BoardContext`."""
    client = cli or LcedaCli()
    ref = parse_project_ref(project_path)
    version = client.get_version()
    run_mode = client.mode_query()

    args_dict: dict[str, Any] = {}
    if board_name:
        args_dict["boardName"] = board_name
    if skip_schematic:
        args_dict["skipSchematic"] = True
    args = args_dict or None
    if ref.kind == "cloud" and ref.cloud_uuid:
        if str(run_mode).upper() != "ONLINE":
            raise EdaCliError(
                f"Cannot open cloud project '{project_path}' while client run mode is '{run_mode}'. "
                "Switch JLCEDA Pro desktop client to ONLINE mode and sign in first.",
                code="CLOUD_REQUIRES_ONLINE_MODE",
            )
        with client.open_cloud_project(ref.cloud_uuid, headless=headless) as cs:
            raw = client.invoke_file(
                cs.session.session_id,
                PARSE_SCRIPT,
                args=args,
                timeout_ms=90000,
            )
        source_label: str | Path = f"cloud:{ref.cloud_uuid}"
    elif ref.kind == "epro" and ref.path is not None:
        if str(run_mode).upper() != "ONLINE":
            raise EdaCliError(
                f"Parsing `.epro2`/`.epro` archive '{ref.path}' requires JLCEDA Pro ONLINE mode "
                f"(current mode: '{run_mode}').",
                code="CLOUD_REQUIRES_ONLINE_MODE",
            )
        tmp_cloud = client.import_epro2_to_cloud(
            ref.path,
            friendly_name=f"_zhibu_tmp_parse_{ref.path.stem}",
            description="Temporary parse workspace created by zhibu-layout prepare",
        )
        try:
            with client.open_cloud_project(tmp_cloud.uuid, headless=headless) as cs:
                raw = client.invoke_file(
                    cs.session.session_id,
                    PARSE_SCRIPT,
                    args=args,
                    timeout_ms=90000,
                )
        finally:
            try:
                client.delete_cloud_project(tmp_cloud.uuid)
            except Exception:
                pass
        source_label = ref.path
    else:
        if str(run_mode).upper() == "ONLINE":
            raise EdaCliError(
                "JLCEDA Pro is currently in ONLINE (Cloud) mode. Opening a local `.eprj3` folder via CLI "
                "downgrades the running bridge to HALF_OFFLINE until restart. In ONLINE mode, pass "
                "`cloud:<uuid>` (see `zhibu-layout cloud list`) or a `.epro2`/`.epro` archive to `prepare`.",
                code="EPRJ3_IN_ONLINE_MODE",
            )
        _, eprj3_file = resolve_eprj3_entry(project_path)
        with client.open_eprj3(eprj3_file, headless=headless, force_stage_copy=True) as staged:
            raw = client.invoke_file(
                staged.session.session_id,
                PARSE_SCRIPT,
                args=args,
                timeout_ms=90000,
            )
        source_label = eprj3_file

    if not isinstance(raw, dict):
        raise RuntimeError(f"parse_board.js returned unexpected payload: {type(raw)}")
    return normalize_raw_board(
        raw,
        project_path=source_label,
        cli_version=version,
        run_mode=run_mode,
    )
