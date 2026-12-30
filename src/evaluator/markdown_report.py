"""Render `EvalReport` into a concise, human-readable Markdown acceptance report."""

from __future__ import annotations

from src.schemas.eval_report import EvalReport


def _md_cell(val: object) -> str:
    return str(val).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_eval_markdown(report: EvalReport) -> str:
    m = report.metrics
    ps = report.pass_status
    vs = report.verification_session
    tel = report.run_telemetry
    sd = m.side_distribution

    status_badge = "✅ PASS（全部达标）" if ps.overall_pass else "⚠️ NEEDS_ITERATION（待纠偏）"

    is_audit_only = tel.client == "audit"
    mode_line = (
        f"> **体检模式**：只读独立硬件体检（`zhibu-layout audit`）| 耗时 `{tel.engine_latency_sec}s`"
        if is_audit_only
        else f"> **模型遥测**：`{tel.provider}/{tel.model}` | Tokens: `{tel.total_tokens}` (`in={tel.prompt_tokens}, out={tel.completion_tokens}`) | LLM `{tel.llm_latency_sec}s` / Engine `{tel.engine_latency_sec}s` / Router `{tel.router_backend}`"
    )
    title_str = (
        f"# 智布 Layout 硬件体检报告 — `{report.run_id}`"
        if is_audit_only
        else f"# 智布 Layout（ZonePilot）闭环评估报告 — `{report.run_id}`（第 {report.iteration} 轮）"
    )

    lines = [
        title_str,
        "",
        f"> **总评**：{status_badge}  ",
        f"> **独立重开取证**：`reopened_in_fresh_session={vs.reopened_in_fresh_session}` | Session `{vs.session_id}` | CLI `v{vs.cli_version}`  ",
        f"> **验证工程**：`{vs.eprj3_path}`  ",
        mode_line,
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
            f"| `{_md_cell(ck.constraint_id)}` | `{_md_cell(ck.source_level)}` | {icon} | `{_md_cell(ck.measured_value)}` | `{_md_cell(ck.threshold_value)}` | {_md_cell(ck.detail)} |"
        )
    lines.append("")

    eng = m.engineering_metrics
    if eng is not None:
        lines.extend([
            "## 四、电气载流与 DFM 工程计算书",
            "",
            f"> **工艺画像**：`{_md_cell(eng.profile_name)}` | 外层铜厚 `{eng.copper_thickness_oz} oz` | 允许温升 `ΔT = {eng.temp_rise_c:.0f} °C`（IPC-2152 / 焊盘几何双重受限模型）",
            "",
        ])

        if eng.power_net_verifications:
            lines.extend([
                "### 4.1 电源网络载流与铺铜实测核验",
                "",
                "| 网络 | 预期电流 | 铜厚 / 温升 | IPC 最小线宽 | 焊盘颈缩上限 | 规划主干 / 承载方式 | 焊盘连接模式 | 实测线宽 (min~max) | 铜皮 / 内电层 | 判定 |",
                "| :--- | :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: |",
            ])
            for pv in eng.power_net_verifications:
                meas_str = (
                    f"`{pv.measured_min_width_mm:.3f}~{pv.measured_max_width_mm:.3f} mm`"
                    if (pv.measured_min_width_mm is not None and pv.measured_max_width_mm is not None)
                    else "`N/A`"
                )
                pour_str = (
                    "内电层" if pv.has_inner_power_plane
                    else (
                        "局部电源铜皮" if pv.has_local_power_pour
                        else ("走线主干" if pv.measured_max_width_mm is not None else "无铜皮/无走线")
                    )
                )
                icon = "✅" if pv.ampacity_passed else "❌"
                lines.append(
                    f"| `{_md_cell(pv.net_name)}` | `{pv.expected_current_a:.2f} A` | `{pv.copper_oz} oz / {pv.temp_rise_c:.0f}°C` "
                    f"| `{pv.ipc_min_width_mm:.3f} mm` | `{pv.min_pad_escape_mm:.3f} mm` "
                    f"| `{pv.planned_trunk_width_mm:.3f} mm` ({_md_cell(pv.planned_delivery_mode)}) "
                    f"| `{_md_cell(pv.planned_pad_connection)}` | {meas_str} | {pour_str} | {icon} |"
                )
            lines.append("")

        lines.extend([
            "### 4.2 丝印可制造性、去耦回流与晶振隔离实测",
            "",
            "| 物理 DFM 核验项 | 实测值 | 工程标准 | 判定 |",
            "| :--- | :--- | :--- | :---: |",
        ])
        if eng.silkscreen_checked_count > 0:
            hidden_note = (
                f"（高密度自动隐藏 `{eng.silkscreen_hidden_crowded_count}` 个拥挤小阻容位号防飘移）"
                if eng.silkscreen_hidden_crowded_count > 0
                else ""
            )
            lines.append(
                f"| 丝印碰撞数（共检 `{eng.silkscreen_checked_count}` 项） | **`{eng.silkscreen_collision_count}`**{hidden_note} | `0`（不压焊盘/过孔/安装孔/器件本体/丝印互叠） | {'✅' if eng.silkscreen_collision_count == 0 else '❌'} |"
            )
            lines.append(
                f"| 丝印倒置数（非规范朝向） | **`{eng.silkscreen_upside_down_count}`** | `0`（严格正向可读） | {'✅' if eng.silkscreen_upside_down_count == 0 else '❌'} |"
            )
            lines.append(
                f"| 丝印重复功能字（同文 ≤10mm） | **`{eng.silkscreen_duplicate_count}`** | `0`（无重复 `PWR`/`HOST` 等文字） | {'✅' if eng.silkscreen_duplicate_count == 0 else '❌'} |"
            )
        else:
            lines.append("| 丝印物理核验 | `N/A（未采集丝印图元）` | `0 碰撞 / 0 倒置` | — |")

        if eng.impedance_stackup_preset:
            imp_txt = "; ".join(eng.impedance_diff_summary) if eng.impedance_diff_summary else "无高速差分对（常规单端规则）"
            lines.append(
                f"| 叠层阻抗自动规则（`{_md_cell(eng.impedance_stackup_preset)}`） | `{_md_cell(imp_txt)}` | 匹配板厂叠层且不触发加价工艺 | ✅ |"
            )

        if eng.capacitor_order_checked_rails > 0:
            cap_ord_ok = len(eng.capacitor_order_violations) == 0
            cap_ord_val = (
                f"`{eng.capacitor_order_checked_rails}/{eng.capacitor_order_checked_rails}` 轨合规"
                if cap_ord_ok
                else f"违规 `{len(eng.capacitor_order_violations)}` 处：{_md_cell('; '.join(eng.capacitor_order_violations[:3]))}"
            )
            lines.append(
                f"| 退耦电容容值顺序（先大后小/小容贴脚） | {cap_ord_val} | 小高频瓷片电容（≤1uF）比大容更贴近芯片脚 | {'✅' if cap_ord_ok else '❌'} |"
            )

        if eng.decoupling_gnd_via_avg_dist_mm is not None:
            max_str = (
                f"{eng.decoupling_gnd_via_max_dist_mm:.2f} mm"
                if eng.decoupling_gnd_via_max_dist_mm is not None
                else "N/A"
            )
            dec_via_ok = (eng.decoupling_gnd_via_max_dist_mm or 0.0) <= 3.0
            lines.append(
                f"| 去耦电容 GND 焊盘→最近地过孔 | 平均 `{eng.decoupling_gnd_via_avg_dist_mm:.2f} mm` / 最大 `{max_str}` | 就近打地孔缩短回流 | {'✅' if dec_via_ok else '⚠️'} |"
            )

        if eng.inner1_signal_line_count is not None:
            i1_ok = eng.inner1_signal_line_count == 0
            lines.append(
                f"| 4L+ 主地参考平面（`INNER_1`） | 非地信号线 **`{eng.inner1_signal_line_count}`** 段"
                + ("（⚠️ `INNER_2` 存在电源平面分割孤岛风险）" if eng.inner2_split_plane_risk else "")
                + f" | `0` 段（完整连续参考平面） | {'✅' if i1_ok and not eng.inner2_split_plane_risk else '❌'} |"
            )

        if eng.diff_pairs_total > 0:
            dp_ok = eng.diff_pairs_passed == eng.diff_pairs_total
            lines.append(
                f"| 差分对等长达标率 | **`{eng.diff_pairs_passed} / {eng.diff_pairs_total}`**（最差 `{m.diff_pair_max_skew_mm} mm`） | 全部满足协议上限 | {'✅' if dp_ok else '❌'} |"
            )
            if eng.diff_usb3_coupled_ratio_pct is not None:
                u3_ok = eng.diff_usb3_coupled_ratio_pct >= 65.0
                lines.append(
                    f"| USB3 高速差分紧耦合率（`{eng.diff_usb3_pair_count}` 对） | **`{eng.diff_usb3_coupled_ratio_pct:.1f}%`** | `≥ 65.0%`（同层平行 `≤ w+gap+2.5mil`） | {'✅' if u3_ok else '❌'} |"
                )
            if eng.diff_usb2_coupled_ratio_pct is not None:
                lines.append(
                    f"| USB2 低速差分紧耦合率（`{eng.diff_usb2_pair_count}` 对） | **`{eng.diff_usb2_coupled_ratio_pct:.1f}%`** | 参考指标（同层平行 `≤ w+gap+2.5mil`） | — |"
                )
            if eng.diff_pair_coupled_ratio_pct is not None and (eng.diff_usb3_coupled_ratio_pct is None or eng.diff_usb2_coupled_ratio_pct is None):
                lines.append(
                    f"| 差分总紧耦合率（全速率加权） | **`{eng.diff_pair_coupled_ratio_pct:.1f}%`** | 同层平行 `≤ w+gap+2.5mil` | — |"
                )

        if eng.crystal_underneath_wire_crossings is not None:
            xtal_ok = eng.crystal_underneath_wire_crossings == 0
            dist_txt = f"{eng.crystal_mcu_distance_mm:.2f} mm" if eng.crystal_mcu_distance_mm is not None else "N/A"
            lines.append(
                f"| 晶振防护（距MCU / 底部跨线 / GND围栏孔） | 距 `{dist_txt}` / 跨线 **`{eng.crystal_underneath_wire_crossings}`** / 围栏 `{eng.crystal_via_fence_count or 0}` 孔 | 底部跨线 `0` + 连续地参考 | {'✅' if xtal_ok else '❌'} |"
            )
        lines.append("")

    if report.diff_pair_measurements:
        lines.extend([
            "## 五、逐对差分等长实测明细",
            "",
            "| 差分对 | 协议 / 速率档 | P 线长 (mm) | N 线长 (mm) | 实测差 (mm) | 上限 (mm) | 紧耦合率 | 判定 | 建议调线位置 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ])
        for dm in report.diff_pair_measurements:
            icon = "✅" if dm.passed else "❌"
            p_s = f"{dm.pos_length_mm:.3f}" if dm.pos_length_mm is not None else "N/A"
            n_s = f"{dm.neg_length_mm:.3f}" if dm.neg_length_mm is not None else "N/A"
            sk_s = f"{dm.skew_mm:.3f}" if dm.skew_mm is not None else "N/A"
            cpl_s = f"{dm.coupled_ratio_pct:.1f}%" if dm.coupled_ratio_pct is not None else "N/A"
            hint = "—"
            if not dm.passed and dm.shorter_net:
                if dm.suggested_tune_segment_mm:
                    s0, s1 = dm.suggested_tune_segment_mm
                    hint = f"`{dm.shorter_net}` @ {dm.suggested_tune_layer} `{s0}->{s1}`"
                else:
                    hint = f"补长 `{dm.shorter_net}`"
            lines.append(
                f"| `{_md_cell(dm.pair_name)}` | `{_md_cell(dm.protocol)}/{_md_cell(dm.speed_band)}` | `{p_s}` | `{n_s}` | **`{sk_s}`** | `{dm.limit_mm:.3f}` | `{cpl_s}` | {icon} | {hint} |"
            )
        lines.append("")

    if report.actionable_fixes:
        lines.extend([
            "## 六、手术刀级精准修复清单（`actionable_fixes`）",
            "",
            "| 编号 | 级别 | 类别 | 目标器件 / 网络 | 位置 / 线段 (mm) | 实测 vs 要求 | 建议动刀方案 |",
            "| :---: | :---: | :---: | :--- | :--- | :--- | :--- |",
        ])
        for fx in report.actionable_fixes:
            targets = ", ".join(fx.target_designators[:3] + fx.target_nets[:3]) or "—"
            loc_str = "—"
            if fx.segment_mm:
                loc_str = f"{fx.layer or ''} `{fx.segment_mm[0]}->{fx.segment_mm[1]}`".strip()
            elif fx.location_mm:
                loc_str = f"{fx.layer or ''} `{fx.location_mm}`".strip()
            lines.append(
                f"| `{_md_cell(fx.fix_id)}` | `{_md_cell(fx.severity)}` | `{_md_cell(fx.category)}` | `{_md_cell(targets)}` | {loc_str} | {_md_cell(fx.measured)}（要求 {_md_cell(fx.limit)}） | {_md_cell(fx.suggested_action)} |"
            )
        lines.append("")

    if report.drc_violations:
        lines.extend([
            "## 七、原生 DRC 报错明细",
            "",
            "| 规则 | 类型 | 位置 (mm) | 对象 1 | 对象 2 | 间距 / 要求 (mm) |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        for v in report.drc_violations[:25]:
            lines.append(
                f"| `{_md_cell(v.rule_name)}` | `{_md_cell(v.error_type)}` | `({v.position_mm[0]:.2f}, {v.position_mm[1]:.2f})` | `{_md_cell(v.obj1)}` | `{_md_cell(v.obj2)}` | `{v.min_distance_mm}` / `{v.clearance_mm}` |"
            )
        lines.append("")

    if report.feedback_for_next_iter and not report.actionable_fixes:
        lines.extend(["## 八、纠偏摘要", ""])
        for fb in report.feedback_for_next_iter:
            lines.append(f"- {fb}")
        lines.append("")

    return "\n".join(lines)
