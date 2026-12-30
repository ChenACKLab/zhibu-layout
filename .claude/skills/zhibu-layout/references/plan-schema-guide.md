# `LayoutPlan` Schema & Guardrail Quick Guide

> **[仅简单 2L 兼容模式可选，V3 工作流无需手写]**  
> 在 V3 七命令外骨骼工作流（`rules` → `place` → `route-pair` → `route-native` → `pour-stitch` → `silkscreen` → `audit`）中，`place` 可省略 `--plan` 直接执行基线无碰撞布局，无需手写 `layout_plan.json`。仅在运行旧版 `prepare` → `validate-plan` → `build`（简单 2 层一键原型）或显式给 `place` 传 `--plan` 时参考本文件。

Use this reference when authoring `<run_dir>/layout_plan_iter<N>.json`. Every model uses Pydantic `ConfigDict(extra="forbid")` — **any `x_mm`, `y_mm`, or unknown key immediately fails `validate-plan`**.

## Required Top-Level Fields

| Field | Type / Valid Values | Notes |
| :--- | :--- | :--- |
| `schema_version` | `"1.0"` | Fixed literal |
| `iteration` | `int >= 1` | Increment (`1`, `2`, `3`) on self-correction retries |
| `design_rationale` | non-empty `str` | Concise hardware-architecture rationale |
| `assembly_policy` | object | `placement_mode`: `"SINGLE_SIDE_PREFERRED"` \| `"DOUBLE_SIDE_ALLOWED"` \| `"TOP_ONLY"` \| `"BOTTOM_ONLY"`; `primary_side`: `"TOP"` \| `"BOTTOM"`; `side_overrides`: `[{designator, side, reason}]` |
| `via_policy` | object | `minimize_vias` (`bool`), `max_vias_per_signal_net` (`0..8`), `prefer_same_layer_short_nets` (`bool`), `ground_pour_layers` (subset of stackup: 2L `["TOP","BOTTOM"]`, 4L `["TOP","INNER_1","INNER_2","BOTTOM"]`) |
| `zones` | `list[LayoutZone]` (≥1) | **MUST cover 100% of non-mounting components with zero duplicates and zero hallucinated designators.** `role`: `"POWER"` \| `"MCU_CORE"` \| `"CLOCK"` \| `"INTERFACE"` \| `"ANALOG_SENSOR"` \| `"RF"` \| `"DRIVER"` \| `"MISC"`. `board_region`: `"NORTH"` \| `"SOUTH"` \| `"EAST"` \| `"WEST"` \| `"NORTH_WEST"` \| `"NORTH_EAST"` \| `"SOUTH_WEST"` \| `"SOUTH_EAST"` \| `"CENTER"`. `preferred_side`: `"TOP"` \| `"BOTTOM"` \| `"AUTO"`. `preferred_orientation_deg`: `0` \| `90` \| `180` \| `270` \| `null` |
| `edge_locks` | `list[EdgeLock]` | `edge`: `"NORTH"` \| `"SOUTH"` \| `"EAST"` \| `"WEST"`; `order_along_edge`: `>=1` (**must be unique per edge**); `facing`: `"OUTWARD"` \| `"INWARD"` \| `"PARALLEL_CW"` \| `"PARALLEL_CCW"`; `flush_to_edge`: `bool` |
| `decoupling_pairings` | `list[DecouplingPairing]` | `capacitor_designator`, `target_ic_designator`, `target_power_net` (must exist in netlist), `target_pin_numbers`, `preferred_side`: `"NEAREST_PIN"` \| `"NORTH"` \| `"SOUTH"` \| `"EAST"` \| `"WEST"` \| `"BACKSIDE_UNDER_IC"`, `max_distance_mm` (`0.5..15.0`), `priority`: `"P0"` \| `"P1"` \| `"P2"` |
| `proximity_groups` | `list[ProximityGroup]` | `group_id`, `anchor_designator`, `member_designators` (≥1), `max_radius_mm` (`1.0..30.0`), `same_side_required`, `reason` |
| `ordered_chains` | `list[OrderedChain]` | Optional V2 flow chain (e.g. `J1 -> D1 -> F1 -> C1 -> U1`): `chain_id`, `kind` (`"POWER_ENTRY"` \| `"HIGH_SPEED"` \| `"ANALOG_CHAIN"` \| `"SIGNAL_CHAIN"`), `designators` (≥2), `rationale` |
| `power_delivery_plan` | `list[PowerDeliveryDirective]` | Optional V2 power intent (engine calculates exact widths/pours via IPC-2152 + pad geometry): `net_name`, `expected_current_a` (`>0`), `preferred_carrier` (`"AUTO"` \| `"LOCAL_COPPER_POUR"` \| `"TRUNK_WITH_NECKDOWN"` \| `"INNER_PLANE"`), `pour_anchor_designators`, `rationale` |
| `crystal_protections` | `list[CrystalProtectionDirective]` | Optional V2 crystal keepout/via-fence intent: `crystal_designator`, `load_cap_designators`, `mcu_designator`, `no_pour_top`, `no_wires_underneath`, `via_fence_enabled` |
| `power_routing_order` | `null` (omit!) \| `"AFTER_SIGNALS"` \| `"JOINT_WITH_CLASS_RULES"` | **Omit or set `null` by default** so `engineering_profile.yaml` stays authoritative. Set explicitly only on an iter ≥ 2 congestion override. |
| `routing_priorities` | `list[RoutingPriority]` | `rank` (`>=1`), `net_or_pair`, `kind` (`"POWER"` \| `"DIFF_PAIR"` \| `"CLOCK"` \| `"ANALOG"` \| `"HIGH_SPEED"` \| `"SIGNAL"`), `preferred_layers`, `min_width_mm`, `avoid_vias`, `notes` |
| `constraint_responses` | `list[ConstraintResponse]` | **MUST include every `P0` and `P1` constraint ID listed in `prepare_summary.md`!** `constraint_id` (`C-001`..), `status`: `"HONORED"` \| `"PARTIAL"` \| `"DEFERRED_TO_HUMAN"` (use `DEFERRED_TO_HUMAN` for `L3_FALLBACK`), `action_taken` |

