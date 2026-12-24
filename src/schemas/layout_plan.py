"""Module 3 contract: layout_plan.json (LLM high-level plan, NO absolute coordinates, multi-side & multi-layer ready)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PlacementMode = Literal[
    "SINGLE_SIDE_PREFERRED",
    "DOUBLE_SIDE_ALLOWED",
    "TOP_ONLY",
    "BOTTOM_ONLY",
]
BoardSide = Literal["TOP", "BOTTOM"]
CopperLayerName = Literal[
    "TOP",
    "BOTTOM",
    "INNER_1",
    "INNER_2",
    "INNER_3",
    "INNER_4",
    "INNER_5",
    "INNER_6",
    "INNER_7",
    "INNER_8",
]
BoardRegion = Literal[
    "NORTH",
    "SOUTH",
    "EAST",
    "WEST",
    "NORTH_WEST",
    "NORTH_EAST",
    "SOUTH_WEST",
    "SOUTH_EAST",
    "CENTER",
]
BoardEdge = Literal["NORTH", "SOUTH", "EAST", "WEST"]


class SideOverride(BaseModel):
    """Explicitly places specific components on TOP or BOTTOM for double-sided / multi-layer boards."""

    model_config = ConfigDict(extra="forbid")

    designator: str
    side: BoardSide
    reason: str = Field(min_length=1)


class AssemblyPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    placement_mode: PlacementMode = "SINGLE_SIDE_PREFERRED"
    primary_side: BoardSide = "TOP"
    side_overrides: list[SideOverride] = Field(
        default_factory=list,
        description="双面贴片策略下显式指定放 TOP 或 BOTTOM 的器件及工艺理由",
    )


class ViaPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minimize_vias: bool = True
    max_vias_per_signal_net: int = Field(default=2, ge=0, le=8)
    prefer_same_layer_short_nets: bool = True
    ground_pour_layers: list[CopperLayerName] = Field(
        default_factory=lambda: ["TOP", "BOTTOM"],
        description="按板层叠层配置的铺铜参考层（支持 2/4/6/N 层）",
    )


class LayoutZone(BaseModel):
    """Relative topological zone (strictly forbids millimeter x/y coordinates)."""

    model_config = ConfigDict(extra="forbid")

    zone_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    role: Literal[
        "POWER",
        "MCU_CORE",
        "CLOCK",
        "INTERFACE",
        "ANALOG_SENSOR",
        "RF",
        "DRIVER",
        "MISC",
    ]
    board_region: BoardRegion
    preferred_side: BoardSide | Literal["AUTO"] = "AUTO"
    designators: list[str] = Field(min_length=1)
    preferred_orientation_deg: Literal[0, 90, 180, 270] | None = None
    adjacent_zones: list[str] = Field(default_factory=list)
    keep_away_from_zones: list[str] = Field(default_factory=list)


class EdgeLock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    designator: str
    edge: BoardEdge
    order_along_edge: int = Field(ge=1)
    side: BoardSide | Literal["AUTO"] = "AUTO"
    facing: Literal["OUTWARD", "INWARD", "PARALLEL_CW", "PARALLEL_CCW"]
    flush_to_edge: bool = True
    rationale: str | None = None


class DecouplingPairing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacitor_designator: str
    target_ic_designator: str
    target_power_net: str
    target_pin_numbers: list[str] = Field(default_factory=list)
    preferred_side: Literal["NEAREST_PIN", "NORTH", "SOUTH", "EAST", "WEST", "BACKSIDE_UNDER_IC"] = "NEAREST_PIN"
    max_distance_mm: float = Field(default=3.0, ge=0.5, le=15.0)
    priority: Literal["P0", "P1", "P2"] = "P0"


class ProximityGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    group_id: str
    anchor_designator: str
    member_designators: list[str] = Field(min_length=1)
    max_radius_mm: float = Field(ge=1.0, le=30.0)
    same_side_required: bool = True
    reason: str = Field(min_length=1)


class RoutingPriority(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    net_or_pair: str
    kind: Literal["POWER", "DIFF_PAIR", "CLOCK", "ANALOG", "HIGH_SPEED", "SIGNAL"]
    preferred_layers: list[CopperLayerName] = Field(default_factory=list)
    min_width_mm: float | None = Field(default=None, gt=0)
    avoid_vias: bool = True
    notes: str = ""


class ConstraintResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraint_id: str = Field(pattern=r"^C-\d{3,}$")
    status: Literal["HONORED", "PARTIAL", "DEFERRED_TO_HUMAN"]
    action_taken: str = Field(min_length=1)


class OrderedChain(BaseModel):
    """High-level series flow chain (e.g. Type-C -> TVS -> Fuse -> Bulk Cap -> LDO), zero coordinates."""

    model_config = ConfigDict(extra="forbid")

    chain_id: str = Field(min_length=1)
    kind: Literal["POWER_ENTRY", "HIGH_SPEED", "ANALOG_CHAIN", "SIGNAL_CHAIN"] = "POWER_ENTRY"
    designators: list[str] = Field(min_length=2)
    rationale: str = ""


class PowerDeliveryDirective(BaseModel):
    """High-level electrical current & carrier intent for a power net (exact widths computed deterministically)."""

    model_config = ConfigDict(extra="forbid")

    net_name: str = Field(min_length=1)
    expected_current_a: float = Field(gt=0.0, le=50.0)
    preferred_carrier: Literal[
        "AUTO",
        "LOCAL_COPPER_POUR",
        "TRUNK_WITH_NECKDOWN",
        "INNER_PLANE",
    ] = "AUTO"
    pour_anchor_designators: list[str] = Field(
        default_factory=list,
        description="需要用局部高优先级电源铜皮直连的入口/功率链器件位号（如 J1, F1, C1, U1）",
    )
    rationale: str = ""


class CrystalProtectionDirective(BaseModel):
    """High-level crystal keepout & via-fence intent (exact polygons computed deterministically)."""

    model_config = ConfigDict(extra="forbid")

    crystal_designator: str = Field(min_length=1)
    load_cap_designators: list[str] = Field(default_factory=list)
    mcu_designator: str | None = None
    no_pour_top: bool = True
    no_wires_underneath: bool = True
    via_fence_enabled: bool = True


class LayoutPlan(BaseModel):
    """High-level structured layout plan produced by Module 3 LLM Planner."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = "1.0"
    iteration: int = Field(ge=1)
    design_rationale: str = Field(min_length=1)
    assembly_policy: AssemblyPolicy
    via_policy: ViaPolicy
    zones: list[LayoutZone] = Field(min_length=1)
    edge_locks: list[EdgeLock] = Field(default_factory=list)
    decoupling_pairings: list[DecouplingPairing] = Field(default_factory=list)
    proximity_groups: list[ProximityGroup] = Field(default_factory=list)
    ordered_chains: list[OrderedChain] = Field(default_factory=list)
    power_delivery_plan: list[PowerDeliveryDirective] = Field(default_factory=list)
    crystal_protections: list[CrystalProtectionDirective] = Field(default_factory=list)
    power_routing_order: Literal["AFTER_SIGNALS", "JOINT_WITH_CLASS_RULES"] = "AFTER_SIGNALS"
    routing_priorities: list[RoutingPriority] = Field(default_factory=list)
    constraint_responses: list[ConstraintResponse] = Field(default_factory=list)
