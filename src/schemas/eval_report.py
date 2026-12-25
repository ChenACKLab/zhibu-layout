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
RouterBackend = Literal["lceda_builtin", "freerouting_dsn_ses", "placement_only_fallback"]


class VerificationSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    eprj3_path: str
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
    feedback_for_next_iter: list[str] = Field(default_factory=list)
