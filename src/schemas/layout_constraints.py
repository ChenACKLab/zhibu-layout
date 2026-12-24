"""Module 2 contract: layout_constraints.json (3-tier traceable knowledge funnel)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SourceLevel = Literal["L1_LOCAL", "L2_DATASHEET", "L2_OSHW", "L3_FALLBACK"]
ConstraintPriority = Literal["P0", "P1", "P2"]
ConstraintCategory = Literal[
    "DECOUPLING",
    "CRYSTAL_CLOCK",
    "EDGE_CONNECTOR",
    "THERMAL_POWER_LOOP",
    "DIFF_PAIR",
    "EMI_ISOLATION",
    "ASSEMBLY_SIDE_POLICY",
    "MOUNTING_KEEPOUT",
    "VIA_BUDGET",
    "STACKUP_REFERENCE",
    "GENERAL",
]


class ConstraintTargets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    designators: list[str] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list)
    pin_refs: list[str] = Field(default_factory=list)


class ConstraintCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, description="规则文件#ID 或手册文件名或开源案例ID")
    location: str = Field(min_length=1, description="规则ID / 手册章节与页码 / 开源参考位置")
    excerpt: str = Field(description="原文条款摘要；L3 降级时注明无手册命中与通用工程依据")


class LayoutConstraint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraint_id: str = Field(pattern=r"^C-\d{3,}$")
    category: ConstraintCategory
    priority: ConstraintPriority
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    targets: ConstraintTargets = Field(default_factory=ConstraintTargets)
    params: dict[str, Any] = Field(default_factory=dict)
    source_level: SourceLevel
    citation: ConstraintCitation
    fallback_reason: str | None = None
    needs_human_review: bool = False

    @model_validator(mode="after")
    def validate_traceability(self) -> "LayoutConstraint":
        if self.source_level == "L3_FALLBACK":
            if not self.fallback_reason or not self.fallback_reason.strip():
                raise ValueError(
                    f"Constraint {self.constraint_id} with L3_FALLBACK must specify non-empty fallback_reason."
                )
            if not self.needs_human_review:
                raise ValueError(
                    f"Constraint {self.constraint_id} with L3_FALLBACK must set needs_human_review=True."
                )
        return self


class FallbackNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    designator: str
    lcsc_part: str | None = None
    mpn: str | None = None
    reason: str = Field(min_length=1)
    suggested_action: str = Field(min_length=1)


class SourceLevelCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    L1_LOCAL: int = Field(default=0, ge=0)
    L2_DATASHEET: int = Field(default=0, ge=0)
    L2_OSHW: int = Field(default=0, ge=0)
    L3_FALLBACK: int = Field(default=0, ge=0)


class ConstraintsSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_constraints: int = Field(ge=0)
    by_source_level: SourceLevelCounts
    needs_human_review_count: int = Field(ge=0)


class LayoutConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    project_name: str
    generated_at: datetime
    summary: ConstraintsSummary
    constraints: list[LayoutConstraint] = Field(default_factory=list)
    fallback_notices: list[FallbackNotice] = Field(default_factory=list)
