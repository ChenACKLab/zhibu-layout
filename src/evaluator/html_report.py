"""Self-contained interactive HTML DFM & Engineering Scorecard generator (`eval_report.html`)."""

from __future__ import annotations

import base64
import html
from pathlib import Path
from typing import Any

from src.schemas.eval_report import EvalReport


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else "—"), quote=True)


def render_eval_html(
    report: EvalReport,
    *,
    v2_stats: dict[str, Any] | None = None,
    preview_path: str | Path | None = None,
) -> str:
    """Render a zero-dependency, portable single-file HTML engineering review scorecard."""
    m = report.metrics
    eng = m.engineering_metrics
    vs = report.verification_session
    passed = report.pass_status.overall_pass
    badge_cls = "badge-pass" if passed else "badge-warn"
    badge_text = "PASS · 准予打板" if passed else "NEEDS ITERATION · 待纠偏"

    # Embed preview PNG as base64 data URI so the HTML file is 100% portable
    img_html = '<div class="empty-note">未生成预览图</div>'
    cand_preview = Path(preview_path) if preview_path else (Path(vs.screenshot_path) if vs.screenshot_path else None)
    if cand_preview is not None and cand_preview.is_file():
        b64 = base64.b64encode(cand_preview.read_bytes()).decode("ascii")
        img_html = f'<img class="board-preview" src="data:image/png;base64,{b64}" alt="PCB Fresh-Session Preview" />'

    # Power ampacity rows
    power_rows_html = ""
    if eng and eng.power_net_verifications:
        rows = []
        for pv in eng.power_net_verifications:
            meas = (
                f"{pv.measured_min_width_mm:.3f} ~ {pv.measured_max_width_mm:.3f} mm"
                if (pv.measured_min_width_mm is not None and pv.measured_max_width_mm is not None)
                else "铺铜/内电层"
            )
            carrier = "局部电源铜皮" if pv.has_local_power_pour else ("独立内电层" if pv.has_inner_power_plane else "走线主干")
            st = '<span class="pill ok">PASS</span>' if pv.ampacity_passed else '<span class="pill fail">FAIL</span>'
            rows.append(
                "<tr>"
                f"<td><code>{_esc(pv.net_name)}</code></td>"
                f"<td>{pv.expected_current_a:.2f} A</td>"
                f"<td>{pv.copper_oz:.1f} oz / {pv.temp_rise_c:.0f}°C</td>"
                f"<td>{pv.ipc_min_width_mm:.3f} mm</td>"
                f"<td>{pv.planned_trunk_width_mm:.3f} mm ({_esc(pv.planned_delivery_mode)})</td>"
                f"<td><code>{_esc(pv.planned_pad_connection)}</code></td>"
                f"<td>{meas}</td>"
                f"<td>{carrier}</td>"
                f"<td>{st}</td>"
                "</tr>"
            )
        power_rows_html = "\n".join(rows)
    else:
        power_rows_html = '<tr><td colspan="9" class="muted">无显式高电流电源计算条目</td></tr>'

    # Constraint rows
    constraint_rows = []
    for ck in report.constraint_checks:
        st = '<span class="pill ok">PASS</span>' if ck.passed else '<span class="pill fail">FAIL</span>'
        constraint_rows.append(
            "<tr>"
            f"<td><code>{_esc(ck.constraint_id)}</code></td>"
            f"<td><span class=\"pill src\">{_esc(ck.source_level)}</span></td>"
            f"<td>{st}</td>"
            f"<td>{_esc(ck.measured_value)}</td>"
            f"<td>{_esc(ck.threshold_value)}</td>"
            f"<td>{_esc(ck.detail)}</td>"
            "</tr>"
        )
    constraint_rows_html = "\n".join(constraint_rows) or '<tr><td colspan="6" class="muted">无约束记录</td></tr>'

    # Stage timing waterfall
    timings = (v2_stats or {}).get("stageTimingsMs") or {}
    stage_bars_html = ""
    stage_items = [
        (k, float(v))
        for k, v in timings.items()
        if k != "totalScriptMs" and isinstance(v, (int, float)) and v >= 0
    ]
    if stage_items:
        total_ms = max(sum(v for _, v in stage_items), 1.0)
        bars = []
        for k, v in stage_items:
            pct = max(2.0, min(100.0, (v / total_ms) * 100.0))
            bars.append(
                "<div class=\"bar-row\">"
                f"<div class=\"bar-label\"><code>{_esc(k)}</code></div>"
                "<div class=\"bar-track\">"
                f"<div class=\"bar-fill\" style=\"width:{pct:.1f}%\"></div>"
                "</div>"
                f"<div class=\"bar-val\">{v/1000.0:.2f}s</div>"
                "</div>"
            )
        stage_bars_html = "\n".join(bars)
    else:
        stage_bars_html = '<div class="muted">无阶段耗时遥测数据</div>'

    # Physical DFM tiles
    silk_val = (
        f"{eng.silkscreen_collision_count} / {eng.silkscreen_checked_count}"
        if (eng and eng.silkscreen_checked_count > 0)
        else "未启用"
    )
    silk_ok = not eng or (eng.silkscreen_collision_count == 0 and eng.silkscreen_upside_down_count == 0)
    dec_via_val = (
        f"avg {eng.decoupling_gnd_via_avg_dist_mm:.2f} mm / max {eng.decoupling_gnd_via_max_dist_mm:.2f} mm"
        if (eng and eng.decoupling_gnd_via_max_dist_mm is not None)
        else "N/A"
    )
    xtal_val = (
        f"跨线 {eng.crystal_underneath_wire_crossings} · 护栏孔 {eng.crystal_via_fence_count or 0}"
        if (eng and eng.crystal_underneath_wire_crossings is not None)
        else "无晶振"
    )

    # DRC violations block
    drc_block = ""
    if report.drc_violations:
        v_rows = []
        for v in report.drc_violations[:25]:
            v_rows.append(
                "<tr>"
                f"<td><code>{_esc(v.rule_name)}</code></td>"
                f"<td>{_esc(v.error_type)}</td>"
                f"<td>({v.position_mm[0]:.2f}, {v.position_mm[1]:.2f}) mm</td>"
                f"<td><code>{_esc(v.obj1)}</code></td>"
                f"<td><code>{_esc(v.obj2)}</code></td>"
                f"<td>{_esc(v.clearance_mm)} / {_esc(v.min_distance_mm)}</td>"
                "</tr>"
            )
        drc_block = (
            '<section class="card"><h2>原生 DRC 报错明细</h2>'
            '<div class="table-wrap"><table><thead><tr>'
            "<th>规则</th><th>类型</th><th>位置</th><th>对象 1</th><th>对象 2</th><th>实测/要求 (mm)</th>"
            f"</tr></thead><tbody>{''.join(v_rows)}</tbody></table></div></section>"
        )

    # Surgical actionable fixes block
    fixes_block = ""
    if report.actionable_fixes:
        fx_rows = []
        for fx in report.actionable_fixes:
            sev_cls = "fail" if fx.severity == "P0_BLOCKER" else ("src" if fx.severity == "P1_ELECTRICAL" else "ok")
            targets = ", ".join(fx.target_designators[:3] + fx.target_nets[:3]) or "—"
            loc = (
                f"{fx.layer or ''} {fx.segment_mm[0]}→{fx.segment_mm[1]}"
                if fx.segment_mm
                else (f"{fx.layer or ''} {fx.location_mm}" if fx.location_mm else "—")
            )
            fx_rows.append(
                "<tr>"
                f"<td><code>{_esc(fx.fix_id)}</code></td>"
                f"<td><span class=\"pill {sev_cls}\">{_esc(fx.severity)}</span></td>"
                f"<td><code>{_esc(fx.category)}</code></td>"
                f"<td><code>{_esc(targets)}</code></td>"
                f"<td><code>{_esc(loc.strip())}</code></td>"
                f"<td>{_esc(fx.measured)}</td>"
                f"<td>{_esc(fx.suggested_action)}</td>"
                "</tr>"
            )
        fixes_block = (
            '<section class="card"><h2>手术刀级精准修复清单 (actionable_fixes)</h2>'
            '<div class="table-wrap"><table><thead><tr>'
            "<th>编号</th><th>级别</th><th>类别</th><th>目标器件 / 网络</th><th>坐标 / 线段 (mm)</th><th>实测问题</th><th>精准修复动作</th>"
            f"</tr></thead><tbody>{''.join(fx_rows)}</tbody></table></div></section>"
        )

    # Per-pair differential measurements block
    diff_block = ""
    if report.diff_pair_measurements:
        dp_rows = []
        for dm in report.diff_pair_measurements:
            st = '<span class="pill ok">PASS</span>' if dm.passed else '<span class="pill fail">FAIL</span>'
            p_s = f"{dm.pos_length_mm:.3f}" if dm.pos_length_mm is not None else "N/A"
            n_s = f"{dm.neg_length_mm:.3f}" if dm.neg_length_mm is not None else "N/A"
            sk_s = f"{dm.skew_mm:.3f}" if dm.skew_mm is not None else "N/A"
            cpl_s = f"{dm.coupled_ratio_pct:.1f}%" if dm.coupled_ratio_pct is not None else "N/A"
            hint = (
                f"{dm.shorter_net} @ {dm.suggested_tune_layer} {dm.suggested_tune_segment_mm[0]}→{dm.suggested_tune_segment_mm[1]}"
                if (not dm.passed and dm.shorter_net and dm.suggested_tune_segment_mm)
                else "—"
            )
            dp_rows.append(
                "<tr>"
                f"<td><code>{_esc(dm.pair_name)}</code></td>"
                f"<td><code>{_esc(dm.protocol)}/{_esc(dm.speed_band)}</code></td>"
                f"<td>{p_s} mm</td>"
                f"<td>{n_s} mm</td>"
                f"<td><strong>{sk_s} mm</strong></td>"
                f"<td>≤ {dm.limit_mm:.3f} mm</td>"
                f"<td>{cpl_s}</td>"
                f"<td>{st}</td>"
                f"<td><code>{_esc(hint)}</code></td>"
                "</tr>"
            )
        diff_block = (
            '<section class="card"><h2>逐对差分等长与紧耦合实测明细</h2>'
            '<div class="table-wrap"><table><thead><tr>'
            "<th>差分对</th><th>协议 / 速率档</th><th>P 线长</th><th>N 线长</th><th>实测差</th><th>上限</th><th>紧耦合率</th><th>判定</th><th>建议调线段</th>"
            f"</tr></thead><tbody>{''.join(dp_rows)}</tbody></table></div></section>"
        )

    # Feedback block
    fb_html = ""
    if report.feedback_for_next_iter and not report.actionable_fixes:
        items = "".join(f"<li>{_esc(x)}</li>" for x in report.feedback_for_next_iter)
        fb_html = f'<section class="card"><h2>下一轮迭代纠偏建议</h2><ul class="fb-list">{items}</ul></section>'

    cloud_badge = ""
    if vs.cloud_project_uuid:
        cloud_badge = f'<span class="pill cloud">JLCEDA Cloud · <code>cloud:{_esc(vs.cloud_project_uuid)}</code></span>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>智布 Layout DFM 工程审查报告 — {_esc(report.run_id)}</title>
  <style>
    :root {{
      --bg: #0b1020; --card: #121a2f; --card-alt: #18223d; --border: #263455;
      --text: #e6edf8; --muted: #93a4c4; --accent: #38bdf8;
      --ok: #22c55e; --warn: #f59e0b; --fail: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0; padding: 24px; background: var(--bg); color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      line-height: 1.55;
    }}
    .wrap {{ max-width: 1220px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }}
    header.hero {{
      background: linear-gradient(135deg, #132042 0%, #0f172a 100%);
      border: 1px solid var(--border); border-radius: 14px; padding: 22px 26px;
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 14px;
    }}
    .hero h1 {{ margin: 0 0 6px 0; font-size: 22px; letter-spacing: 0.2px; }}
    .meta {{ color: var(--muted); font-size: 13px; display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
    .badge {{ padding: 8px 16px; border-radius: 999px; font-weight: 700; font-size: 14px; }}
    .badge-pass {{ background: rgba(34,197,94,0.16); color: #4ade80; border: 1px solid rgba(34,197,94,0.45); }}
    .badge-warn {{ background: rgba(245,158,11,0.16); color: #fbbf24; border: 1px solid rgba(245,158,11,0.45); }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }}
    .kpi {{
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;
    }}
    .kpi .label {{ font-size: 12px; color: var(--muted); margin-bottom: 4px; }}
    .kpi .val {{ font-size: 22px; font-weight: 700; }}
    .kpi .sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
    .val.ok {{ color: #4ade80; }}
    .val.fail {{ color: #f87171; }}
    .card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 18px 22px;
    }}
    .card h2 {{ margin: 0 0 12px 0; font-size: 16px; color: #f1f5f9; border-left: 3px solid var(--accent); padding-left: 10px; }}
    .preview-box {{
      background: #050811; border: 1px solid var(--border); border-radius: 10px; padding: 10px; text-align: center;
    }}
    .board-preview {{ max-width: 100%; height: auto; border-radius: 6px; }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th, td {{ padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
    th {{ color: var(--muted); font-weight: 600; background: var(--card-alt); }}
    code {{ background: rgba(148,163,184,0.14); padding: 1px 6px; border-radius: 5px; font-family: ui-monospace, Consolas, monospace; font-size: 12px; }}
    .pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
    .pill.ok {{ background: rgba(34,197,94,0.15); color: #4ade80; }}
    .pill.fail {{ background: rgba(239,68,68,0.16); color: #f87171; }}
    .pill.src {{ background: rgba(56,189,248,0.15); color: #7dd3fc; }}
    .pill.cloud {{ background: rgba(99,102,241,0.18); color: #a5b4fc; border: 1px solid rgba(99,102,241,0.4); }}
    .bar-row {{ display: grid; grid-template-columns: 220px 1fr 70px; align-items: center; gap: 10px; margin: 7px 0; }}
    .bar-track {{ background: var(--card-alt); height: 10px; border-radius: 999px; overflow: hidden; }}
    .bar-fill {{ background: linear-gradient(90deg, #38bdf8, #818cf8); height: 100%; border-radius: 999px; }}
    .bar-val {{ text-align: right; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }}
    .muted {{ color: var(--muted); font-size: 13px; }}
    .fb-list {{ margin: 0; padding-left: 18px; color: #fcd34d; }}
    .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="hero">
      <div>
        <h1>智布 Layout（zhibu-layout）工程审查与 DFM 报告</h1>
        <div class="meta">
          <span>Run: <code>{_esc(report.run_id)}</code> (Iter {report.iteration})</span>
          <span>独立新会话取证: <code>reopened_in_fresh_session=True</code></span>
          <span>CLI: <code>v{_esc(vs.cli_version)}</code></span>
          <span>验证目标: <code>{_esc(vs.eprj3_path)}</code></span>
          {cloud_badge}
        </div>
      </div>
      <div class="badge {badge_cls}">{badge_text}</div>
    </header>

    <section class="kpi-grid">
      <div class="kpi">
        <div class="label">独立重开原生 DRC</div>
        <div class="val {'ok' if m.drc_error_count == 0 and vs.drc_state == 'passed' else 'fail'}">{m.drc_error_count}</div>
        <div class="sub">state={_esc(vs.drc_state)}</div>
      </div>
      <div class="kpi">
        <div class="label">未布通飞线</div>
        <div class="val {'ok' if m.unrouted_ratlines == 0 else 'fail'}">{m.unrouted_ratlines}</div>
        <div class="sub">{m.unrouted_rate*100:.2f}% (初始 {m.total_ratlines_initial})</div>
      </div>
      <div class="kpi">
        <div class="label">约束遵从率</div>
        <div class="val {'ok' if m.constraint_compliance_rate >= 0.85 else 'fail'}">{m.constraint_compliance_rate*100:.1f}%</div>
        <div class="sub">目标 ≥ 85.0%</div>
      </div>
      <div class="kpi">
        <div class="label">板层 / 线长 / 过孔</div>
        <div class="val">{m.copper_layer_count}L</div>
        <div class="sub">{m.total_trace_length_mm:.1f} mm · {m.via_count} vias</div>
      </div>
      <div class="kpi">
        <div class="label">丝印碰撞 / 倒置 / 重复</div>
        <div class="val {'ok' if (silk_ok and (eng.silkscreen_duplicate_count if eng else 0) == 0) else 'fail'}">{_esc(silk_val)}</div>
        <div class="sub">倒置 {eng.silkscreen_upside_down_count if eng else 0} · 重复 {eng.silkscreen_duplicate_count if eng else 0}</div>
      </div>
      <div class="kpi">
        <div class="label">引擎耗时 / 模型</div>
        <div class="val">{report.run_telemetry.engine_latency_sec:.1f}s</div>
        <div class="sub">{_esc(report.run_telemetry.provider)}/{_esc(report.run_telemetry.model)}</div>
      </div>
    </section>

    <section class="card">
      <h2>独立重开渲染预览图</h2>
      <div class="preview-box">{img_html}</div>
    </section>

    <div class="two-col">
      <section class="card">
        <h2>物理 DFM 专项体检</h2>
        <div class="table-wrap">
          <table>
            <tbody>
              <tr><th>工艺画像</th><td><code>{_esc(eng.profile_name if eng else 'default')}</code></td></tr>
              <tr><th>去耦电容 GND 回流过孔</th><td>{_esc(dec_via_val)}</td></tr>
              <tr><th>去耦焊盘平均距离</th><td>{f'{m.avg_decoupling_distance_mm:.3f} mm' if m.avg_decoupling_distance_mm is not None else 'N/A'}</td></tr>
              <tr><th>差分对最大等长差</th><td>{f'{m.diff_pair_max_skew_mm:.3f} mm' if m.diff_pair_max_skew_mm is not None else 'N/A'}</td></tr>
              <tr><th>USB3 / USB2 紧耦合率</th><td>{f'{eng.diff_usb3_coupled_ratio_pct:.1f}% ({eng.diff_usb3_pair_count}对)' if (eng and eng.diff_usb3_coupled_ratio_pct is not None) else 'N/A'} / {f'{eng.diff_usb2_coupled_ratio_pct:.1f}% ({eng.diff_usb2_pair_count}对)' if (eng and eng.diff_usb2_coupled_ratio_pct is not None) else 'N/A'}</td></tr>
              <tr><th>晶振隔离与护栏</th><td>{_esc(xtal_val)}</td></tr>
              <tr><th>顶/底贴片分布</th><td>TOP={m.side_distribution.top_smd_count}, BOT={m.side_distribution.bottom_smd_count}, THT={m.side_distribution.tht_count} ({m.side_distribution.primary_side_smd_ratio*100:.1f}%)</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <h2>引擎阶段耗时瀑布</h2>
        {stage_bars_html}
      </section>
    </div>

    <section class="card">
      <h2>IPC-2152 电源载流与铺铜实测核验</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>网络</th><th>预期电流</th><th>铜厚 / 温升</th><th>IPC 最小线宽</th>
              <th>规划主干 / 方式</th><th>焊盘连接</th><th>实测线宽</th><th>承载方式</th><th>判定</th>
            </tr>
          </thead>
          <tbody>{power_rows_html}</tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <h2>逐条约束遵从核验</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>ID</th><th>来源层级</th><th>判定</th><th>实测值</th><th>阈值</th><th>说明</th></tr>
          </thead>
          <tbody>{constraint_rows_html}</tbody>
        </table>
      </div>
    </section>

    {fixes_block}
    {diff_block}
    {drc_block}
    {fb_html}
  </div>
</body>
</html>
"""
