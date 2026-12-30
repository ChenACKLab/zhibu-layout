"""Lightweight Hardware Exoskeleton runners for the 4 independent atomic commands:
  - `zhibu-layout rules`      (zero-hallucination engineering parameter book)
  - `zhibu-layout place`      (0-collision placement only, hands control back to AI + easyeda-cli)
  - `zhibu-layout silkscreen` (standalone 0-collision / 0-upside-down silkscreen cleanup)
  - `zhibu-layout audit`      (strictly read-only fresh-session surgical audit + preview.png)
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.bridge.lceda_cli import (
    EdaCliError,
    LcedaCli,
    parse_project_ref,
    resolve_eprj3_entry,
    sanitize_cloud_project_slug,
)
from src.bridge.units import mil_to_mm, mm_to_mil
from src.engine.executor import LAYER_NAME_TO_EDA_ID
from src.engine.impedance_calc import compute_impedance_plan
from src.engine.legalizer import DeterministicLegalizer
from src.engine.power_calc import compute_power_net_plans
from src.engine.silkscreen import build_silkscreen_plan_from_live
from src.engine.topology_discovery import (
    discover_crystal_groups,
    discover_decoupling_rails,
    discover_diff_coupling_cap_pairs,
    discover_diff_pairs,
    discover_edge_connectors,
)
from src.evaluator import FreshSessionEvaluator, render_eval_html, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.parser.board_parser import PARSE_SCRIPT, normalize_raw_board, parse_eprj3_project
from src.paths import get_bridge_script_path
from src.planner import build_rule_based_baseline_plan, validate_plan_semantics
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile, load_engineering_profile
from src.schemas.layout_constraints import LayoutConstraints
from src.schemas.layout_plan import LayoutPlan

APPLY_PLACEMENT_SCRIPT = get_bridge_script_path("apply_placement.js")
APPLY_SILKSCREEN_SCRIPT = get_bridge_script_path("apply_silkscreen.js")


def _resolve_active_alias(project_path: str | Path, cli: LcedaCli) -> str | Path:
    if isinstance(project_path, str) and project_path.strip().lower() == "active":
        active = cli.get_active_user_project()
        if not active or not active.get("ref"):
            raise EdaCliError(
                "No open project detected in any running JLCEDA Pro user window (`origin: user`). "
                "Open a project in JLCEDA Pro first, or pass `cloud:<uuid>` / `.epro2` / `.eprj3` explicitly.",
                code="NO_ACTIVE_USER_PROJECT",
            )
        return str(active["ref"])
    return project_path


def _check_mutation_target_policy(
    project_ref: str | Path,
    *,
    in_place: bool,
    clone_name: str | None,
    command_name: str,
) -> dict[str, Any] | None:
    """Enforce explicit `--in-place` vs `--clone-name` on mutating cloud commands (zero silent junk clones!)."""
    if in_place and clone_name:
        return {
            "ok": False,
            "exit_code": 2,
            "error": f"`zhibu-layout {command_name}`: `--in-place` and `--clone-name` are mutually exclusive.",
        }
    ref = parse_project_ref(project_ref)
    if ref.kind == "cloud" and not in_place and not clone_name:
        return {
            "ok": False,
            "exit_code": 2,
            "error": (
                f"Cloud write protection (`zhibu-layout {command_name}`): never auto-clones junk cloud copies. "
                "Explicitly pass `--in-place` (edit this cloud working board directly) OR "
                "`--clone-name <name>` (create one named working copy)."
            ),
        }
    if ref.kind == "epro" and not clone_name:
        return {
            "ok": False,
            "exit_code": 2,
            "error": (
                f"`zhibu-layout {command_name}` with `.epro2`/`.epro` input requires `--clone-name <name>` "
                "to name the imported cloud working project."
            ),
        }
    return None


@dataclass(frozen=True)
class OpenedMutationTarget:
    session_id: str
    target_ref: str
    cloud_project_uuid: str | None = None
    cloud_project_name: str | None = None
    local_write_back_dir: Path | None = None


@contextmanager
def open_mutation_target(
    cli: LcedaCli,
    resolved: str | Path,
    *,
    in_place: bool,
    clone_name: str | None = None,
    out_dir: str | Path | None = None,
    default_copy_subdir: str = "working_project",
    cloud_team: str | None = None,
    cloud_folder: str | None = None,
    headless: bool = True,
) -> Iterator[OpenedMutationTarget]:
    """Open `cloud:<uuid>`, `.epro2`/`.epro`, or local `.eprj3` for guarded in-place or copied edits."""
    ref = parse_project_ref(resolved)
    if ref.kind == "cloud" and ref.cloud_uuid:
        if in_place:
            cm = cli.open_cloud_project(ref.cloud_uuid, headless=headless)
            target_cloud_name: str | None = None
        else:
            assert clone_name is not None
            ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
            cm = cli.open_cloud_project(
                None,
                headless=headless,
                clone_from_uuid=ref.cloud_uuid,
                friendly_name=clone_name,
                project_name=f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}",
                team_hint=cloud_team,
                folder_uuid=cloud_folder,
            )
            target_cloud_name = clone_name
        with cm as cs:
            yield OpenedMutationTarget(
                session_id=cs.session.session_id,
                target_ref=f"cloud:{cs.project_uuid}",
                cloud_project_uuid=cs.project_uuid,
                cloud_project_name=target_cloud_name or cs.friendly_name,
            )
        return

    if ref.kind == "epro" and ref.path is not None:
        if not clone_name:
            raise ValueError("Mutating an `.epro2`/`.epro` archive requires `--clone-name <name>`.")
        ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
        with cli.open_cloud_project(
            None,
            headless=headless,
            import_epro2_path=ref.path,
            friendly_name=clone_name,
            project_name=f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}",
            team_hint=cloud_team,
            folder_uuid=cloud_folder,
        ) as cs:
            yield OpenedMutationTarget(
                session_id=cs.session.session_id,
                target_ref=f"cloud:{cs.project_uuid}",
                cloud_project_uuid=cs.project_uuid,
                cloud_project_name=clone_name,
            )
        return

    src_dir, src_eprj3 = resolve_eprj3_entry(resolved)
    if in_place:
        write_back_dir = src_dir
    elif out_dir is not None:
        sub = sanitize_cloud_project_slug(clone_name) if clone_name else default_copy_subdir
        write_back_dir = Path(out_dir).resolve() / sub
    elif clone_name:
        write_back_dir = src_dir.parent / clone_name
    else:
        raise ValueError(
            "Local `.eprj3` mutation requires `--in-place`, `--out-dir <dir>`, or `--clone-name <name>` "
            "so the source project is never overwritten silently."
        )
    target_eprj3 = (write_back_dir / src_eprj3.name).resolve()
    with cli.open_eprj3(
        src_eprj3,
        write_back_dir=write_back_dir,
        headless=headless,
        force_stage_copy=True,
    ) as staged:
        yield OpenedMutationTarget(
            session_id=staged.session.session_id,
            target_ref=str(target_eprj3).replace("\\", "/"),
            local_write_back_dir=write_back_dir,
        )


def _render_engineering_rules_markdown(
    *,
    context: BoardContext,
    constraints: LayoutConstraints,
    profile: EngineeringProfile,
    rules_payload: dict[str, Any],
) -> str:
    bx = context.board.bbox_mm
    imp = rules_payload["impedance"]
    pwr_list = rules_payload["power_rails"]
    dec_rails = rules_payload["decoupling_order"]
    diff_caps = rules_payload["diff_coupling_caps"]
    crystals = rules_payload["crystals"]
    edges = rules_payload["edge_connectors"]
    l3_list = rules_payload["l3_fallback_notices"]

    lines: list[str] = [
        f"# 智布 Layout 硬件工程参数书（`zhibu-layout rules`）— `{context.project.name}`",
        "",
        f"> **板框与层数**：`{bx.width:.2f} × {bx.height:.2f} mm` | `{context.stackup.copper_layer_count} 层` | 非安装孔器件 `{rules_payload['component_count']}` 颗 | 差分对 `{len(rules_payload['diff_pairs'])}` 对  ",
        f"> **工艺画像**：`{profile.profile_name}` | 外层 `{profile.electrical.copper_thickness_oz} oz` / 内层 `{profile.electrical.inner_copper_thickness_oz} oz` / 温升 `ΔT={profile.electrical.temp_rise_c:.0f}°C` | 叠层阻抗预设 `{imp['stackup_preset']}`",
        "",
        "## 1. 叠层阻抗与线宽/线距硬指标（零猜测）",
        f"- **参考平面建议**：{imp['reference_plane_note']}",
        f"- **常规规则**：最小间距 `{imp['effective_clearance_mil']} mil` | 常规信号线宽 `{imp['effective_signal_width_mil']} mil` | 细间距颈缩 `{imp['effective_neck_mil']} mil` | 时钟线宽 `{imp['single_ended_clock_width_mil']} mil`"
        + (f"（检测到细间距 SMD 最小 pitch = `{imp['min_smd_pitch_mm']} mm`）" if imp.get("min_smd_pitch_mm") else ""),
        "",
    ]

    if imp["diff_rules"]:
        lines.extend([
            "| 协议分组 | 目标阻抗 | 线宽 / 线距 / 护距 (mil) | 等长上限 (mm) | 允许布线层 | 差分对数量 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ])
        for dr in imp["diff_rules"]:
            lyrs = ", ".join("TOP" if lid == 1 else ("BOTTOM" if lid == 2 else f"L{lid}") for lid in dr["layers"])
            lines.append(
                f"| `{dr['protocol']}` | `{int(dr['target_impedance_ohm'])}Ω` | `{dr['width_mil']} / {dr['gap_mil']} / {dr['guard_mil']} mil` | `≤ {dr['max_skew_mm']} mm` | `{lyrs}` | `{dr['pair_count']}` |"
            )
        lines.append("")

    lines.extend(["## 2. 电源轨 IPC-2152 载流最小线宽与焊盘颈缩上限", ""])
    if pwr_list:
        lines.extend([
            "| 电源轨 | 预期电流 | IPC 最小线宽 | 焊盘安全颈缩上限 | 建议主干阶梯 (mil) | 推荐承载方式 | 焊盘连接 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        ])
        for p in pwr_list:
            ladder = "/".join(str(x) for x in p["widths_mil"])
            lines.append(
                f"| `{p['net_name']}` | `{p['expected_current_a']:.2f} A` | **`{p['ipc_min_width_mm']:.3f} mm`** | `{p['min_pad_escape_mm']:.3f} mm` (`neck={p['neck_mil']}mil`) | `{ladder} mil` | `{p['delivery_mode']}` | `{p['pad_connection_mode']}` |"
            )
        lines.append("")
    else:
        lines.append("- 未检测到高电流电源轨。\n")

    lines.extend(["## 3. 退耦电容顺序清单（小高频最贴脚 → 大容在外）", ""])
    if dec_rails:
        lines.extend([
            "| 芯片 | 电源轨 | 贴脚优先顺序（由近到远） |",
            "| :--- | :--- | :--- |",
        ])
        for dr in dec_rails:
            seq = " → ".join(f"`{c['designator']}`({c['value']})" for c in dr["caps"])
            lines.append(f"| `{dr['ic_designator']}` ({dr['ic_name'][:20]}) | `{dr['power_net']}` | {seq} |")
        lines.append("")
    else:
        lines.append("- 无匹配退耦电源轨。\n")

    if diff_caps:
        lines.extend(["## 4. 差分串联 AC 耦合电容成对清单（须并排对称贴近接口/芯片）", ""])
        for dc in diff_caps:
            lines.append(f"- `{dc['diff_pair_name']}`: **`{dc['cap_pos']}`** (`{dc['pos_net']}`) ↔ **`{dc['cap_neg']}`** (`{dc['neg_net']}`) [{dc['value']}]")
        lines.append("")

    if crystals:
        lines.extend(["## 5. 晶振隔离保护清单（距芯片 ≤ 6mm、底层禁跨线、外围包地孔）", ""])
        for cr in crystals:
            lc = ", ".join(cr["load_caps"]) or "无"
            lines.append(
                f"- **`{cr['crystal_designator']}`** ({cr['crystal_name']}) → 芯片 `{cr['mcu_designator'] or 'TBD'}` | 时钟网 `{', '.join(cr['clock_nets'])}` | 负载电容 `{lc}`"
            )
        lines.append("")

    if edges:
        lines.extend([
            "## 6. 板边接插件与机械探边规范",
            "",
            "| 位号 | 型号 / 封装 | 识别口标 | 机械探边规范 |",
            "| :--- | :--- | :---: | :--- |",
        ])
        for ec in edges:
            lines.append(f"| `{ec['designator']}` | `{ec['name'][:24]}` (`{ec['mount_type']}`) | `{ec['port_label'] or '-'}` | {ec['overhang_note']} |")
        lines.append("")

    lines.extend(["## 7. L3_FALLBACK 人工复核提示（严禁编造数据手册页码）", ""])
    if l3_list:
        for fn in l3_list:
            lines.append(f"- ⚠️ **`{fn['designator']}`** (`{fn['lcsc_part'] or 'N/A'}` / `{fn['mpn'] or 'N/A'}`): {fn['reason']}")
    else:
        lines.append("- 无（全部关键芯片均命中 L1/L2 可溯源规则库）。")
    lines.append("")
    return "\n".join(lines)


def run_rules_spec(
    *,
    out_dir: str | Path,
    project_path: str | Path | None = None,
    context_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    board_name: str | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Generate a zero-hallucination hardware engineering rules & parameter book (strictly read-only)."""
    t0 = time.perf_counter()
    if project_path is None and context_path is None:
        raise ValueError("`zhibu-layout rules` requires either `--project <ref>` or `--context <board_context.json>`.")

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    profile = load_engineering_profile(profile_path)

    from_cache = False
    if context_path is not None:
        context = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
        from_cache = True
    else:
        assert project_path is not None
        active_cli = cli or LcedaCli()
        resolved = _resolve_active_alias(project_path, active_cli)
        context = parse_eprj3_project(
            resolved,
            board_name=board_name,
            cli=active_cli,
            headless=headless,
            skip_schematic=True,
        )

    constraints = KnowledgeRetriever().retrieve(context)
    imp_plan = compute_impedance_plan(context, profile)
    power_plans = compute_power_net_plans(context, None, profile)
    dec_rails = discover_decoupling_rails(context)
    diff_pairs = discover_diff_pairs(context)
    diff_caps = discover_diff_coupling_cap_pairs(context, diff_pairs)
    crystals = discover_crystal_groups(context)
    edge_conns = discover_edge_connectors(context)
    non_mounting_cnt = sum(1 for c in context.components if c.category_hint != "MOUNTING")

    ctx_file = out_root / "board_context.json"
    cst_file = out_root / "layout_constraints.json"
    rules_json_file = out_root / "engineering_rules.json"
    rules_md_file = out_root / "engineering_rules.md"

    ctx_file.write_text(context.model_dump_json(indent=2) + "\n", encoding="utf-8")
    cst_file.write_text(constraints.model_dump_json(indent=2) + "\n", encoding="utf-8")

    elapsed = round(time.perf_counter() - t0, 3)
    rules_payload: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "project_name": context.project.name,
        "project_ref": context.project.project_path,
        "from_context_cache": from_cache,
        "elapsed_sec": elapsed,
        "copper_layer_count": context.stackup.copper_layer_count,
        "board_size_mm": [round(context.board.bbox_mm.width, 3), round(context.board.bbox_mm.height, 3)],
        "component_count": non_mounting_cnt,
        "profile_name": profile.profile_name,
        "impedance": imp_plan.to_traceable_dict(),
        "power_rails": [p.to_traceable_dict() for p in power_plans],
        "diff_pairs": [dp.model_dump(mode="json") for dp in diff_pairs],
        "decoupling_order": [
            {
                "ic_designator": r.ic_designator,
                "ic_name": r.ic_name,
                "power_net": r.power_net,
                "ic_pin_numbers": r.ic_pin_numbers,
                "caps": [
                    {
                        "designator": c.designator,
                        "value": c.value,
                        "capacitance_f": c.capacitance_f,
                        "footprint": c.footprint,
                        "is_hf_small": c.is_hf_small,
                        "is_bulk": c.is_bulk,
                    }
                    for c in r.caps
                ],
            }
            for r in dec_rails
        ],
        "diff_coupling_caps": [
            {
                "diff_pair_name": d.diff_pair_name,
                "pos_net": d.pos_net,
                "neg_net": d.neg_net,
                "cap_pos": d.cap_pos,
                "cap_neg": d.cap_neg,
                "value": d.value,
            }
            for d in diff_caps
        ],
        "crystals": [
            {
                "crystal_designator": cr.crystal_designator,
                "crystal_name": cr.crystal_name,
                "mcu_designator": cr.mcu_designator,
                "clock_nets": cr.clock_nets,
                "load_caps": cr.load_caps,
            }
            for cr in crystals
        ],
        "edge_connectors": [
            {
                "designator": ec.designator,
                "name": ec.name,
                "footprint": ec.footprint,
                "mount_type": ec.mount_type,
                "port_label": ec.port_label,
                "allows_mechanical_overhang": ec.allows_mechanical_overhang,
                "body_size_mm": list(ec.body_size_mm),
                "overhang_note": ec.overhang_note,
            }
            for ec in edge_conns
        ],
        "l3_fallback_notices": [fn.model_dump(mode="json") for fn in constraints.fallback_notices],
        "constraint_counts": constraints.summary.by_source_level.model_dump(mode="json"),
        "artifacts": {
            "engineering_rules_md": str(rules_md_file).replace("\\", "/"),
            "engineering_rules_json": str(rules_json_file).replace("\\", "/"),
            "board_context": str(ctx_file).replace("\\", "/"),
            "layout_constraints": str(cst_file).replace("\\", "/"),
        },
    }

    md_text = _render_engineering_rules_markdown(
        context=context,
        constraints=constraints,
        profile=profile,
        rules_payload=rules_payload,
    )
    rules_md_file.write_text(md_text, encoding="utf-8")
    rules_json_file.write_text(json.dumps(rules_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rules_payload


def run_place_only(
    *,
    project_path: str | Path,
    in_place: bool = False,
    clone_name: str | None = None,
    plan_path: str | Path | None = None,
    context_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    clear_routing: bool = False,
    board_name: str | None = None,
    cloud_team: str | None = None,
    cloud_folder: str | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Run deterministic 0-collision placement writeback ONLY (zero routing/pours/locking)."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)

    guard_err = _check_mutation_target_policy(
        resolved, in_place=in_place, clone_name=clone_name, command_name="place"
    )
    if guard_err is not None:
        return guard_err

    profile = load_engineering_profile(profile_path)
    if context_path is not None:
        context = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
    else:
        context = parse_eprj3_project(
            resolved, board_name=board_name, cli=active_cli, headless=headless, skip_schematic=True
        )

    constraints = KnowledgeRetriever().retrieve(context)
    if plan_path is not None:
        plan = LayoutPlan.model_validate_json(Path(plan_path).read_text(encoding="utf-8-sig"))
        sem_errs = validate_plan_semantics(plan, context, constraints)
        if sem_errs:
            return {
                "ok": False,
                "exit_code": 2,
                "error": f"LayoutPlan failed semantic validation: {sem_errs}",
                "semantic_errors": sem_errs,
            }
    else:
        plan = build_rule_based_baseline_plan(context, constraints, iteration=1)

    legalized = DeterministicLegalizer(profile=profile).legalize(context, plan)
    placements_payload = [
        {
            "primitiveId": p.primitive_id,
            "designator": p.designator,
            "layerId": LAYER_NAME_TO_EDA_ID.get(p.layer, 1),
            "xMil": mm_to_mil(p.x_mm),
            "yMil": mm_to_mil(p.y_mm),
            "rotationDeg": round(p.rotation_deg % 360.0, 2),
        }
        for p in sorted(legalized.placements.values(), key=lambda x: x.designator)
    ]
    invoke_args = {
        "boardName": board_name or context.project.board_name,
        "placements": placements_payload,
        "clearRouting": bool(clear_routing),
    }

    ref = parse_project_ref(resolved)
    target_ref: str
    target_cloud_uuid: str | None = None
    target_cloud_name: str | None = None

    if ref.kind == "cloud" and ref.cloud_uuid:
        if in_place:
            cm = active_cli.open_cloud_project(ref.cloud_uuid, headless=headless)
            target_cloud_name = context.project.name
        else:
            assert clone_name is not None
            ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
            slug = f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}"
            cm = active_cli.open_cloud_project(
                None,
                headless=headless,
                clone_from_uuid=ref.cloud_uuid,
                friendly_name=clone_name,
                project_name=slug,
                team_hint=cloud_team,
                folder_uuid=cloud_folder,
            )
            target_cloud_name = clone_name
        with cm as cs:
            target_cloud_uuid = cs.project_uuid
            res = active_cli.invoke_file(cs.session.session_id, APPLY_PLACEMENT_SCRIPT, args=invoke_args, timeout_ms=90000)
        target_ref = f"cloud:{target_cloud_uuid}"
    elif ref.kind == "epro" and ref.path is not None:
        assert clone_name is not None
        ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
        slug = f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}"
        with active_cli.open_cloud_project(
            None,
            headless=headless,
            import_epro2_path=ref.path,
            friendly_name=clone_name,
            project_name=slug,
            team_hint=cloud_team,
            folder_uuid=cloud_folder,
        ) as cs:
            target_cloud_uuid = cs.project_uuid
            target_cloud_name = clone_name
            res = active_cli.invoke_file(cs.session.session_id, APPLY_PLACEMENT_SCRIPT, args=invoke_args, timeout_ms=90000)
        target_ref = f"cloud:{target_cloud_uuid}"
    else:
        src_dir, src_eprj3 = resolve_eprj3_entry(resolved)
        write_back_dir = src_dir if in_place else (Path(out_dir).resolve() / "placed_project" if out_dir else src_dir)
        with active_cli.open_eprj3(
            src_eprj3,
            write_back_dir=write_back_dir,
            headless=headless,
            force_stage_copy=True,
        ) as staged:
            res = active_cli.invoke_file(staged.session.session_id, APPLY_PLACEMENT_SCRIPT, args=invoke_args, timeout_ms=90000)
        _, out_eprj3 = resolve_eprj3_entry(write_back_dir)
        target_ref = str(out_eprj3.resolve()).replace("\\", "/")

    diag = legalized.diagnostics
    elapsed = round(time.perf_counter() - t0, 3)
    payload: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "target_ref": target_ref,
        "cloud_project_uuid": target_cloud_uuid,
        "cloud_project_name": target_cloud_name,
        "modified_count": int(res.get("modifiedCount", 0)),
        "cleared_existing_tracks": int(res.get("clearedExistingTracks", 0)),
        "initial_ratlines": int(res.get("initialRatlines", 0)),
        "saved": bool(res.get("saved", False)),
        "elapsed_sec": elapsed,
        "diagnostics": {
            "overlap_count": diag.overlap_count,
            "out_of_board_count": diag.out_of_board_count,
            "hole_violation_count": diag.hole_violation_count,
            "keepout_violation_count": diag.keepout_violation_count,
            "warnings": diag.warnings,
        },
        "apply_errors": list(res.get("applyErrors") or []),
        "placements": legalized.to_writeback_list(),
    }

    if out_dir is not None:
        out_root = Path(out_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        summary_path = out_root / "placement_summary.json"
        summary_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        payload["artifacts"] = {"placement_summary": str(summary_path).replace("\\", "/")}
    return payload


def run_silkscreen_only(
    *,
    project_path: str | Path,
    in_place: bool = False,
    clone_name: str | None = None,
    context_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    add_port_labels: bool = True,
    hide_crowded: bool = True,
    board_name: str | None = None,
    cloud_team: str | None = None,
    cloud_folder: str | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Run standalone 0-collision / 0-upside-down silkscreen legalizer on ANY board (plan-free, single-session)."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)

    guard_err = _check_mutation_target_policy(
        resolved, in_place=in_place, clone_name=clone_name, command_name="silkscreen"
    )
    if guard_err is not None:
        return guard_err

    profile = load_engineering_profile(profile_path)
    profile.silkscreen.enable_legalizer = True
    profile.silkscreen.add_port_function_labels = bool(add_port_labels)
    profile.silkscreen.hide_crowded_passive_designators = bool(hide_crowded)

    cached_ctx: BoardContext | None = (
        BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
        if context_path is not None
        else None
    )
    cli_version = active_cli.get_version()
    run_mode = active_cli.mode_query()

    def _apply_in_session(session_id: str, source_label: str | Path) -> tuple[BoardContext, dict[str, Any]]:
        eff_ctx = cached_ctx
        if eff_ctx is None:
            raw_parse = active_cli.invoke_file(
                session_id,
                PARSE_SCRIPT,
                args={"boardName": board_name, "skipSchematic": True},
                timeout_ms=90000,
            )
            eff_ctx = normalize_raw_board(
                raw_parse,
                project_path=source_label,
                cli_version=cli_version,
                run_mode=run_mode,
            )

        # Read live vias in this open session so Shapely planner avoids every existing via on the first try!
        live_vias_raw = active_cli.invoke_code(
            session_id,
            """
const vs = (await eda.pcb_PrimitiveVia.getAll()) || [];
return vs.map((v) => ({
  x: Number(v.getState_X ? v.getState_X() : 0) || 0,
  y: Number(v.getState_Y ? v.getState_Y() : 0) || 0,
  d: Number(v.getState_Diameter ? v.getState_Diameter() : 24) || 24,
}));
""",
            timeout_ms=30000,
        )
        live_vias_mm: list[tuple[float, float, float]] = [
            (mil_to_mm(float(v["x"])), mil_to_mm(float(v["y"])), mil_to_mm(float(v["d"])))
            for v in (live_vias_raw or [])
            if isinstance(v, dict)
        ]

        silk_plan = build_silkscreen_plan_from_live(
            eff_ctx,
            profile,
            live_vias_mm=live_vias_mm,
        )
        bx = eff_ctx.board.bbox_mm
        res_apply = active_cli.invoke_file(
            session_id,
            APPLY_SILKSCREEN_SCRIPT,
            args={
                "boardName": board_name or eff_ctx.project.board_name,
                "silkscreenPlan": silk_plan.to_eda_mil(),
                "boardBoundsMil": {
                    "minX": mm_to_mil(bx.min_x),
                    "maxX": mm_to_mil(bx.max_x),
                    "minY": mm_to_mil(bx.min_y),
                    "maxY": mm_to_mil(bx.max_y),
                },
            },
            timeout_ms=90000,
        )
        return eff_ctx, res_apply

    ref = parse_project_ref(resolved)
    target_cloud_uuid: str | None = None
    target_cloud_name: str | None = None

    if ref.kind == "cloud" and ref.cloud_uuid:
        if in_place:
            cm = active_cli.open_cloud_project(ref.cloud_uuid, headless=headless)
        else:
            assert clone_name is not None
            ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
            slug = f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}"
            cm = active_cli.open_cloud_project(
                None,
                headless=headless,
                clone_from_uuid=ref.cloud_uuid,
                friendly_name=clone_name,
                project_name=slug,
                team_hint=cloud_team,
                folder_uuid=cloud_folder,
            )
            target_cloud_name = clone_name
        with cm as cs:
            target_cloud_uuid = cs.project_uuid
            target_cloud_name = target_cloud_name or cs.friendly_name
            eff_ctx, res_apply = _apply_in_session(cs.session.session_id, f"cloud:{cs.project_uuid}")
        target_ref = f"cloud:{target_cloud_uuid}"
    elif ref.kind == "epro" and ref.path is not None:
        assert clone_name is not None
        ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
        slug = f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}"
        with active_cli.open_cloud_project(
            None,
            headless=headless,
            import_epro2_path=ref.path,
            friendly_name=clone_name,
            project_name=slug,
            team_hint=cloud_team,
            folder_uuid=cloud_folder,
        ) as cs:
            target_cloud_uuid = cs.project_uuid
            target_cloud_name = clone_name
            eff_ctx, res_apply = _apply_in_session(cs.session.session_id, f"cloud:{cs.project_uuid}")
        target_ref = f"cloud:{target_cloud_uuid}"
    else:
        src_dir, src_eprj3 = resolve_eprj3_entry(resolved)
        write_back_dir = src_dir if in_place else (Path(out_dir).resolve() / "silkscreen_project" if out_dir else src_dir)
        with active_cli.open_eprj3(
            src_eprj3,
            write_back_dir=write_back_dir,
            headless=headless,
            force_stage_copy=True,
        ) as staged:
            eff_ctx, res_apply = _apply_in_session(staged.session.session_id, src_eprj3)
        _, out_eprj3 = resolve_eprj3_entry(write_back_dir)
        target_ref = str(out_eprj3.resolve()).replace("\\", "/")

    elapsed = round(time.perf_counter() - t0, 3)
    payload: dict[str, Any] = {
        "ok": True,
        "exit_code": 0,
        "project_name": eff_ctx.project.name,
        "target_ref": target_ref,
        "cloud_project_uuid": target_cloud_uuid,
        "cloud_project_name": target_cloud_name,
        "saved": bool(res_apply.get("saved", False)),
        "elapsed_sec": elapsed,
        "silkscreen_stats": res_apply.get("silkscreenStats") or {},
    }
    if out_dir is not None:
        out_root = Path(out_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        rep_path = out_root / "silkscreen_report.json"
        rep_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        payload["artifacts"] = {"silkscreen_report": str(rep_path).replace("\\", "/")}
    return payload


def run_standalone_audit(
    *,
    project_path: str | Path,
    out_dir: str | Path,
    context_path: str | Path | None = None,
    plan_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    capture_screenshot: bool = True,
    board_name: str | None = None,
    fail_on_issues: bool = False,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Run strictly read-only fresh-session surgical hardware audit (zero clones, zero saves)."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)
    profile = load_engineering_profile(profile_path)

    cached_ctx = (
        BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
        if context_path is not None
        else None
    )
    opt_plan = (
        LayoutPlan.model_validate_json(Path(plan_path).read_text(encoding="utf-8-sig"))
        if plan_path is not None
        else None
    )

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    preview_path = (out_root / "preview.png") if capture_screenshot else None

    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    label = cached_ctx.project.name if cached_ctx else Path(str(resolved).replace("cloud:", "")).stem[:24]
    run_id = f"audit_{label}_{ts_tag}"

    evaluator = FreshSessionEvaluator(cli=active_cli)
    eff_ctx, eff_constraints, report = evaluator.audit_standalone(
        project_ref=resolved,
        run_id=run_id,
        context=cached_ctx,
        plan=opt_plan,
        profile=profile,
        screenshot_out_path=preview_path,
        board_name=board_name,
        headless=headless,
    )

    ctx_file = out_root / "board_context.json"
    rep_json = out_root / "audit_report.json"
    rep_md = out_root / "audit_report.md"
    rep_html = out_root / "audit_report.html"

    ctx_file.write_text(eff_ctx.model_dump_json(indent=2) + "\n", encoding="utf-8")
    rep_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    rep_md.write_text(render_eval_markdown(report), encoding="utf-8")
    rep_html.write_text(render_eval_html(report, preview_path=preview_path), encoding="utf-8")

    elapsed = round(time.perf_counter() - t0, 3)
    m = report.metrics
    eng = m.engineering_metrics
    exit_code = 3 if (fail_on_issues and not report.pass_status.overall_pass) else 0

    return {
        "ok": True,
        "exit_code": exit_code,
        "run_id": run_id,
        "project_name": eff_ctx.project.name,
        "verified_ref": report.verification_session.eprj3_path,
        "reopened_in_fresh_session": report.verification_session.reopened_in_fresh_session,
        "elapsed_sec": elapsed,
        "overall_pass": report.pass_status.overall_pass,
        "drc_state": report.verification_session.drc_state,
        "drc_error_count": m.drc_error_count,
        "unrouted_ratlines": m.unrouted_ratlines,
        "copper_layer_count": m.copper_layer_count,
        "total_trace_length_mm": m.total_trace_length_mm,
        "via_count": m.via_count,
        "diff_pairs_passed": eng.diff_pairs_passed if eng else 0,
        "diff_pairs_total": eng.diff_pairs_total if eng else 0,
        "diff_pair_max_skew_mm": m.diff_pair_max_skew_mm,
        "inner1_signal_line_count": eng.inner1_signal_line_count if eng else None,
        "silkscreen_collision_count": eng.silkscreen_collision_count if eng else 0,
        "silkscreen_upside_down_count": eng.silkscreen_upside_down_count if eng else 0,
        "actionable_fix_count": len(report.actionable_fixes),
        "actionable_fixes": [fx.model_dump(mode="json") for fx in report.actionable_fixes],
        "blocking_reasons": report.pass_status.blocking_reasons,
        "artifacts": {
            "board_context": str(ctx_file).replace("\\", "/"),
            "audit_report_json": str(rep_json).replace("\\", "/"),
            "audit_report_md": str(rep_md).replace("\\", "/"),
            "audit_report_html": str(rep_html).replace("\\", "/"),
            "preview_png": str(preview_path).replace("\\", "/") if (preview_path and preview_path.is_file()) else None,
        },
    }
