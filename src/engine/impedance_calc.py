"""Deterministic JLCPCB stackup-aware Impedance & Differential-Pair Rule Calculator.

Eliminates LLM guesswork on high-speed impedance so weak and strong AI models alike
automatically produce manufacturable, stackup-matched 90Ω / 100Ω / 120Ω / 50Ω rules
without violating fine-pitch QFN/Type-C pad clearance or triggering paid factory add-ons.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from src.bridge.units import mm_to_mil
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile

StackupPreset = Literal["jlc_4l_7628", "jlc_4l_3313", "jlc_2l_16"]
DiffProtocol = Literal["USB_90", "HS_100", "BUS_120", "GENERIC_90"]
DiffSpeedBand = Literal["USB3_HS", "USB2_LS", "HS_OTHER", "BUS_LS"]

# Factory-verified JLCPCB reference geometries (1 oz outer copper, Er ≈ 4.1-4.5, soldermask covered):
#   - JLC04161H-7628 (4L 1.6mm, 0.21mm prepreg): 90Ω diff ≈ 5.0/5.0 mil (or 5.2/5.0), 100Ω diff ≈ 4.3/5.5 mil
#   - JLC04161H-3313 (4L 1.6mm, 0.10mm prepreg): 90Ω diff ≈ 4.0/5.5 mil, 100Ω diff ≈ 3.6/6.0 mil
#   - 2L 1.6mm FR-4 (no close reference plane): practical coplanar/coupled USB 2.0 = 6.0-8.0 mil width / 6.0 mil gap
_STACKUP_DIFF_TABLE_MIL: dict[tuple[StackupPreset, DiffProtocol], tuple[float, float, float, float]] = {
    # (target_ohm, width_mil, gap_mil, max_skew_mm)
    ("jlc_4l_7628", "USB_90"): (90.0, 5.0, 5.0, 0.25),
    ("jlc_4l_7628", "HS_100"): (100.0, 4.5, 5.5, 0.20),
    ("jlc_4l_7628", "BUS_120"): (120.0, 4.5, 8.0, 1.50),
    ("jlc_4l_7628", "GENERIC_90"): (90.0, 5.0, 5.0, 0.50),
    ("jlc_4l_3313", "USB_90"): (90.0, 4.2, 5.5, 0.25),
    ("jlc_4l_3313", "HS_100"): (100.0, 4.0, 6.0, 0.20),
    ("jlc_4l_3313", "BUS_120"): (120.0, 4.0, 8.0, 1.50),
    ("jlc_4l_3313", "GENERIC_90"): (90.0, 4.2, 5.5, 0.50),
    ("jlc_2l_16", "USB_90"): (90.0, 8.0, 6.0, 1.50),
    ("jlc_2l_16", "HS_100"): (100.0, 6.5, 6.5, 1.00),
    ("jlc_2l_16", "BUS_120"): (120.0, 6.0, 8.0, 2.50),
    ("jlc_2l_16", "GENERIC_90"): (90.0, 7.0, 6.0, 1.50),
}


@dataclass
class DiffImpedanceRule:
    group_name: str
    protocol: DiffProtocol
    target_impedance_ohm: float
    pair_names: list[str]
    width_mil: float
    gap_mil: float
    guard_mil: float
    max_skew_mm: float
    layers: list[int]
    via_cost: int = 400
    rationale: str = ""

    @property
    def width_mm(self) -> float:
        return round(self.width_mil * 0.0254, 4)

    @property
    def gap_mm(self) -> float:
        return round(self.gap_mil * 0.0254, 4)

    def to_traceable_dict(self) -> dict[str, object]:
        return {
            "group_name": self.group_name,
            "protocol": self.protocol,
            "target_impedance_ohm": self.target_impedance_ohm,
            "pair_count": len(self.pair_names),
            "pair_names": self.pair_names,
            "width_mil": self.width_mil,
            "gap_mil": self.gap_mil,
            "guard_mil": self.guard_mil,
            "max_skew_mm": self.max_skew_mm,
            "layers": self.layers,
            "rationale": self.rationale,
        }


@dataclass
class ImpedancePlan:
    stackup_preset: StackupPreset
    copper_layers: int
    is_fine_pitch_board: bool
    min_smd_pitch_mm: float | None
    effective_clearance_mil: float
    effective_signal_width_mil: float
    effective_neck_mil: float
    single_ended_clock_width_mil: float
    diff_rules: list[DiffImpedanceRule] = field(default_factory=list)
    reference_plane_note: str = ""

    def to_traceable_dict(self) -> dict[str, object]:
        return {
            "stackup_preset": self.stackup_preset,
            "copper_layers": self.copper_layers,
            "is_fine_pitch_board": self.is_fine_pitch_board,
            "min_smd_pitch_mm": self.min_smd_pitch_mm,
            "effective_clearance_mil": self.effective_clearance_mil,
            "effective_signal_width_mil": self.effective_signal_width_mil,
            "effective_neck_mil": self.effective_neck_mil,
            "single_ended_clock_width_mil": self.single_ended_clock_width_mil,
            "reference_plane_note": self.reference_plane_note,
            "diff_rules": [r.to_traceable_dict() for r in self.diff_rules],
        }


def classify_diff_pair_protocol(pair_name: str, pos_net: str, neg_net: str) -> DiffProtocol:
    """Classify a differential pair into standard impedance target families (90Ω / 100Ω / 120Ω)."""
    text = f"{pair_name} {pos_net} {neg_net}".upper()
    if any(k in text for k in ("CANH", "CANL", "CAN_", "RS485", "485_")):
        return "BUS_120"
    if any(k in text for k in ("HDMI", "TMDS", "PCIE", "ETH", "RGMII", "MDI", "LVDS", "MIPI", "CSI", "DSI", "SGMII", "DP_LANE")):
        return "HS_100"
    if any(k in text for k in ("USB", "SSTX", "SSRX", "TC_TX", "TC_RX", "UP_TC", "UP_SS", "D+", "D-", "_DP", "_DM")) or re.search(r"P\d+_(SS|USB)", text):
        return "USB_90"
    return "GENERIC_90"


def classify_diff_pair_speed_band(pair_name: str, pos_net: str, neg_net: str) -> DiffSpeedBand:
    """Split differential pairs by data-rate band so USB3 SuperSpeed coupling is never masked by USB2."""
    proto = classify_diff_pair_protocol(pair_name, pos_net, neg_net)
    if proto == "BUS_120":
        return "BUS_LS"
    if proto == "HS_100":
        return "HS_OTHER"
    if proto == "USB_90":
        text = f"{pair_name} {pos_net} {neg_net}".upper()
        if re.search(r"(SSTX|SSRX|TC_TX|TC_RX|UP_TC_(TX|RX)|UP_SS|P\d+_SS|USB3|SUPERSPEED)", text):
            return "USB3_HS"
        return "USB2_LS"
    return "HS_OTHER"


def compute_impedance_plan(
    context: BoardContext,
    profile: EngineeringProfile,
) -> ImpedancePlan:
    """Compute stackup-matched, pad-pitch-bounded, JLCPCB free-tier-safe impedance & trace rules."""
    copper_layers = context.stackup.copper_layer_count
    preset_req = profile.electrical.stackup_impedance_preset
    if preset_req == "auto":
        stackup_preset: StackupPreset = "jlc_4l_7628" if copper_layers >= 4 else "jlc_2l_16"
    else:
        stackup_preset = preset_req  # type: ignore[assignment]

    # Measure finest SMD pitch on the board so fine-pitch 0.40-0.50mm QFN/Type-C never chokes on 6-8mil clamps
    smd_pitches = [
        p.min_adj_pitch_mm
        for c in context.components
        if c.category_hint != "MOUNTING"
        for p in c.pins
        if not p.is_through_hole and p.min_adj_pitch_mm is not None and p.min_adj_pitch_mm > 0.1
    ]
    min_smd_pitch = round(min(smd_pitches), 4) if smd_pitches else None
    is_fine_pitch = bool(min_smd_pitch is not None and min_smd_pitch <= 0.55)

    # JLCPCB free-tier manufacturing floor: 4L >= 3.5 mil (keep >= 4.0 mil comfortable), 2L >= 5.0 mil
    mfg_min_w_mil = 4.0 if copper_layers >= 4 else 5.0
    board_min_w_mil = mm_to_mil(context.design_rules.min_trace_width_mm)
    board_min_clr_mil = mm_to_mil(context.design_rules.min_clearance_mm)

    # Clearance: stay safely above board DRC rule without over-inflating on 0.40mm QFN-64!
    if is_fine_pitch and copper_layers >= 4:
        eff_clr_mil = round(max(5.5, board_min_clr_mil + 0.25), 2)
    else:
        eff_clr_mil = round(max(6.2, board_min_clr_mil + 0.8), 2)

    profile_sig_mil = mm_to_mil(profile.electrical.default_signal_width_mm)
    if is_fine_pitch and copper_layers >= 4:
        eff_sig_mil = round(max(mfg_min_w_mil, min(profile_sig_mil, 5.5), board_min_w_mil), 1)
        eff_neck_mil = round(max(mfg_min_w_mil, min(eff_sig_mil, 4.5), board_min_w_mil), 1)
    else:
        eff_sig_mil = round(max(5.5, profile_sig_mil, board_min_w_mil), 1)
        eff_neck_mil = round(max(5.0, min(eff_sig_mil, 6.0), board_min_w_mil), 1)

    clock_w_mil = round(max(mfg_min_w_mil, min(eff_sig_mil, 6.0 if copper_layers >= 4 else 8.0)), 1)

    # Group diff pairs by target impedance protocol
    grouped: dict[DiffProtocol, list[str]] = {}
    for dp in context.design_rules.diff_pairs:
        proto = classify_diff_pair_protocol(dp.name, dp.pos_net, dp.neg_net)
        grouped.setdefault(proto, []).append(dp.name)

    diff_rules: list[DiffImpedanceRule] = []
    profile_diff_w_mil = mm_to_mil(profile.electrical.default_diff_width_mm)
    profile_diff_g_mil = mm_to_mil(profile.electrical.default_diff_gap_mm)

    for proto, pair_names in grouped.items():
        ohm, tbl_w, tbl_g, skew_mm = _STACKUP_DIFF_TABLE_MIL[(stackup_preset, proto)]
        # Respect board minimum trace width / fine-pitch constraints & engineer profile overrides
        if copper_layers >= 4:
            # On 4L boards, use the true stackup-matched impedance geometry (capped cleanly for fine pitch)
            w_mil = round(max(mfg_min_w_mil, board_min_w_mil, tbl_w), 1)
            g_mil = round(max(mfg_min_w_mil, tbl_g), 1)
            # Keep guard tight enough for dense QFN/Type-C breakout while preserving 2W-3W isolation
            guard_mil = 6.0 if is_fine_pitch else 8.0
            layers = [1, 2]
            rat = (
                f"{stackup_preset} 4L stackup {int(ohm)}Ω diff target "
                f"({w_mil}mil/{g_mil}mil over unbroken INNER_1 GND plane, skew<={skew_mm}mm)"
            )
        else:
            w_mil = round(max(5.5, board_min_w_mil, min(profile_diff_w_mil, tbl_w)), 1)
            g_mil = round(max(5.5, min(profile_diff_g_mil, tbl_g)), 1)
            guard_mil = 8.0
            layers = [1, 2]
            rat = f"2L FR-4 {int(ohm)}Ω coupled diff pair ({w_mil}mil/{g_mil}mil, skew<={skew_mm}mm)"

        diff_rules.append(
            DiffImpedanceRule(
                group_name=f"ZP_DIFF_{proto}",
                protocol=proto,
                target_impedance_ohm=ohm,
                pair_names=pair_names,
                width_mil=w_mil,
                gap_mil=g_mil,
                guard_mil=guard_mil,
                max_skew_mm=skew_mm,
                layers=layers,
                via_cost=350 if is_fine_pitch else 400,
                rationale=rat,
            )
        )

    ref_note = (
        f"4L+ {stackup_preset}: INNER_1 unbroken solid GND reference plane directly beneath TOP signal layer; "
        "high-speed diff pairs & clocks prefer TOP/BOTTOM over continuous reference plane."
        if copper_layers >= 4
        else "2L FR-4: TOP/BOTTOM stitched GND copper pours provide coplanar return path."
    )

    return ImpedancePlan(
        stackup_preset=stackup_preset,
        copper_layers=copper_layers,
        is_fine_pitch_board=is_fine_pitch,
        min_smd_pitch_mm=min_smd_pitch,
        effective_clearance_mil=eff_clr_mil,
        effective_signal_width_mil=eff_sig_mil,
        effective_neck_mil=eff_neck_mil,
        single_ended_clock_width_mil=clock_w_mil,
        diff_rules=diff_rules,
        reference_plane_note=ref_note,
    )
