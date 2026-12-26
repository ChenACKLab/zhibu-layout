"""Module 1 contract: board_context.json (normalized mm coordinates + EDA metadata)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ProjectMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    project_path: str
    project_uuid: str
    board_name: str
    pcb_uuid: str
    parsed_at: datetime


class CanvasOriginMil(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offset_x: float
    offset_y: float


class EdaMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cli_version: str
    run_mode: Literal["ONLINE", "HALF_OFFLINE", "OFFLINE"] = "ONLINE"
    internal_unit: Literal["mm"] = "mm"
    eda_data_unit: Literal["mil"] = "mil"
    mil_to_mm: float = Field(default=0.0254, frozen=True)
    canvas_origin_mil: CanvasOriginMil


class BBoxMm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_x: float
    min_y: float
    max_x: float
    max_y: float
    width: float = Field(gt=0)
    height: float = Field(gt=0)


class MountingHole(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    x_mm: float
    y_mm: float
    drill_diameter_mm: float = Field(gt=0)
    keepout_radius_mm: float = Field(gt=0)
    net: str | None = None


class KeepoutRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    layer: str
    rule_type: str
    polygon_mm: list[tuple[float, float]] = Field(min_length=3)


class BoardGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outline_polygon_mm: list[tuple[float, float]] = Field(min_length=3)
    bbox_mm: BBoxMm
    mounting_holes: list[MountingHole] = Field(default_factory=list)
    keepout_regions: list[KeepoutRegion] = Field(default_factory=list)


class StackupLayer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layer_id: int
    name: str
    type: str
    thickness_mm: float | None = None


class StackupInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    copper_layer_count: int = Field(ge=1)
    layers: list[StackupLayer] = Field(default_factory=list)


class DiffPairSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    pos_net: str
    neg_net: str
    max_skew_mm: float | None = None


class DesignRules(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_config_name: str
    min_clearance_mm: float = Field(gt=0)
    min_trace_width_mm: float = Field(gt=0)
    min_via_drill_mm: float = Field(gt=0)
    min_via_diameter_mm: float = Field(gt=0)
    net_classes: list[dict[str, Any]] = Field(default_factory=list)
    diff_pairs: list[DiffPairSpec] = Field(default_factory=list)
    equal_length_groups: list[dict[str, Any]] = Field(default_factory=list)


class PoseMm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x_mm: float
    y_mm: float
    rotation_deg: float


class SizeMm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: float = Field(gt=0)
    height: float = Field(gt=0)


class PinInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pad_number: str
    pin_name: str | None = None
    net: str | None = None
    rel_x_mm: float
    rel_y_mm: float
    abs_x_mm: float
    abs_y_mm: float
    pad_width_mm: float | None = Field(default=None, gt=0)
    pad_height_mm: float | None = Field(default=None, gt=0)
    min_adj_pitch_mm: float | None = Field(default=None, gt=0, description="同器件最近异网焊盘中心距 (mm)")
    is_through_hole: bool = False


ComponentCategory = Literal[
    "MCU",
    "POWER_IC",
    "INTERFACE_CONN",
    "CRYSTAL",
    "DECOUPLING_CAP",
    "INDUCTOR",
    "PROTECTION",
    "PASSIVE",
    "LED_KEY",
    "MOUNTING",
    "OTHER",
]


class ComponentInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primitive_id: str
    designator: str
    name: str
    value: str | None = None
    lcsc_part: str | None = Field(default=None, description="立创编号 Cxxxx")
    manufacturer: str | None = None
    mpn: str | None = None
    footprint: str
    mount_type: Literal["SMD", "THT", "MIXED", "UNKNOWN"] = "UNKNOWN"
    layer: Literal["TOP", "BOTTOM"]
    current_pose: PoseMm
    body_size_mm: SizeMm
    body_bounds_local_mm: tuple[float, float, float, float] | None = Field(
        default=None,
        description="Unrotated component-local physical housing bounds (min_x, min_y, max_x, max_y) in mm",
    )
    pins: list[PinInfo] = Field(default_factory=list)
    category_hint: ComponentCategory = "OTHER"
    is_edge_candidate: bool = False
    locked: bool = False


class NetInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    net_type: Literal["POWER", "GROUND", "CLOCK", "DIFF", "ANALOG", "SIGNAL"] = "SIGNAL"
    pin_refs: list[str] = Field(default_factory=list, description="Designator.PadNumber")


class SchematicCluster(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cluster_id: str
    sheet_name: str
    label_hint: str | None = None
    designators: list[str] = Field(min_length=1)
    centroid_sch: tuple[float, float]


class BoardContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    project: ProjectMeta
    eda_meta: EdaMeta
    board: BoardGeometry
    stackup: StackupInfo
    design_rules: DesignRules
    components: list[ComponentInfo]
    nets: list[NetInfo]
    schematic_clusters: list[SchematicCluster] = Field(default_factory=list)
