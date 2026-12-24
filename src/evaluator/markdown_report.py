"""Render `EvalReport` into a concise, human-readable Markdown acceptance report."""

from __future__ import annotations

from src.schemas.eval_report import EvalReport


def render_eval_markdown(report: EvalReport) -> str:
    m = report.metrics
    ps = report.pass_status
    vs = report.verification_session
    tel = report.run_telemetry
    sd = m.side_distribution

    status_badge = "✅ PASS（全部达标）" if ps.overall_pass else "⚠️ NEEDS_ITERATION（待纠偏）"

    lines = [
        f"# 智布 Layout（ZonePilot）闭环评估报告 — `{report.run_id}`（第 {report.iteration} 轮）",
        "",
        f"> **总评**：{status_badge}  ",
        f"> **独立重开取证**：`reopened_in_fresh_session={vs.reopened_in_fresh_session}` | Session `{vs.session_id}` | CLI `v{vs.cli_version}`  ",
        f"> **验证工程**：`{vs.eprj3_path}`  ",
        f"> **模型遥测**：`{tel.provider}/{tel.model}` | Tokens: `{tel.total_tokens}` (`in={tel.prompt_tokens}, out={tel.completion_tokens}`) | LLM `{tel.llm_latency_sec}s` / Engine `{tel.engine_latency_sec}s` / Router `{tel.router_backend}`",
        "",
        "## 一、核心量化指标",
        "",
        "| 指标 | 实测值 | 达标判定 |",
        "| :--- | :--- | :--- |",
        f"| 物理铜层数 | `{m.copper_layer_count} 层` | — |",
        f"| 原生 DRC 错误数 (`state={vs.drc_state}`) | **`{m.drc_error_count}`** | {'✅' if ps.drc_zero_pass else '❌'} |",
        f"| 未布通飞线 / 未布通率 | **`{m.unrouted_ratlines}`** / `{m.unrouted_rate*100:.2f}%`（初始 {m.total_ratlines_initial}） | {'✅' if ps.routing_complete_pass else '❌'} |",
        f"| 总走线长度 | `{m.total_trace_length_mm:.2f} mm` | — |",
        f"| 过孔总数 | `{m.via_count}` | — |",
        f"| 差分对最大等长差 | `{m.diff_pair_max_skew_mm} mm` | — |" if m.diff_pair_max_skew_mm is not None else "| 差分对最大等长差 | `N/A` | — |",
        f"| 顶/底贴片分布 | `TOP SMD={sd.top_smd_count}, BOTTOM SMD={sd.bottom_smd_count}, THT={sd.tht_count}`（主面占比 `{sd.primary_side_smd_ratio*100:.1f}%`） | — |",
        f"| 平均去耦焊盘距 | `{m.avg_decoupling_distance_mm} mm` | — |" if m.avg_decoupling_distance_mm is not None else "| 平均去耦焊盘距 | `N/A` | — |",
        f"| 约束遵从率 | **`{m.constraint_compliance_rate*100:.1f}%`** | {'✅' if ps.constraints_pass else '❌'} |",
        "",
    ]

    if vs.screenshot_path:
        lines.extend(["## 二、重开渲染预览", "", f"![PCB Preview]({vs.screenshot_path})", ""])

    lines.extend([
        "## 三、逐条约束遵从核验",
        "",
        "| 约束 ID | 来源层级 | 判定 | 实测值 | 阈值 | 说明 |",
        "| :--- | :--- | :---: | :--- | :--- | :--- |",
    ])
    for ck in report.constraint_checks:
        icon = "✅" if ck.passed else "❌"
        lines.append(
            f"| `{ck.constraint_id}` | `{ck.source_level}` | {icon} | `{ck.measured_value}` | `{ck.threshold_value}` | {ck.detail} |"
        )
    lines.append("")

    if report.drc_violations:
        lines.extend([
            "## 四、原生 DRC 报错明细",
            "",
            "| 规则 | 类型 | 位置 (mm) | 对象 1 | 对象 2 | 间距 / 要求 (mm) |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        for v in report.drc_violations[:25]:
            lines.append(
                f"| `{v.rule_name}` | `{v.error_type}` | `({v.position_mm[0]:.2f}, {v.position_mm[1]:.2f})` | `{v.obj1}` | `{v.obj2}` | `{v.min_distance_mm}` / `{v.clearance_mm}` |"
            )
        lines.append("")

    if report.feedback_for_next_iter:
        lines.extend(["## 五、回传下一轮规划器的纠偏建议", ""])
        for fb in report.feedback_for_next_iter:
            lines.append(f"- {fb}")
        lines.append("")

    return "\n".join(lines)
