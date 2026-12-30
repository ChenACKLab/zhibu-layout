"""Module 5 contract: eval_report.json (fresh-session native DRC & quantitative evaluation)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .layout_constraints import SourceLevel

ProviderName = Literal[
    "google",
    "deepseek",
    "kimi",
    "openai",
    "glm",
    "anthropic",
    "qwen",
    "minimax",
    "other",
]
RouterBackend = Literal["lceda_builtin", "placement_only_fallback"]


class VerificationSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eprj3_path: str
    cloud_project_uuid: str | None = None
    reopened_in_fresh_session: Literal[True] = True
    session_id: str
    verified_at: datetime
    cli_version: str
    drc_state: Literal["passed", "failed", "incomplete", "notChecked"]
    screenshot_path: str | None = None


class RunTelemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client: str = "cli"
    provider: ProviderName
    model: str
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    llm_latency_sec: float = Field(ge=0.0)
    engine_latency_sec: float = Field(ge=0.0)
    total_latency_sec: float = Field(ge=0.0)
    router_backend: RouterBackend


class SideDistribution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    top_smd_count: int = Field(ge=0)
    bottom_smd_count: int = Field(ge=0)
    tht_count: int = Field(ge=0)
    primary_side_smd_ratio: float = Field(ge=0.0, le=1.0)


class PowerNetVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    net_name: str
    expected_current_a: float = Field(ge=0.0)
    copper_oz: float = Field(gt=0.0)
    temp_rise_c: float = Field(gt=0.0)
    ipc_min_width_mm: float = Field(ge=0.0)
    min_pad_escape_mm: float = Field(ge=0.0)
    planned_trunk_width_mm: float = Field(ge=0.0)
    planned_delivery_mode: str
    planned_pad_connection: str
    measured_min_width_mm: float | None = None
    measured_max_width_mm: float | None = None
    has_local_power_pour: bool = False
    has_inner_power_plane: bool = False
    ampacity_passed: bool = True
    detail: str = ""


class PhysicalEngineeringMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile_name: str = "standard_jlcpcb_1oz"
    copper_thickness_oz: float = Field(default=1.0, gt=0.0)
    temp_rise_c: float = Field(default=10.0, gt=0.0)
    silkscreen_checked_count: int = Field(default=0, ge=0)
    silkscreen_collision_count: int = Field(default=0, ge=0)
    silkscreen_upside_down_count: int = Field(default=0, ge=0)
    silkscreen_duplicate_count: int = Field(default=0, ge=0)
    silkscreen_hidden_crowded_count: int = Field(default=0, ge=0)
    crystal_mcu_distance_mm: float | None = None
    crystal_underneath_wire_crossings: int | None = None
    crystal_via_fence_count: int | None = None
    decoupling_gnd_via_avg_dist_mm: float | None = None
    decoupling_gnd_via_max_dist_mm: float | None = None
    impedance_stackup_preset: str | None = None
    impedance_diff_summary: list[str] = Field(default_factory=list)
    capacitor_order_checked_rails: int = Field(default=0, ge=0)
    capacitor_order_violations: list[str] = Field(default_factory=list)
    inner1_signal_line_count: int | None = None
    inner2_split_plane_risk: bool = False
    diff_pairs_total: int = Field(default=0, ge=0)
    diff_pairs_passed: int = Field(default=0, ge=0)
    diff_pair_coupled_ratio_pct: float | None = None
    diff_usb3_coupled_ratio_pct: float | None = None
    diff_usb2_coupled_ratio_pct: float | None = None
    diff_usb3_pair_count: int = Field(default=0, ge=0)
    diff_usb2_pair_count: int = Field(default=0, ge=0)
    power_net_verifications: list[PowerNetVerification] = Field(default_factory=list)


class EvalMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copper_layer_count: int = Field(ge=1)
    drc_error_count: int = Field(ge=0)
    drc_warning_count: int = Field(ge=0)
    total_ratlines_initial: int = Field(ge=0)
    unrouted_ratlines: int = Field(ge=0)
    unrouted_rate: float = Field(ge=0.0, le=1.0)
    total_trace_length_mm: float = Field(ge=0.0)
    via_count: int = Field(ge=0)
    diff_pair_max_skew_mm: float | None = None
    side_distribution: SideDistribution
    constraint_compliance_rate: float = Field(ge=0.0, le=1.0)
    avg_decoupling_distance_mm: float | None = None
    engineering_metrics: PhysicalEngineeringMetrics | None = None


class PassStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    overall_pass: bool
    drc_zero_pass: bool
    routing_complete_pass: bool
    constraints_pass: bool
    blocking_reasons: list[str] = Field(default_factory=list)


class ConstraintCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraint_id: str
    source_level: SourceLevel
    passed: bool
    measured_value: float | str | bool | None = None
    threshold_value: float | str | bool | None = None
    detail: str


class DrcViolationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_name: str
    error_type: str
    layer_ids: list[int] = Field(default_factory=list)
    position_mm: tuple[float, float]
    obj1: str
    obj2: str
    min_distance_mm: float | None = None
    clearance_mm: float | None = None
    explanation: str


class UnroutedNetItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    net: str
    unrouted_count: int = Field(ge=1)


class DiffPairMeasurement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pair_name: str
    protocol: str
    speed_band: str = "OTHER"
    pos_net: str
    neg_net: str
    pos_length_mm: float | None = None
    neg_length_mm: float | None = None
    skew_mm: float | None = None
    limit_mm: float = Field(gt=0.0)
    coupled_length_mm: float | None = None
    coupled_ratio_pct: float | None = None
    coupling_max_cc_mm: float | None = None
    passed: bool
    shorter_net: str | None = None
    suggested_tune_layer: str | None = None
    suggested_tune_segment_mm: tuple[tuple[float, float], tuple[float, float]] | None = None


FixSeverity = Literal["P0_BLOCKER", "P1_ELECTRICAL", "P2_DFM"]
FixCategory = Literal[
    "DRC",
    "UNROUTED",
    "DIFF_SKEW",
    "POWER_AMPACITY",
    "REF_PLANE",
    "DECOUPLING_DIST",
    "DECOUPLING_ORDER",
    "DECOUPLING_GND_VIA",
    "CRYSTAL",
    "MOUNTING_KEEPOUT",
    "SILKSCREEN",
]
SuggestedTool = Literal["easyeda-cli", "zhibu-layout silkscreen", "zhibu-layout place", "manual_review"]


class ActionableFix(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fix_id: str
    severity: FixSeverity
    category: FixCategory
    target_designators: list[str] = Field(default_factory=list)
    target_nets: list[str] = Field(default_factory=list)
    layer: str | None = None
    location_mm: tuple[float, float] | None = None
    segment_mm: tuple[tuple[float, float], tuple[float, float]] | None = None
    measured: str
    limit: str
    root_cause: str
    suggested_tool: SuggestedTool = "easyeda-cli"
    suggested_action: str


class EvalReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    iteration: int = Field(ge=1)
    verification_session: VerificationSession
    run_telemetry: RunTelemetry
    metrics: EvalMetrics
    pass_status: PassStatus
    constraint_checks: list[ConstraintCheckResult] = Field(default_factory=list)
    drc_violations: list[DrcViolationItem] = Field(default_factory=list)
    unrouted_nets: list[UnroutedNetItem] = Field(default_factory=list)
    diff_pair_measurements: list[DiffPairMeasurement] = Field(default_factory=list)
    actionable_fixes: list[ActionableFix] = Field(default_factory=list)
    feedback_for_next_iter: list[str] = Field(default_factory=list)