## Minimal Runnable Example (Zero Coordinates)

```json
{
  "schema_version": "1.0",
  "iteration": 1,
  "design_rationale": "2L USB-C UART board: WEST USB-C -> CENTER CH340C -> EAST UART header, SOUTH power island clear of USB diff corridor.",
  "assembly_policy": {
    "placement_mode": "SINGLE_SIDE_PREFERRED",
    "primary_side": "TOP",
    "side_overrides": []
  },
  "via_policy": {
    "minimize_vias": true,
    "max_vias_per_signal_net": 2,
    "prefer_same_layer_short_nets": true,
    "ground_pour_layers": ["TOP", "BOTTOM"]
  },
  "zones": [
    {
      "zone_id": "Z-USB",
      "name": "USB-C Input",
      "role": "INTERFACE",
      "board_region": "WEST",
      "preferred_side": "TOP",
      "designators": ["J1", "R1", "R2"],
      "adjacent_zones": ["Z-MCU", "Z-PWR"],
      "keep_away_from_zones": []
    },
    {
      "zone_id": "Z-MCU",
      "name": "Core IC & Decoupling",
      "role": "MCU_CORE",
      "board_region": "CENTER",
      "preferred_side": "TOP",
      "designators": ["U2", "C3", "C4"],
      "adjacent_zones": ["Z-USB", "Z-IO", "Z-PWR"],
      "keep_away_from_zones": []
    },
    {
      "zone_id": "Z-PWR",
      "name": "LDO Power Island",
      "role": "POWER",
      "board_region": "SOUTH",
      "preferred_side": "TOP",
      "designators": ["U1", "C1", "C2"],
      "adjacent_zones": ["Z-USB", "Z-MCU"],
      "keep_away_from_zones": []
    },
    {
      "zone_id": "Z-IO",
      "name": "Output Header",
      "role": "INTERFACE",
      "board_region": "EAST",
      "preferred_side": "TOP",
      "designators": ["J2", "LED1", "LED2", "R3", "R4"],
      "adjacent_zones": ["Z-MCU"],
      "keep_away_from_zones": []
    }
  ],
  "edge_locks": [
    {"designator": "J1", "edge": "WEST", "order_along_edge": 1, "side": "TOP", "facing": "OUTWARD", "flush_to_edge": true},
    {"designator": "J2", "edge": "EAST", "order_along_edge": 1, "side": "TOP", "facing": "OUTWARD", "flush_to_edge": true}
  ],
  "decoupling_pairings": [
    {"capacitor_designator": "C3", "target_ic_designator": "U2", "target_power_net": "3V3", "target_pin_numbers": ["16"], "preferred_side": "NEAREST_PIN", "max_distance_mm": 3.0, "priority": "P0"}
  ],
  "proximity_groups": [],
  "ordered_chains": [
    {"chain_id": "PC-VBUS", "kind": "POWER_ENTRY", "designators": ["J1", "C1", "U1"], "rationale": "Short high-current VBUS entry"}
  ],
  "power_delivery_plan": [
    {"net_name": "VBUS", "expected_current_a": 1.5, "preferred_carrier": "LOCAL_COPPER_POUR", "pour_anchor_designators": ["J1", "C1", "U1"], "rationale": "Local copper pour for VBUS entry"}
  ],
  "crystal_protections": [],
  "routing_priorities": [
    {"rank": 1, "net_or_pair": "USB_DP/USB_DM", "kind": "DIFF_PAIR", "preferred_layers": ["TOP"], "min_width_mm": 0.2, "avoid_vias": true, "notes": "Stage-1 locked diff pair"}
  ],
  "constraint_responses": [
    {"constraint_id": "C-001", "status": "HONORED", "action_taken": "Paired decoupling caps to target IC power pins"}
  ]
}
```

## Common `validate-plan` Errors & Instant Fixes

| Error Pattern | Fix |
| :--- | :--- |
| `Extra inputs are not permitted` (`x_mm`/`y_mm`) | Delete all coordinate fields; express spatial intent via `board_region`, `edge_locks`, `proximity_groups`, `ordered_chains`. |
| `Missing non-mounting components from zones` | Add every listed designator from `prepare_summary.md` Section 3 into exactly one zone. |
| `Designator 'X' is duplicated across zones` | Keep each designator in only one `LayoutZone`. |
| `ground_pour_layers includes 'INNER_1' which exceeds board copper_layer_count=2` | On 2-layer boards use `["TOP", "BOTTOM"]` only; on 4-layer boards `INNER_1`/`INNER_2` are valid. |
| `edge_locks has duplicate order_along_edge=1 on edge WEST` | Use distinct `order_along_edge` (`1`, `2`, ...) for multiple connectors on the same board edge. |
| `Must explicitly respond to all P0/P1 constraints; missing: C-...` | Add a `ConstraintResponse` for every ID in `prepare_summary.md` Section 5 (use `DEFERRED_TO_HUMAN` for `L3_FALLBACK`). |
