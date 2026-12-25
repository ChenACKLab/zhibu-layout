"""Module 3: High-level LLM PCB Layout Planner + strict anti-hallucination semantic validator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.llm import StructuredLLMClient, StructuredLLMResult
from src.schemas.board_context import BoardContext
from src.schemas.eval_report import EvalReport
from src.schemas.layout_constraints import LayoutConstraints
from src.schemas.layout_plan import (
    AssemblyPolicy,
    ConstraintResponse,
    CopperLayerName,
    DecouplingPairing,
    EdgeLock,
    LayoutPlan,
    LayoutZone,
    ProximityGroup,
    RoutingPriority,
    SideOverride,
    ViaPolicy,
)

from .prompts import SYSTEM_PROMPT, build_planner_user_prompt


def _allowed_pour_layers_for_stackup(copper_count: int) -> set[str]:
    if copper_count <= 1:
        return {"TOP"}
    allowed = {"TOP", "BOTTOM"}
    for idx in range(1, max(0, copper_count - 2) + 1):
        allowed.add(f"INNER_{idx}")
    return allowed


def validate_plan_semantics(
    plan: LayoutPlan,
    context: BoardContext,
    constraints: LayoutConstraints,
) -> list[str]:
    """Zero-hallucination, full-coverage, stackup-safe, and constraint-response checks."""
    errors: list[str] = []

    non_mounting = [c for c in context.components if c.category_hint != "MOUNTING"]
    valid_des = {c.designator for c in non_mounting}
    all_des = {c.designator for c in context.components}
    valid_nets = {n.name for n in context.nets}
    valid_cids = {c.constraint_id for c in constraints.constraints}

    # 1. Zone coverage & no hallucinated or duplicate designators
    seen_in_zones: dict[str, str] = {}
    for z in plan.zones:
        for d in z.designators:
            if d not in all_des:
                errors.append(f"Zone '{z.zone_id}' references non-existent designator '{d}'.")
            elif d in seen_in_zones:
                errors.append(f"Designator '{d}' is duplicated across zones '{seen_in_zones[d]}' and '{z.zone_id}'.")
            else:
                seen_in_zones[d] = z.zone_id

    missing = sorted(valid_des - set(seen_in_zones))
    if missing:
        errors.append(f"Missing non-mounting components from zones: {', '.join(missing)}.")

    # 2. Edge locks reference valid designators & unique (edge, order)
    seen_edge_orders: dict[tuple[str, int], str] = {}
    for el in plan.edge_locks:
        if el.designator not in all_des:
            errors.append(f"edge_locks references non-existent designator '{el.designator}'.")
        slot = (el.edge, el.order_along_edge)
        if slot in seen_edge_orders:
            errors.append(
                f"edge_locks has duplicate order_along_edge={el.order_along_edge} on edge {el.edge} "
                f"(shared by '{seen_edge_orders[slot]}' and '{el.designator}')."
            )
        else:
            seen_edge_orders[slot] = el.designator

    # 3. Assembly side overrides reference valid designators
    for ov in plan.assembly_policy.side_overrides:
        if ov.designator not in all_des:
            errors.append(f"assembly_policy.side_overrides references non-existent designator '{ov.designator}'.")

    # 4. Decoupling pairings reference valid designators & nets
    for dp in plan.decoupling_pairings:
        if dp.capacitor_designator not in all_des:
            errors.append(f"decoupling_pairings references non-existent capacitor '{dp.capacitor_designator}'.")
        if dp.target_ic_designator not in all_des:
            errors.append(f"decoupling_pairings references non-existent target IC '{dp.target_ic_designator}'.")
        if valid_nets and dp.target_power_net not in valid_nets:
            errors.append(f"decoupling_pairings references non-existent power net '{dp.target_power_net}'.")

    # 5. Proximity groups reference valid designators
    for pg in plan.proximity_groups:
        if pg.anchor_designator not in all_des:
            errors.append(f"proximity_groups '{pg.group_id}' references non-existent anchor '{pg.anchor_designator}'.")
        for m in pg.member_designators:
            if m not in all_des:
                errors.append(f"proximity_groups '{pg.group_id}' references non-existent member '{m}'.")

    # 5b. V2 ordered chains reference valid designators
    for chain in plan.ordered_chains:
        for d in chain.designators:
            if d not in all_des:
                errors.append(f"ordered_chains '{chain.chain_id}' references non-existent designator '{d}'.")

    # 5c. V2 power delivery directives reference valid nets & anchor designators
    for pd in plan.power_delivery_plan:
        if valid_nets and pd.net_name not in valid_nets:
            errors.append(f"power_delivery_plan references non-existent net '{pd.net_name}'.")
        for d in pd.pour_anchor_designators:
            if d not in all_des:
                errors.append(
                    f"power_delivery_plan '{pd.net_name}' references non-existent anchor designator '{d}'."
                )

    # 5d. V2 crystal protection directives reference valid designators
    for cp in plan.crystal_protections:
        if cp.crystal_designator not in all_des:
            errors.append(
                f"crystal_protections references non-existent crystal '{cp.crystal_designator}'."
            )
        for cap_d in cp.load_cap_designators:
            if cap_d not in all_des:
                errors.append(
                    f"crystal_protections '{cp.crystal_designator}' references non-existent load cap '{cap_d}'."
                )
        if cp.mcu_designator and cp.mcu_designator not in all_des:
            errors.append(
                f"crystal_protections '{cp.crystal_designator}' references non-existent MCU '{cp.mcu_designator}'."
            )

    # 6. Copper layer / ground pour validity against board stackup
    allowed_layers = _allowed_pour_layers_for_stackup(context.stackup.copper_layer_count)
    for lyr in plan.via_policy.ground_pour_layers:
        if lyr not in allowed_layers:
            errors.append(
                f"ground_pour_layers includes '{lyr}' which exceeds board copper_layer_count="
                f"{context.stackup.copper_layer_count} (allowed: {sorted(allowed_layers)})."
            )

    # 7. Mandatory explicit response to every P0 & P1 constraint
    responded_cids: set[str] = set()
    for resp in plan.constraint_responses:
        if resp.constraint_id not in valid_cids:
            errors.append(f"constraint_responses references non-existent constraint_id '{resp.constraint_id}'.")
        responded_cids.add(resp.constraint_id)

    required_cids = [c.constraint_id for c in constraints.constraints if c.priority in {"P0", "P1"}]
    missing_cids = [cid for cid in required_cids if cid not in responded_cids]
    if missing_cids:
        errors.append(f"Must explicitly respond to all P0/P1 constraints; missing: {', '.join(missing_cids)}.")

    return errors


@dataclass
class PlanRunOutput:
    plan: LayoutPlan
    provider: str
    model: str
    preset_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    llm_latency_sec: float
    retries_used: int


class LayoutPlanner:
    """Module 3 orchestrator: transforms context + constraints (+ prev report) into a validated `LayoutPlan`."""

    def __init__(self, llm_client: StructuredLLMClient) -> None:
        self.llm_client = llm_client

    @classmethod
    def from_model_preset(cls, preset_name: str | None = None) -> "LayoutPlanner":
        return cls(StructuredLLMClient.from_preset(preset_name))

    def plan(
        self,
        context: BoardContext,
        constraints: LayoutConstraints,
        *,
        iteration: int = 1,
        previous_report: EvalReport | None = None,
    ) -> PlanRunOutput:
        user_prompt = build_planner_user_prompt(
            context,
            constraints,
            iteration=iteration,
            previous_report=previous_report,
        )
        res: StructuredLLMResult = self.llm_client.generate_structured(
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=LayoutPlan,
            semantic_validator=lambda p: validate_plan_semantics(p, context, constraints),
        )
        plan_obj: LayoutPlan = res.parsed
        return PlanRunOutput(
            plan=plan_obj,
            provider=res.provider,
            model=res.model,
            preset_name=res.preset_name,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            total_tokens=res.total_tokens,
            llm_latency_sec=res.latency_sec,
            retries_used=res.retries_used,
        )


def build_rule_based_baseline_plan(
    context: BoardContext,
    constraints: LayoutConstraints,
    *,
    iteration: int = 1,
    previous_report: EvalReport | None = None,
) -> LayoutPlan:
    """Deterministic zero-LLM baseline plan for ablation comparison and offline CI smoke testing.

    Strictly obeys the exact same `LayoutPlan` contract (zero coordinates, full coverage,
    multi-side/multi-layer adaptive, explicit P0/P1 responses).
    """
    non_mounting = [c for c in context.components if c.category_hint != "MOUNTING"]
    net_types = {n.name: n.net_type for n in context.nets}

    # Determine placement mode & ground pour layers from stackup + density + prev feedback
    board_area = max(context.board.bbox_mm.width * context.board.bbox_mm.height, 1.0)
    comp_area = sum(c.body_size_mm.width * c.body_size_mm.height for c in non_mounting)
    density = comp_area / board_area
    need_double_side = (
        context.stackup.copper_layer_count >= 4
        or density >= 0.42
        or any(c.layer == "BOTTOM" for c in non_mounting)
        or (previous_report is not None and not previous_report.pass_status.overall_pass and iteration >= 2)
    )
    placement_mode = "DOUBLE_SIDE_ALLOWED" if need_double_side else "SINGLE_SIDE_PREFERRED"

    pour_layers: list[CopperLayerName] = ["TOP", "BOTTOM"]
    if context.stackup.copper_layer_count >= 4:
        pour_layers = ["TOP", "INNER_1", "INNER_2", "BOTTOM"]
    elif context.stackup.copper_layer_count == 1:
        pour_layers = ["TOP"]

    # Partition components into semantic engineering zones
    usb_conns: list[str] = []
    other_conns: list[str] = []
    power_grp: list[str] = []
    mcu_grp: list[str] = []
    xtal_grp: list[str] = []
    analog_grp: list[str] = []
    led_misc_grp: list[str] = []

    comp_map = {c.designator: c for c in non_mounting}
    assigned: set[str] = set()

    # Classify ICs & connectors first
    for c in sorted(non_mounting, key=lambda x: x.designator):
        txt = f"{c.name} {c.footprint}".upper()
        if c.category_hint == "INTERFACE_CONN":
            if "USB" in txt or "TYPE-C" in txt:
                usb_conns.append(c.designator)
            else:
                other_conns.append(c.designator)
            assigned.add(c.designator)
        elif c.category_hint == "POWER_IC":
            power_grp.append(c.designator)
            assigned.add(c.designator)
        elif c.category_hint == "MCU":
            mcu_grp.append(c.designator)
            assigned.add(c.designator)
        elif c.category_hint == "CRYSTAL":
            xtal_grp.append(c.designator)
            assigned.add(c.designator)
        elif "LM358" in txt or "AMP" in txt or "OP" in txt:
            analog_grp.append(c.designator)
            assigned.add(c.designator)

    # Assign remaining passives/LEDs/keys to the zone of their strongest non-GND net neighbor
    for c in sorted(non_mounting, key=lambda x: x.designator):
        if c.designator in assigned:
            continue
        sig_nets = {p.net for p in c.pins if p.net and net_types.get(p.net) != "GROUND"}
        if c.category_hint == "LED_KEY":
            led_misc_grp.append(c.designator)
        elif any(n.startswith("CC") or "VBUS" in n for n in sig_nets):
            if c.category_hint == "DECOUPLING_CAP" and power_grp:
                power_grp.append(c.designator)
            elif usb_conns:
                usb_conns.append(c.designator)
            else:
                power_grp.append(c.designator)
        elif any(net_types.get(n) == "CLOCK" for n in sig_nets) and xtal_grp:
            xtal_grp.append(c.designator)
        elif any(net_types.get(n) == "ANALOG" for n in sig_nets) and analog_grp:
            analog_grp.append(c.designator)
        elif c.category_hint == "DECOUPLING_CAP":
            # Pair bulk caps (>=10uF) with power IC, small decoupling caps (100nF) with MCU
            txt = f"{c.name} {c.value or ''}".upper()
            if ("10U" in txt or "22U" in txt or "C15850" in (c.lcsc_part or "")) and power_grp:
                power_grp.append(c.designator)
            elif mcu_grp:
                mcu_grp.append(c.designator)
            elif power_grp:
                power_grp.append(c.designator)
            else:
                led_misc_grp.append(c.designator)
        elif any("LED" in n for n in sig_nets):
            led_misc_grp.append(c.designator)
        elif mcu_grp:
            mcu_grp.append(c.designator)
        else:
            led_misc_grp.append(c.designator)
        assigned.add(c.designator)

    zones: list[LayoutZone] = []
    if usb_conns:
        zones.append(
            LayoutZone(
                zone_id="Z-USB",
                name="USB Input Interface",
                role="INTERFACE",
                board_region="WEST",
                preferred_side="TOP",
                designators=usb_conns,
                adjacent_zones=["Z-MCU", "Z-PWR"],
                keep_away_from_zones=[],
            )
        )
    if power_grp:
        zones.append(
            LayoutZone(
                zone_id="Z-PWR",
                name="Power Regulation Island",
                role="POWER",
                board_region="SOUTH_WEST" if usb_conns else "WEST",
                preferred_side="TOP",
                designators=power_grp,
                adjacent_zones=["Z-USB", "Z-MCU"],
                keep_away_from_zones=["Z-ANALOG"] if analog_grp else [],
            )
        )
    if mcu_grp:
        zones.append(
            LayoutZone(
                zone_id="Z-MCU",
                name="Core IC & Decoupling",
                role="MCU_CORE",
                board_region="CENTER",
                preferred_side="TOP",
                designators=mcu_grp,
                adjacent_zones=["Z-USB", "Z-IO", "Z-XTAL"] if xtal_grp else ["Z-USB", "Z-IO"],
                keep_away_from_zones=[],
            )
        )
    if xtal_grp:
        zones.append(
            LayoutZone(
                zone_id="Z-XTAL",
                name="Clock Oscillator Island",
                role="CLOCK",
                board_region="NORTH",
                preferred_side="TOP",
                designators=xtal_grp,
                adjacent_zones=["Z-MCU"],
                keep_away_from_zones=["Z-PWR"],
            )
        )
    if analog_grp:
        zones.append(
            LayoutZone(
                zone_id="Z-ANALOG",
                name="Analog Front-End",
                role="ANALOG_SENSOR",
                board_region="NORTH_EAST",
                preferred_side="TOP",
                designators=analog_grp,
                adjacent_zones=["Z-MCU"],
                keep_away_from_zones=["Z-PWR", "Z-USB"],
            )
        )
    if other_conns:
        zones.append(
            LayoutZone(
                zone_id="Z-IO",
                name="Output Connectors",
                role="INTERFACE",
                board_region="EAST",
                preferred_side="TOP",
                designators=other_conns,
                adjacent_zones=["Z-MCU"],
                keep_away_from_zones=[],
            )
        )
    if led_misc_grp:
        zones.append(
            LayoutZone(
                zone_id="Z-MISC",
                name="Indicators & Controls",
                role="MISC",
                board_region="SOUTH_EAST",
                preferred_side="BOTTOM" if need_double_side and len(led_misc_grp) >= 2 else "TOP",
                designators=led_misc_grp,
                adjacent_zones=["Z-IO", "Z-MCU"],
                keep_away_from_zones=[],
            )
        )

    # Edge locks: ONLY actual edge-candidate connectors/headers/keys (not passive resistors in Z-USB)
    edge_locks: list[EdgeLock] = []
    usb_edge_idx = 1
    for d in usb_conns:
        if not comp_map[d].is_edge_candidate:
            continue
        edge_locks.append(
            EdgeLock(
                designator=d,
                edge="WEST",
                order_along_edge=usb_edge_idx,
                side="TOP",
                facing="OUTWARD",
                flush_to_edge=True,
                rationale="USB 接口锁定西侧板边且插口朝外，缩短到核心芯片差分走线",
            )
        )
        usb_edge_idx += 1
    io_edge_idx = 1
    for d in other_conns:
        if not comp_map[d].is_edge_candidate:
            continue
        edge_locks.append(
            EdgeLock(
                designator=d,
                edge="EAST",
                order_along_edge=io_edge_idx,
                side="TOP",
                facing="OUTWARD",
                flush_to_edge=True,
                rationale="对外排针/接口锁定东侧板边朝外，形成西入东出清晰信号流",
            )
        )
        io_edge_idx += 1
    key_edge_idx = 1
    for c in sorted(non_mounting, key=lambda x: x.designator):
        if c.is_edge_candidate and c.designator not in {e.designator for e in edge_locks}:
            edge_locks.append(
                EdgeLock(
                    designator=c.designator,
                    edge="SOUTH",
                    order_along_edge=key_edge_idx,
                    side="TOP",
                    facing="OUTWARD",
                    flush_to_edge=True,
                    rationale="按键/交互器件靠南侧板边布置便于操作",
                )
            )
            key_edge_idx += 1

    # Decoupling pairings
    decoupling_pairings: list[DecouplingPairing] = []
    side_overrides: list[SideOverride] = []
    ic_candidates = [c for c in non_mounting if c.category_hint in {"MCU", "POWER_IC"} or (c.designator.startswith("U") and len(c.pins) >= 4)]

    for cap in sorted(non_mounting, key=lambda x: x.designator):
        if cap.category_hint != "DECOUPLING_CAP":
            continue
        cap_pwr_nets = [p.net for p in cap.pins if p.net and net_types.get(p.net) == "POWER"]
        if not cap_pwr_nets:
            continue
        pnet = cap_pwr_nets[0]
        # Prefer POWER_IC for bulk caps (10uF/22uF or VBUS), MCU for 100nF
        txt = f"{cap.name} {cap.value or ''}".upper()
        is_bulk = "10U" in txt or "22U" in txt or pnet in {"VBUS", "VIN", "5V"}
        matching_ics = [
            ic for ic in ic_candidates if any(p.net == pnet for p in ic.pins)
        ]
        if not matching_ics:
            continue
        matching_ics.sort(
            key=lambda ic: (
                0 if (is_bulk and ic.category_hint == "POWER_IC") or (not is_bulk and ic.category_hint == "MCU") else 1,
                ic.designator,
            )
        )
        target_ic = matching_ics[0]
        target_pins = [p.pad_number for p in target_ic.pins if p.net == pnet]
        use_backside = need_double_side and not is_bulk and target_ic.mount_type == "SMD"
        decoupling_pairings.append(
            DecouplingPairing(
                capacitor_designator=cap.designator,
                target_ic_designator=target_ic.designator,
                target_power_net=pnet,
                target_pin_numbers=target_pins[:4],
                preferred_side="BACKSIDE_UNDER_IC" if use_backside else "NEAREST_PIN",
                max_distance_mm=4.5 if is_bulk else 3.0,
                priority="P0",
            )
        )
        if use_backside:
            side_overrides.append(
                SideOverride(
                    designator=cap.designator,
                    side="BOTTOM",
                    reason=f"双面模式下将 {cap.designator} 背贴于 {target_ic.designator} 电源引脚背面缩短去耦回流",
                )
            )

    # Proximity groups (e.g., crystal + load caps, LDO + filter caps)
    proximity_groups: list[ProximityGroup] = []
    if xtal_grp and mcu_grp:
        proximity_groups.append(
            ProximityGroup(
                group_id="PG-XTAL",
                anchor_designator=mcu_grp[0],
                member_designators=xtal_grp,
                max_radius_mm=6.0,
                same_side_required=True,
                reason="晶振与负载电容紧贴主控时钟引脚同面布置",
            )
        )

    # Routing priorities
    routing_priorities: list[RoutingPriority] = []
    rank = 1
    for dp in context.design_rules.diff_pairs:
        routing_priorities.append(
            RoutingPriority(
                rank=rank,
                net_or_pair=f"{dp.pos_net}/{dp.neg_net}",
                kind="DIFF_PAIR",
                preferred_layers=["TOP"],
                min_width_mm=0.2,
                avoid_vias=True,
                notes="优先布通差分对，同层短直等长并行",
            )
        )
        rank += 1
    for n in context.nets:
        if n.net_type == "POWER":
            routing_priorities.append(
                RoutingPriority(
                    rank=rank,
                    net_or_pair=n.name,
                    kind="POWER",
                    preferred_layers=["TOP", "INNER_2"] if context.stackup.copper_layer_count >= 4 else ["TOP", "BOTTOM"],
                    min_width_mm=0.4,
                    avoid_vias=False,
                    notes="电源轨加粗走线，优先打通主供电树",
                )
            )
            rank += 1

    # Explicitly respond to every P0 & P1 constraint
    responses: list[ConstraintResponse] = []
    for c in constraints.constraints:
        if c.priority not in {"P0", "P1"}:
            continue
        if c.source_level == "L3_FALLBACK":
            responses.append(
                ConstraintResponse(
                    constraint_id=c.constraint_id,
                    status="DEFERRED_TO_HUMAN",
                    action_taken=f"已为 {', '.join(c.targets.designators) or '目标器件'} 预留保守走线余量，标记人工核对手册。",
                )
            )
        else:
            responses.append(
                ConstraintResponse(
                    constraint_id=c.constraint_id,
                    status="HONORED",
                    action_taken=f"已在分区/锁边/去耦配对与 {placement_mode} 策略中落实 {c.title}。",
                )
            )

    return LayoutPlan(
        schema_version="1.0",
        iteration=iteration,
        design_rationale=(
            f"规则基线规划（第 {iteration} 轮，{context.stackup.copper_layer_count} 层板，"
            f"模式={placement_mode}）：采用西入东出信号流分区，锁定板边接口朝外，并将去耦/滤波电容配对吸附到对应电源引脚。"
        ),
        assembly_policy=AssemblyPolicy(
            placement_mode=placement_mode,  # type: ignore[arg-type]
            primary_side="TOP",
            side_overrides=side_overrides,
        ),
        via_policy=ViaPolicy(
            minimize_vias=True,
            max_vias_per_signal_net=2,
            prefer_same_layer_short_nets=True,
            ground_pour_layers=pour_layers,
        ),
        zones=zones,
        edge_locks=edge_locks,
        decoupling_pairings=decoupling_pairings,
        proximity_groups=proximity_groups,
        routing_priorities=routing_priorities,
        constraint_responses=responses,
    )
