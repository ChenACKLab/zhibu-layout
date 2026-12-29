"""User-configurable hardware engineering profile (copper oz, temp rise, pour connect, via & DFM rules)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from src.paths import get_default_profile_path

DEFAULT_PROFILE_PATH = get_default_profile_path()


class ElectricalProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copper_thickness_oz: float = Field(default=1.0, gt=0.0, le=6.0)
    inner_copper_thickness_oz: float = Field(default=0.5, gt=0.0, le=4.0)
    temp_rise_c: float = Field(default=10.0, gt=1.0, le=60.0)
    default_signal_width_mm: float = Field(default=0.2032, gt=0.08, le=1.0)
    default_diff_width_mm: float = Field(default=0.2032, gt=0.08, le=1.0)
    default_diff_gap_mm: float = Field(default=0.2032, gt=0.08, le=1.0)
    local_power_pour_current_a: float = Field(default=0.8, ge=0.1, le=20.0)
    power_pad_connection: Literal["thermal_relief", "direct_connect", "auto_by_current"] = "auto_by_current"
    direct_connect_current_threshold_a: float = Field(default=2.0, ge=0.2, le=30.0)
    thermal_spoke_width_mm: float = Field(default=0.30, gt=0.12, le=1.5)
    stackup_impedance_preset: Literal["auto", "jlc_4l_7628", "jlc_4l_3313", "jlc_2l_16"] = "auto"


class MechanicalProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edge_component_margin_mm: float = Field(default=1.2, ge=0.2, le=5.0)
    flush_edge_inset_mm: float = Field(default=0.25, ge=0.0, le=2.0)
    courtyard_gap_mm: float = Field(default=0.75, ge=0.15, le=3.0)
    screw_head_diameter_scale: float = Field(default=1.95, ge=1.2, le=3.0)
    screw_head_extra_margin_mm: float = Field(default=0.35, ge=0.0, le=3.0)
    pour_board_inset_mm: float = Field(default=0.35, ge=0.15, le=2.0)
    inner_power_20h_extra_inset_mm: float = Field(default=0.5, ge=0.0, le=3.0)
    placement_grid_mm: float = Field(default=0.25, ge=0.05, le=2.0)


class RoutingViaProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    power_routing_order: Literal["after_signals", "joint_with_class_rules"] = "after_signals"
    forbid_via_in_smd_pad: bool = True
    via_drill_mm: float = Field(default=0.305, ge=0.15, le=1.0)
    via_diameter_mm: float = Field(default=0.61, ge=0.35, le=2.0)
    enable_crystal_protection: bool = True
    crystal_no_pour_margin_mm: float = Field(default=0.45, ge=0.15, le=2.0)
    crystal_via_fence_spacing_mm: float = Field(default=2.2, ge=1.0, le=6.0)
    enable_decoupling_gnd_vias: bool = True
    decoupling_gnd_via_max_dist_mm: float = Field(default=2.0, ge=0.6, le=3.5)
    enable_thermal_vias: bool = True
    enable_board_stitching_vias: bool = True
    stitching_via_pitch_mm: float = Field(default=7.0, ge=2.5, le=20.0)


class SilkscreenProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enable_legalizer: bool = True
    designator_height_mm: float = Field(default=0.9, ge=0.5, le=2.5)
    designator_line_width_mm: float = Field(default=0.15, ge=0.1, le=0.5)
    allowed_rotations_deg: list[int] = Field(default_factory=lambda: [0, 90])
    add_header_pinout_labels: bool = True
    add_port_function_labels: bool = True
    hide_crowded_passive_designators: bool = True
    max_passive_designator_drift_mm: float = Field(default=2.5, ge=0.8, le=8.0)


class EngineeringProfile(BaseModel):
    """Complete engineer-configurable hardware profile."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    profile_name: str = "standard_jlcpcb_1oz"
    electrical: ElectricalProfile = Field(default_factory=ElectricalProfile)
    mechanical: MechanicalProfile = Field(default_factory=MechanicalProfile)
    routing_and_vias: RoutingViaProfile = Field(default_factory=RoutingViaProfile)
    silkscreen: SilkscreenProfile = Field(default_factory=SilkscreenProfile)


def load_engineering_profile(path: str | Path | None = None) -> EngineeringProfile:
    target = Path(path) if path else get_default_profile_path()
    if not target.exists():
        return EngineeringProfile()
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return EngineeringProfile.model_validate(raw)
