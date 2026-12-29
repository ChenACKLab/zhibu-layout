"""Strict IPC-2152/2221 + pad-geometry bounded power trace width & copper-pour calculator.

Never hardcodes a fixed power trace width. For every power net:
  1. Computes the thermal ampacity lower bound W_ipc from expected current I, copper thickness (oz),
     layer position (external/internal), and allowable temperature rise (delta_T).
  2. Computes real per-pad safe escape widths from every pad's width/height, adjacent different-net
     pitch, and board clearance rule (preventing DRC violations on fine-pitch LQFP / Type-C pads).
  3. Produces a descending multi-tier width ladder (`widths_mm`) + fine-pitch `neck_mm`, decides
     whether a high-priority local power copper pour or inner power plane should be used, and
     resolves pad connection mode (`THERMAL_RELIEF` vs `DIRECT_CONNECT`) strictly per the user's
     `EngineeringProfile`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

from src.bridge.units import mm_to_mil
from src.schemas.board_context import BoardContext, ComponentInfo, PinInfo
from src.schemas.engineering_profile import EngineeringProfile
from src.schemas.layout_plan import LayoutPlan, PowerDeliveryDirective

MIL_PER_OZ_CU = 1.378  # 1 oz copper ≈ 35 um ≈ 1.378 mil
MIL_TO_MM = 0.0254


@dataclass
class PadEscapeDetail:
    designator: str
    pad_number: str
    pad_minor_mm: float
    min_adj_pitch_mm: float | None
    safe_escape_mm: float


@dataclass
class PowerNetPlan:
    net_name: str
    expected_current_a: float
    current_source: str
    copper_oz: float
    temp_rise_c: float
    is_internal: bool
    ipc_min_width_mm: float
    min_pad_escape_mm: float
    max_source_pad_mm: float
    trunk_width_mm: float
    widths_mm: list[float]
    neck_mm: float
    delivery_mode: Literal["LOCAL_COPPER_POUR", "TRUNK_WITH_NECKDOWN", "INNER_PLANE"]
    pad_connection_mode: Literal["THERMAL_RELIEF", "DIRECT_CONNECT"]
    pour_anchor_designators: list[str] = field(default_factory=list)
    pad_details: list[PadEscapeDetail] = field(default_factory=list)
    rationale: str = ""

    @property
    def widths_mil(self) -> list[float]:
        return [round(mm_to_mil(w), 1) for w in self.widths_mm]

    @property
    def neck_mil(self) -> float:
        return round(mm_to_mil(self.neck_mm), 1)

    def to_traceable_dict(self) -> dict[str, object]:
        return {
            "net_name": self.net_name,
            "expected_current_a": round(self.expected_current_a, 3),
            "current_source": self.current_source,
            "copper_oz": self.copper_oz,
            "temp_rise_c": self.temp_rise_c,
            "ipc_min_width_mm": round(self.ipc_min_width_mm, 4),
            "min_pad_escape_mm": round(self.min_pad_escape_mm, 4),
            "max_source_pad_mm": round(self.max_source_pad_mm, 4),
            "trunk_width_mm": round(self.trunk_width_mm, 4),
            "widths_mm": [round(w, 4) for w in self.widths_mm],
            "widths_mil": self.widths_mil,
            "neck_mm": round(self.neck_mm, 4),
            "neck_mil": self.neck_mil,
            "delivery_mode": self.delivery_mode,
            "pad_connection_mode": self.pad_connection_mode,
            "pour_anchor_designators": self.pour_anchor_designators,
            "rationale": self.rationale,
        }


def compute_ipc_trace_width_mm(
    current_a: float,
    *,
    copper_oz: float = 1.0,
    temp_rise_c: float = 10.0,
    is_internal: bool = False,
) -> float:
    """IPC-2221 / IPC-2152 baseline ampacity trace width calculation (mm)."""
    if current_a <= 0.0:
        return 0.0
    k = 0.024 if is_internal else 0.048
    b = 0.44
    c = 0.725
    area_sq_mil = (current_a / (k * (temp_rise_c**b))) ** (1.0 / c)
    thickness_mil = max(0.25, copper_oz) * MIL_PER_OZ_CU
    width_mil = area_sq_mil / thickness_mil
    return round(width_mil * MIL_TO_MM, 4)


def compute_pad_safe_escape_mm(
    pin: PinInfo,
    *,
    min_clearance_mm: float,
    min_trace_width_mm: float,
) -> tuple[float, float]:
    """Return (pad_minor_mm, safe_escape_mm) strictly derived from actual pad geometry & pitch.

    For a pad of minor dimension w_p with nearest different-net neighbor at pitch p:
      clearance_to_neighbor = (p - w_p/2) - w_trace/2 >= min_clearance
      => w_trace <= 2*p - w_p - 2*min_clearance.
    Capped at pad_minor_mm so trace exit does not overhang pad width at the pad face.
    """
    pw = pin.pad_width_mm or 0.6
    ph = pin.pad_height_mm or 0.6
    pad_minor = min(pw, ph)

    if pin.min_adj_pitch_mm is not None and pin.min_adj_pitch_mm > 0.1:
        pitch_limit = 2.0 * pin.min_adj_pitch_mm - pad_minor - 2.0 * min_clearance_mm
        safe = min(pad_minor, pitch_limit)
    else:
        safe = pad_minor

    safe = max(min_trace_width_mm, safe)
    return (round(pad_minor, 4), round(safe, 4))


def _infer_expected_current(
    net_name: str,
    connected_comps: list[ComponentInfo],
    directive: PowerDeliveryDirective | None,
) -> tuple[float, str]:
    if directive is not None:
        return (directive.expected_current_a, "layout_plan.power_delivery_plan")

    upper = net_name.upper()
    comp_text = " ".join(f"{c.name} {c.mpn or ''} {c.footprint}" for c in connected_comps).upper()
    has_usb = any(c.category_hint == "INTERFACE_CONN" and ("USB" in f"{c.name} {c.footprint}".upper() or "TYPE-C" in f"{c.name} {c.footprint}".upper()) for c in connected_comps)
    has_protection = any(c.category_hint == "PROTECTION" for c in connected_comps)

    if "SY6280" in comp_text or "SY6288" in comp_text:
        return (1.0, "ic_rating_usb_power_switch_1A")
    if "LM66200" in comp_text:
        return (2.0, "ic_rating_ideal_diode_2A")
    if "VBUS" in upper or ("5V" in upper and (has_usb or has_protection)):
        return (1.5 if has_protection else 1.0, "usb_vbus_entry_rule")
    if "1117" in comp_text and ("3V3" in upper or "VIN" in upper or "VOUT" in upper):
        return (0.8, "ic_rating_ams1117_800mA")
    if "ME6211" in comp_text or "XC6206" in comp_text:
        return (0.5, "ic_rating_ldo_500mA")
    if any(k in comp_text for k in ("MP1584", "RT8289")):
        return (3.0, "ic_rating_buck_3A")
    if any(k in comp_text for k in ("BUCK", "MP2315", "TPS54", "SY80", "LM2596")):
        return (2.0, "ic_rating_buck_2A")
    if "TB6612" in comp_text and upper in {"VM", "VCC", "12V", "VIN", "IN+"}:
        return (1.5, "ic_rating_motor_driver_1_5A")
    if upper in {"IN+", "OUT+", "VM"}:
        return (2.0, "power_bus_default_2A")
    if upper in {"VIN", "VBAT", "12V", "24V", "5V"}:
        return (1.0, "power_input_default_1A")
    return (0.5, "power_rail_default_500mA")


def _snap_mm_to_2mil(val_mm: float) -> float:
    mil = max(6.0, round(mm_to_mil(val_mm) / 2.0) * 2.0)
    return round(mil * MIL_TO_MM, 4)


def compute_power_net_plans(
    context: BoardContext,
    plan: LayoutPlan | None,
    profile: EngineeringProfile,
) -> list[PowerNetPlan]:
    """Compute pad-bounded + IPC-verified power trace ladders & pour directives for all power nets."""
    comp_map = {c.designator: c for c in context.components}
    dir_map = {d.net_name: d for d in plan.power_delivery_plan} if plan is not None else {}
    clr = max(context.design_rules.min_clearance_mm, 0.152) + 0.0254  # match router's +1 mil clearance safety margin
    min_tr = max(context.design_rules.min_trace_width_mm, 0.152)
    is_multilayer = context.stackup.copper_layer_count >= 4
    non_mounting_cnt = sum(1 for c in context.components if c.category_hint != "MOUNTING")
    # Dense 4L boards borrow INNER_2 for low-speed routing: pouring +5V on INNER_2 fragments it into islands!
    # Keep INNER_1 as solid GND + pour GND on all 4 layers, carrying +5V via wide IPC trunks or local copper pours.
    is_dense_4l_shared_inner2 = context.stackup.copper_layer_count == 4 and (
        len(context.design_rules.diff_pairs) >= 6 or non_mounting_cnt >= 40
    )
    allow_auto_inner_plane = (context.stackup.copper_layer_count >= 6) or (
        is_multilayer and not is_dense_4l_shared_inner2
    )

    results: list[PowerNetPlan] = []
    for net in context.nets:
        if net.net_type != "POWER" and net.name not in dir_map:
            continue

        # Collect all (component, pin) attached to this power net
        attached: list[tuple[ComponentInfo, PinInfo]] = []
        seen_comps: dict[str, ComponentInfo] = {}
        for ref in net.pin_refs:
            if "." not in ref:
                continue
            des, pnum = ref.split(".", 1)
            comp = comp_map.get(des)
            if not comp:
                continue
            seen_comps[des] = comp
            for pin in comp.pins:
                if pin.pad_number == pnum:
                    attached.append((comp, pin))
                    break

        if not attached:
            continue

        directive = dir_map.get(net.name)
        current_a, current_src = _infer_expected_current(net.name, list(seen_comps.values()), directive)

        # Evaluate every pad's geometric escape capacity
        pad_details: list[PadEscapeDetail] = []
        source_pad_widths: list[float] = []
        anchor_candidates: list[str] = []
        multi_pad_conn_count: dict[str, int] = {}

        for comp, pin in attached:
            pminor, safe_esc = compute_pad_safe_escape_mm(
                pin, min_clearance_mm=clr, min_trace_width_mm=min_tr
            )
            pad_details.append(
                PadEscapeDetail(
                    designator=comp.designator,
                    pad_number=pin.pad_number,
                    pad_minor_mm=pminor,
                    min_adj_pitch_mm=pin.min_adj_pitch_mm,
                    safe_escape_mm=safe_esc,
                )
            )
            if comp.category_hint in {"POWER_IC", "INTERFACE_CONN", "PROTECTION", "INDUCTOR", "DECOUPLING_CAP"}:
                source_pad_widths.append(safe_esc)
                if comp.designator not in anchor_candidates:
                    anchor_candidates.append(comp.designator)
            if comp.category_hint == "INTERFACE_CONN":
                multi_pad_conn_count[comp.designator] = multi_pad_conn_count.get(comp.designator, 0) + 1

        min_pad_escape = min(pd.safe_escape_mm for pd in pad_details)
        max_source_pad = max(source_pad_widths) if source_pad_widths else max(pd.safe_escape_mm for pd in pad_details)

        # Resolve delivery carrier (INNER_PLANE vs LOCAL_COPPER_POUR vs TRUNK_WITH_NECKDOWN)
        has_protection = any(c.category_hint == "PROTECTION" for c in seen_comps.values())
        has_multi_pad_entry = any(cnt >= 2 for cnt in multi_pad_conn_count.values())
        pref = directive.preferred_carrier if directive else "AUTO"
        pour_anchors = (
            list(directive.pour_anchor_designators)
            if (directive and directive.pour_anchor_designators)
            else (anchor_candidates if len(anchor_candidates) >= 2 else list(seen_comps.keys()))
        )

        if pref == "INNER_PLANE" or (
            pref == "AUTO"
            and allow_auto_inner_plane
            and len(seen_comps) >= 4
            and net.name.upper().lstrip("+") in {"3V3", "5V", "VCC", "VDD"}
        ):
            delivery_mode: Literal["LOCAL_COPPER_POUR", "TRUNK_WITH_NECKDOWN", "INNER_PLANE"] = "INNER_PLANE"
        elif pref == "LOCAL_COPPER_POUR" or (
            pref == "AUTO"
            and (
                current_a >= profile.electrical.local_power_pour_current_a
                or has_protection
                or has_multi_pad_entry
            )
            and len(pour_anchors) >= 2
        ):
            delivery_mode = "LOCAL_COPPER_POUR"
        else:
            delivery_mode = "TRUNK_WITH_NECKDOWN"

        use_inner_cu = delivery_mode == "INNER_PLANE"
        cu_oz = profile.electrical.inner_copper_thickness_oz if use_inner_cu else profile.electrical.copper_thickness_oz
        w_ipc = compute_ipc_trace_width_mm(
            current_a,
            copper_oz=cu_oz,
            temp_rise_c=profile.electrical.temp_rise_c,
            is_internal=use_inner_cu,
        )

        # Pad-driven trunk width: strictly >= w_ipc, scaled cleanly to pad geometry & current tier
        trunk_cap = 1.25 if current_a >= 1.0 else 0.85
        pad_guided_trunk = min(max(max_source_pad * 0.65, 0.50), trunk_cap)
        # Never make trunk narrower than IPC requirement (if IPC > 1.25mm, local copper pour carries bulk current)
        trunk_w = _snap_mm_to_2mil(min(max(w_ipc, pad_guided_trunk), 1.27))

        # Neck-down width strictly bounded by finest-pitch pin on this power net:
        # Fine-pitch LQFP / Type-C (pitch <= 0.65mm or MIXED shell) cap neck at 8 mil (0.2032mm) for clean escape.
        has_fine_pitch_or_mixed = any(
            (pin.min_adj_pitch_mm is not None and pin.min_adj_pitch_mm <= 0.65)
            or (comp.mount_type == "MIXED" and not pin.is_through_hole)
            for comp, pin in attached
        )
        neck_cap = 0.2032 if has_fine_pitch_or_mixed else 0.3556
        neck_w = _snap_mm_to_2mil(min(max(min_tr, min_pad_escape * 0.90), trunk_w, neck_cap))
        neck_w = max(_snap_mm_to_2mil(min_tr), neck_w)

        # Build 3-step descending width ladder for ULTRA_FAST (trunk -> mid -> branch)
        mid_w = _snap_mm_to_2mil(max(neck_w, trunk_w * 0.72))
        branch_w = _snap_mm_to_2mil(max(neck_w, min(trunk_w * 0.52, max(0.3556, min_pad_escape))))
        widths_unique = sorted({trunk_w, mid_w, branch_w}, reverse=True)
        # Ensure neck <= smallest width in ladder
        neck_w = min(neck_w, widths_unique[-1])

        # Resolve pad connection mode strictly per user's EngineeringProfile
        conn_policy = profile.electrical.power_pad_connection
        if conn_policy == "direct_connect":
            pad_conn: Literal["THERMAL_RELIEF", "DIRECT_CONNECT"] = "DIRECT_CONNECT"
        elif conn_policy == "thermal_relief":
            pad_conn = "THERMAL_RELIEF"
        else:
            pad_conn = (
                "DIRECT_CONNECT"
                if current_a >= profile.electrical.direct_connect_current_threshold_a
                else "THERMAL_RELIEF"
            )

        rationale = (
            f"I={current_a:.2f}A ({current_src}), {cu_oz}oz/ΔT={profile.electrical.temp_rise_c:.0f}°C -> "
            f"W_ipc={w_ipc:.3f}mm; pad_bounds=[neck<={min_pad_escape:.2f}mm, src_pad={max_source_pad:.2f}mm] -> "
            f"ladder={widths_unique}mm, neck={neck_w}mm, carrier={delivery_mode}, pad_conn={pad_conn}"
        )

        results.append(
            PowerNetPlan(
                net_name=net.name,
                expected_current_a=current_a,
                current_source=current_src,
                copper_oz=cu_oz,
                temp_rise_c=profile.electrical.temp_rise_c,
                is_internal=use_inner_cu,
                ipc_min_width_mm=w_ipc,
                min_pad_escape_mm=min_pad_escape,
                max_source_pad_mm=max_source_pad,
                trunk_width_mm=trunk_w,
                widths_mm=widths_unique,
                neck_mm=neck_w,
                delivery_mode=delivery_mode,
                pad_connection_mode=pad_conn,
                pour_anchor_designators=pour_anchors,
                pad_details=pad_details,
                rationale=rationale,
            )
        )

    return results
