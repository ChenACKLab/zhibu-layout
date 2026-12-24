"""System and user prompt builders for Module 3 (LLM Senior PCB Layout Planner)."""

from __future__ import annotations

import json
from typing import Any

from src.schemas.board_context import BoardContext
from src.schemas.eval_report import EvalReport
from src.schemas.layout_constraints import LayoutConstraints
from src.schemas.layout_plan import LayoutPlan

SYSTEM_PROMPT = """你是一名资深硬件 PCB 主程工程师（Senior PCB Layout Architect），负责为确定性合法化布局引擎制定**高层结构化布局规划（layout_plan.json）**。

## 必须严格遵守的硬性红线
1. **严禁输出任何绝对坐标**：禁止出现 `x_mm`、`y_mm`、`x`、`y`、毫米或 mil 坐标字段！精确坐标与防重叠全部交由下游确定性 Legalizer 算法计算。
2. **零虚构位号与零虚构网络**：所有 `designator`、`net`、`constraint_id` 必须 100% 严格来自输入数据，绝不可编造不存在的器件、引脚号或网络名。
3. **全覆盖分区**：板上每一个非安装孔器件都必须被分配到且仅分配到一个 `zones[].designators` 中，不可遗漏也不可重复分配。
4. **逐条显式回应约束**：`layout_constraints.json` 中每一条 `P0` 和 `P1` 约束，都必须在 `constraint_responses` 中显式回应（填写 `HONORED` / `PARTIAL` / `DEFERRED_TO_HUMAN` 与具体措施）；遇到 `L3_FALLBACK` 条目不得编造芯片手册条款，应保守留余量并在回应中标明待人工复核。
5. **工艺与多面/多层感知**：
   - 依据板层数（`copper_layer_count`）与占板密度决策 `assembly_policy.placement_mode`：2 层中低密度板优先 `SINGLE_SIDE_PREFERRED`；4 层及以上或高密度板或上一轮布线/碰撞受限时，合理启用 `DOUBLE_SIDE_ALLOWED` 并通过 `side_overrides` 指定可背贴器件（如芯片背面去耦电容或次要贴片阻容）。
   - `via_policy.ground_pour_layers` 必须严格匹配当前板的物理铜层数（2 层板只能用 `TOP`/`BOTTOM`，4 层板可用 `TOP`/`INNER_1`/`INNER_2`/`BOTTOM`）。
6. **核心工程品质**：
   - 所有板边接插件（USB、排针、按键等）写入 `edge_locks`，明确 `edge`、`order_along_edge`、`facing: "OUTWARD"` 与 `flush_to_edge: true`，并确保高速接口（如 USB-C）与对应主芯片（如 CH340/MCU）相邻分区以缩短差分线。
   - 所有电源去耦电容与 LDO 滤波电容写入 `decoupling_pairings`，明确配对目标芯片、电源网络、引脚号与 `max_distance_mm`。
   - 晶振与负载电容、DC-DC/LDO 功率环路写入 `proximity_groups`。
7. **闭环纠偏**：若输入包含上一轮 `previous_eval_report`，必须针对其中的 DRC 报错、未布通网络、过孔过多或去耦超距项调整分区、锁边、朝向或单/双面策略，并在 `design_rationale` 中明确解释改动。

只输出严格符合 `LayoutPlan` JSON Schema 的纯 JSON 对象，不要附加任何解释性 Markdown 正文。"""


def build_board_summary(context: BoardContext) -> dict[str, Any]:
    """Build a compact, high-signal board summary for the LLM planner (zero noisy raw coordinates)."""
    board_area = max(context.board.bbox_mm.width * context.board.bbox_mm.height, 1.0)
    comp_area = sum(c.body_size_mm.width * c.body_size_mm.height for c in context.components)
    active_layers = [lyr.name for lyr in context.stackup.layers]

    comps_brief = []
    for c in sorted(context.components, key=lambda x: x.designator):
        if c.category_hint == "MOUNTING":
            continue
        pin_map = {p.pad_number: p.net for p in c.pins if p.net}
        comps_brief.append(
            {
                "designator": c.designator,
                "name": c.name,
                "lcsc_part": c.lcsc_part,
                "footprint": c.footprint,
                "mount_type": c.mount_type,
                "current_layer": c.layer,
                "size_mm": [round(c.body_size_mm.width, 2), round(c.body_size_mm.height, 2)],
                "category": c.category_hint,
                "is_edge_candidate": c.is_edge_candidate,
                "connected_pins": pin_map,
            }
        )

    nets_brief = [
        {"name": n.name, "type": n.net_type, "pin_count": len(n.pin_refs), "pins": n.pin_refs}
        for n in context.nets
    ]

    holes_regions = []
    bx = context.board.bbox_mm
    cx, cy = (bx.min_x + bx.max_x) / 2.0, (bx.min_y + bx.max_y) / 2.0
    for h in context.board.mounting_holes:
        ns = "NORTH" if h.y_mm >= cy else "SOUTH"
        ew = "EAST" if h.x_mm >= cx else "WEST"
        holes_regions.append(
            {"id": h.id, "corner_hint": f"{ns}_{ew}", "keepout_radius_mm": h.keepout_radius_mm}
        )

    return {
        "project_name": context.project.name,
        "board_size_mm": {
            "width": round(bx.width, 2),
            "height": round(bx.height, 2),
            "area_density_ratio": round(comp_area / board_area, 3),
        },
        "copper_layer_count": context.stackup.copper_layer_count,
        "active_copper_layers": active_layers,
        "mounting_holes": holes_regions,
        "diff_pairs": [dp.model_dump() for dp in context.design_rules.diff_pairs],
        "components": comps_brief,
        "nets": nets_brief,
        "schematic_clusters": [
            {"id": cl.cluster_id, "sheet": cl.sheet_name, "designators": cl.designators}
            for cl in context.schematic_clusters
        ],
    }


def build_planner_user_prompt(
    context: BoardContext,
    constraints: LayoutConstraints,
    *,
    iteration: int = 1,
    previous_report: EvalReport | None = None,
) -> str:
    payload: dict[str, Any] = {
        "iteration": iteration,
        "board_summary": build_board_summary(context),
        "layout_constraints": [
            {
                "constraint_id": c.constraint_id,
                "priority": c.priority,
                "category": c.category,
                "source_level": c.source_level,
                "title": c.title,
                "description": c.description,
                "targets": c.targets.model_dump(),
                "params": c.params,
                "needs_human_review": c.needs_human_review,
            }
            for c in constraints.constraints
        ],
    }
    if previous_report is not None:
        payload["previous_eval_report"] = {
            "iteration": previous_report.iteration,
            "metrics": previous_report.metrics.model_dump(),
            "pass_status": previous_report.pass_status.model_dump(),
            "failed_constraints": [
                ck.model_dump() for ck in previous_report.constraint_checks if not ck.passed
            ],
            "top_drc_violations": [v.model_dump() for v in previous_report.drc_violations[:15]],
            "unrouted_nets": [u.model_dump() for u in previous_report.unrouted_nets],
            "feedback_for_next_iter": previous_report.feedback_for_next_iter,
        }

    schema_str = json.dumps(LayoutPlan.model_json_schema(), ensure_ascii=False, indent=2)
    return (
        f"请根据以下第 {iteration} 轮板级工程摘要与可溯源约束清单，输出严格符合 `LayoutPlan` Schema 的 JSON：\n\n"
        f"### 输入数据\n```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```\n\n"
        f"### 目标 JSON Schema\n```json\n{schema_str}\n```\n"
    )
