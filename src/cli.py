"""Atomic, CWD-independent CLI for zhibu-layout (`zhibu-layout doctor | profile | prepare | validate-plan | build`).

Designed for universal interoperability across AI coding/hardware Agents
(Codex, Claude Code, Antigravity, Cursor, WorkBuddy, Gemini CLI, Cline) as well
as human engineers and CI scripts.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from src.benchmark_csv import append_benchmark_csv
from src.bridge.lceda_cli import EdaCliError, LcedaCli, parse_version_tuple
from src.engine import LayoutEngineExecutor
from src.evaluator import FreshSessionEvaluator, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.paths import (
    get_datasheet_dir,
    get_default_profile_path,
    get_rules_path,
    get_zhibu_home,
)
from src.planner import validate_plan_semantics
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import EngineeringProfile, load_engineering_profile
from src.schemas.eval_report import ProviderName, RunTelemetry
from src.schemas.layout_constraints import LayoutConstraints
from src.schemas.layout_plan import LayoutPlan

ATOMIC_SUBCOMMANDS = frozenset({"doctor", "profile", "prepare", "validate-plan", "build"})
MIN_EDA_VERSION = (4, 1, 70)
VALID_PROVIDERS: tuple[str, ...] = get_args(ProviderName)
REQUIRED_MODULES = ("pydantic", "yaml", "shapely", "pypdf", "rich", "numpy")


def _normalize_provider(raw: str | None) -> ProviderName:
    val = (raw or "other").strip().lower()
    if val in VALID_PROVIDERS:
        return val  # type: ignore[return-value]
    return "other"


def _infer_provider_from_client(client: str, model: str) -> ProviderName:
    txt = f"{client} {model}".lower()
    if "claude" in txt or "anthropic" in txt or "sonnet" in txt or "opus" in txt:
        return "anthropic"
    if "gemini" in txt or "antigravity" in txt or "google" in txt:
        return "google"
    if "gpt" in txt or "codex" in txt or "openai" in txt or re.search(r"\bo[34]\b", txt):
        return "openai"
    if "deepseek" in txt:
        return "deepseek"
    if "kimi" in txt or "moonshot" in txt:
        return "kimi"
    if "glm" in txt or "zhipu" in txt:
        return "glm"
    if "qwen" in txt:
        return "qwen"
    if "minimax" in txt:
        return "minimax"
    return "other"


def run_doctor(*, cli: LcedaCli | None = None) -> dict[str, Any]:
    """Inspect Python dependencies, zhibu-layout asset paths, and JLCEDA/EasyEDA Pro CLI readiness."""
    errors: list[str] = []
    warnings: list[str] = []

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info < (3, 11):
        errors.append(f"Python >= 3.11 required (detected {py_ver}).")

    missing_mods = [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]
    if missing_mods:
        errors.append(f"Missing Python packages: {', '.join(missing_mods)}. Run `pip install -e .`.")

    zhibu_home = get_zhibu_home()
    profile_path = get_default_profile_path()
    rules_path = get_rules_path()
    datasheets_dir = get_datasheet_dir()
    if not profile_path.is_file():
        warnings.append(f"Default profile YAML not found at {profile_path}; built-in defaults will be used.")
    if not rules_path.is_file():
        warnings.append(f"L1 common rules not found at {rules_path}; set ZHIBU_HOME if installed outside repo.")

    active_cli = cli or LcedaCli()
    det = active_cli.detection

    eda_info: dict[str, Any] = {
        "found": det.found,
        "executable": det.executable,
        "distribution": det.distribution,
        "edition": det.edition,
        "product": det.product,
        "on_path": det.on_path,
        "source": det.source,
        "version": None,
        "bridge_connected": None,
        "bridge_version": None,
        "version_match": None,
        "run_mode": None,
    }

    if not det.found:
        errors.append(
            "Neither `lceda-pro` (JLCEDA Pro) nor `easyeda-pro` (EasyEDA Pro) v4.1.70+ was found. "
            "Install the desktop client or set LCEDA_PRO_BIN / EASYEDA_PRO_BIN."
        )
    else:
        try:
            ver_str = active_cli.get_version()
            eda_info["version"] = ver_str
            ver_tuple = parse_version_tuple(ver_str)
            if ver_tuple is None:
                warnings.append(f"Could not parse semantic version from '{ver_str}'.")
            elif ver_tuple < MIN_EDA_VERSION:
                errors.append(
                    f"Detected {det.distribution} {ver_str}, but CLI requires >= 4.1.70. Please upgrade the client."
                )
        except Exception as exc:
            errors.append(f"Failed to query EDA CLI version: {exc}")

        try:
            doc_val = active_cli.doctor()
            connected = bool(doc_val.get("connected"))
            version_match = doc_val.get("versionMatch")
            eda_info["bridge_connected"] = connected
            eda_info["bridge_version"] = doc_val.get("bridgeVersion")
            eda_info["version_match"] = version_match
            if connected and version_match is False:
                errors.append(
                    f"CLI version ({eda_info['version']}) does not match running editor bridge "
                    f"({doc_val.get('bridgeVersion')}). Restart the EDA desktop client."
                )
            elif not connected:
                warnings.append(
                    "EDA bridge is currently disconnected (cold-start: no GUI window open). "
                    "`prepare` and `build` will launch isolated headless sessions on demand."
                )
        except EdaCliError as exc:
            warnings.append(f"EDA `doctor` probe returned {exc.code}: {exc.message}")
        except Exception as exc:
            warnings.append(f"EDA `doctor` probe warning: {exc}")

        try:
            mode = active_cli.mode_query()
            eda_info["run_mode"] = mode
            if str(mode).upper() == "OFFLINE":
                warnings.append(
                    "EDA client is in OFFLINE mode: local `.eprj3` layout/routing works, "
                    "but online LCSC part queries are unavailable."
                )
        except Exception as exc:
            warnings.append(f"Could not read EDA run mode (`mode query`): {exc}")

    ready = len(errors) == 0
    return {
        "ready": ready,
        "exit_code": 0 if ready else 1,
        "python_version": py_ver,
        "zhibu_home": str(zhibu_home).replace("\\", "/"),
        "default_profile_path": str(profile_path).replace("\\", "/"),
        "rules_path": str(rules_path).replace("\\", "/"),
        "datasheets_dir": str(datasheets_dir).replace("\\", "/"),
        "eda": eda_info,
        "warnings": warnings,
        "errors": errors,
    }


def run_profile(*, init_dest: str | Path | None = None, profile_path: str | Path | None = None) -> dict[str, Any]:
    """Read default/specified engineering profile or copy an editable profile into a workspace."""
    src_path = Path(profile_path).resolve() if profile_path else get_default_profile_path()
    profile = load_engineering_profile(profile_path)

    written_path: str | None = None
    if init_dest is not None:
        dest = Path(init_dest).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src_path.is_file():
            if src_path.resolve() != dest:
                shutil.copy2(src_path, dest)
        else:
            dest.write_text(
                yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
                encoding="utf-8",
            )
        written_path = str(dest).replace("\\", "/")

    highlights = {
        "copper_thickness_oz": profile.electrical.copper_thickness_oz,
        "inner_copper_thickness_oz": profile.electrical.inner_copper_thickness_oz,
        "temp_rise_c": profile.electrical.temp_rise_c,
        "power_pad_connection": profile.electrical.power_pad_connection,
        "direct_connect_current_threshold_a": profile.electrical.direct_connect_current_threshold_a,
        "power_routing_order": profile.routing_and_vias.power_routing_order,
        "via_drill_diameter_mm": [profile.routing_and_vias.via_drill_mm, profile.routing_and_vias.via_diameter_mm],
        "enable_crystal_protection": profile.routing_and_vias.enable_crystal_protection,
        "screw_head_diameter_scale": profile.mechanical.screw_head_diameter_scale,
    }
    return {
        "ok": True,
        "profile_path": str(src_path).replace("\\", "/"),
        "written_path": written_path,
        "highlights": highlights,
        "profile": profile.model_dump(mode="json"),
    }


def render_prepare_summary(
    context: BoardContext,
    constraints: LayoutConstraints,
    profile: EngineeringProfile,
    out_dir: Path,
) -> tuple[str, dict[str, Any]]:
    """Build a compact Markdown + JSON summary so host Agents don't blow their context window."""
    bx = context.board.bbox_mm
    net_types = {n.name: n.net_type for n in context.nets}
    non_mounting = [c for c in context.components if c.category_hint != "MOUNTING"]

    power_nets = [n.name for n in context.nets if n.net_type == "POWER"]
    clock_nets = [n.name for n in context.nets if n.net_type == "CLOCK"]
    analog_nets = [n.name for n in context.nets if n.net_type == "ANALOG"]
    diff_pairs = [f"{dp.name} ({dp.pos_net}/{dp.neg_net})" for dp in context.design_rules.diff_pairs]

    required_constraints = [c for c in constraints.constraints if c.priority in {"P0", "P1"}]
    l3_constraints = [c for c in constraints.constraints if c.source_level == "L3_FALLBACK"]

    out_norm = str(out_dir.resolve()).replace("\\", "/")
    ctx_file = f"{out_norm}/board_context.json"
    cst_file = f"{out_norm}/layout_constraints.json"
    plan_file = f"{out_norm}/layout_plan_iter1.json"

    lines: list[str] = [
        f"# zhibu-layout Prepare Summary: `{context.project.name}`",
        "",
        "## 1. Board & Stackup Overview",
        f"- **Project**: `{context.project.project_path}` (Board: `{context.project.board_name}`)",
        f"- **Board Size**: `{bx.width:.2f} × {bx.height:.2f} mm` | **Copper Layers**: `{context.stackup.copper_layer_count}L` (`{', '.join(l.name for l in context.stackup.layers)}`)",
        f"- **Mounting Holes**: `{len(context.board.mounting_holes)}` | **Components (non-mounting)**: `{len(non_mounting)}` | **Nets**: `{len(context.nets)}`",
        f"- **Power Rails**: `{', '.join(power_nets) or 'None'}`",
        f"- **Diff Pairs**: `{', '.join(diff_pairs) or 'None'}`",
        f"- **Clock / Analog Nets**: Clock=`{', '.join(clock_nets) or 'None'}`, Analog=`{', '.join(analog_nets) or 'None'}`",
        f"- **Min Rules**: clearance=`{context.design_rules.min_clearance_mm} mm`, trace=`{context.design_rules.min_trace_width_mm} mm`, via=`{context.design_rules.min_via_drill_mm}/{context.design_rules.min_via_diameter_mm} mm`",
        "",
        "## 2. Active Engineering Profile Highlights (Confirm with Engineer)",
        f"- **Profile**: `{profile.profile_name}`",
        f"- **Copper / ΔT**: outer `{profile.electrical.copper_thickness_oz} oz` (inner `{profile.electrical.inner_copper_thickness_oz} oz`), ΔT=`{profile.electrical.temp_rise_c} °C`",
        f"- **Power Pad Connection**: `{profile.electrical.power_pad_connection}` (direct >= `{profile.electrical.direct_connect_current_threshold_a} A`, spoke=`{profile.electrical.thermal_spoke_width_mm} mm`)",
        f"- **Routing Order**: `{profile.routing_and_vias.power_routing_order}` (High-speed diff/clock ALWAYS routed & locked first in Stage 1)",
        f"- **Crystal & Vias**: crystal_protection=`{profile.routing_and_vias.enable_crystal_protection}`, via=`{profile.routing_and_vias.via_drill_mm}/{profile.routing_and_vias.via_diameter_mm} mm`, forbid_via_in_smd=`{profile.routing_and_vias.forbid_via_in_smd_pad}`",
        "",
        "## 3. Components (Must ALL Appear in `zones`, ZERO Coordinates Allowed)",
        "| Designator | Category | Mount | Size (mm) | Edge Cand | LCSC / Value | Key Non-GND Nets |",
        "| :--- | :--- | :---: | :---: | :---: | :--- | :--- |",
    ]

    # Compact table: show all components when <= 60; otherwise list ICs/connectors/crystals/caps first and summarize remaining passives
    display_comps = sorted(non_mounting, key=lambda c: c.designator)
    omitted_passives: list[str] = []
    if len(display_comps) > 60:
        priority_comps = [
            c for c in display_comps if c.category_hint not in {"PASSIVE", "LED_KEY", "OTHER"}
        ]
        other_comps = [c for c in display_comps if c.category_hint in {"PASSIVE", "LED_KEY", "OTHER"}]
        display_comps = priority_comps + other_comps[: max(0, 60 - len(priority_comps))]
        omitted_passives = [c.designator for c in other_comps[max(0, 60 - len(priority_comps)) :]]

    for c in display_comps:
        sig_nets = sorted({p.net for p in c.pins if p.net and net_types.get(p.net) != "GROUND"})
        net_preview = ", ".join(sig_nets[:5]) + ("..." if len(sig_nets) > 5 else "")
        part_txt = f"{c.lcsc_part or '-'} / {c.value or c.name}"
        if len(part_txt) > 28:
            part_txt = part_txt[:25] + "..."
        lines.append(
            f"| `{c.designator}` | {c.category_hint} | {c.mount_type} | "
            f"{c.body_size_mm.width:.1f}×{c.body_size_mm.height:.1f} | "
            f"{'YES' if c.is_edge_candidate else 'no'} | {part_txt} | `{net_preview}` |"
        )
    if omitted_passives:
        lines.append(
            f"\n> Additional {len(omitted_passives)} passives (see `{ctx_file}`): `{', '.join(omitted_passives)}`"
        )

    lines.extend(["", "## 4. L3_FALLBACK Notices (MUST Report to Engineer — Zero Fabrication)"])
    if constraints.fallback_notices or l3_constraints:
        for fn in constraints.fallback_notices:
            lines.append(
                f"- ⚠️ **`{fn.designator}`** (`{fn.lcsc_part or 'N/A'}` / `{fn.mpn or 'N/A'}`): {fn.reason}"
            )
        if not constraints.fallback_notices:
            for c in l3_constraints:
                lines.append(f"- ⚠️ **`{c.constraint_id}`** ({', '.join(c.targets.designators)}): {c.fallback_reason}")
    else:
        lines.append("- None (all key ICs hit L1/L2 traceable sources).")

    lines.extend(
        [
            "",
            f"## 5. Required P0/P1 Constraints ({len(required_constraints)} total — ALL Must Appear in `constraint_responses`)",
            "| ID | Priority | Source | Targets | Title |",
            "| :--- | :---: | :--- | :--- | :--- |",
        ]
    )
    for c in required_constraints:
        t_txt = ", ".join(c.targets.designators[:4] + c.targets.nets[:3]) or "-"
        lines.append(f"| `{c.constraint_id}` | {c.priority} | `{c.source_level}` | `{t_txt}` | {c.title} |")

    lines.extend(
        [
            "",
            "## 6. Next Commands",
            "1. Author zero-coordinate high-level plan JSON -> `" + plan_file + "`",
            "2. Validate (< 0.2s deterministic guardrails):",
            "```bash",
            f"zhibu-layout validate-plan --context \"{ctx_file}\" --constraints \"{cst_file}\" --plan \"{plan_file}\"",
            "```",
            "3. Build & independent fresh-session DRC verification:",
            "```bash",
            f"zhibu-layout build --project \"{context.project.project_path}\" --context \"{ctx_file}\" --constraints \"{cst_file}\" --plan \"{plan_file}\" --client <your-client> --model <your-model> --out-dir \"{out_norm}/iter_1\"",
            "```",
        ]
    )

    md_text = "\n".join(lines) + "\n"
    payload = {
        "project_name": context.project.name,
        "copper_layer_count": context.stackup.copper_layer_count,
        "board_size_mm": [round(bx.width, 3), round(bx.height, 3)],
        "component_count": len(non_mounting),
        "designators": [c.designator for c in sorted(non_mounting, key=lambda x: x.designator)],
        "edge_candidates": [c.designator for c in non_mounting if c.is_edge_candidate],
        "power_nets": power_nets,
        "diff_pairs": [dp.model_dump(mode="json") for dp in context.design_rules.diff_pairs],
        "clock_nets": clock_nets,
        "analog_nets": analog_nets,
        "constraint_counts": constraints.summary.by_source_level.model_dump(mode="json"),
        "needs_human_review_count": constraints.summary.needs_human_review_count,
        "l3_fallback_designators": [fn.designator for fn in constraints.fallback_notices],
        "required_constraint_ids": [c.constraint_id for c in required_constraints],
        "artifacts": {
            "board_context": ctx_file,
            "layout_constraints": cst_file,
            "prepare_summary_md": f"{out_norm}/prepare_summary.md",
            "prepare_summary_json": f"{out_norm}/prepare_summary.json",
        },
    }
    return md_text, payload


def run_prepare(
    *,
    project_path: str | Path,
    out_dir: str | Path,
    profile_path: str | Path | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Execute Module 1 (Parse) + Module 2 (3-tier Knowledge Funnel) and emit compact Agent summaries."""
    from src.parser import parse_eprj3_project

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    active_cli = cli or LcedaCli()
    profile = load_engineering_profile(profile_path)

    context = parse_eprj3_project(project_path, cli=active_cli, headless=headless)
    constraints = KnowledgeRetriever().retrieve(context)

    ctx_path = out_root / "board_context.json"
    cst_path = out_root / "layout_constraints.json"
    prof_snap = out_root / "engineering_profile_used.yaml"
    summary_md_path = out_root / "prepare_summary.md"
    summary_json_path = out_root / "prepare_summary.json"

    ctx_path.write_text(context.model_dump_json(indent=2) + "\n", encoding="utf-8")
    cst_path.write_text(constraints.model_dump_json(indent=2) + "\n", encoding="utf-8")
    prof_snap.write_text(
        yaml.safe_dump(profile.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    summary_md, summary_payload = render_prepare_summary(context, constraints, profile, out_root)
    summary_md_path.write_text(summary_md, encoding="utf-8")
    summary_json_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return summary_payload


def run_validate_plan(
    *,
    context_path: str | Path,
    constraints_path: str | Path,
    plan_path: str | Path,
) -> dict[str, Any]:
    """Sub-second deterministic Schema + semantic guardrail validator for externally authored LayoutPlans."""
    schema_errors: list[str] = []
    semantic_errors: list[str] = []

    try:
        context = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
    except Exception as exc:
        schema_errors.append(f"Failed to load board_context.json: {exc}")
        return {
            "ok": False,
            "exit_code": 2,
            "plan_path": str(Path(plan_path).resolve()).replace("\\", "/"),
            "schema_errors": schema_errors,
            "semantic_errors": semantic_errors,
        }

    try:
        constraints = LayoutConstraints.model_validate_json(Path(constraints_path).read_text(encoding="utf-8-sig"))
    except Exception as exc:
        schema_errors.append(f"Failed to load layout_constraints.json: {exc}")
        return {
            "ok": False,
            "exit_code": 2,
            "plan_path": str(Path(plan_path).resolve()).replace("\\", "/"),
            "schema_errors": schema_errors,
            "semantic_errors": semantic_errors,
        }

    try:
        raw_text = Path(plan_path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        schema_errors.append(f"Cannot read/decode plan file as UTF-8: {exc}")
        return {
            "ok": False,
            "exit_code": 2,
            "plan_path": str(plan_path).replace("\\", "/"),
            "schema_errors": schema_errors,
            "semantic_errors": semantic_errors,
        }

    try:
        raw_obj = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        schema_errors.append(f"Invalid JSON syntax at line {exc.lineno}, col {exc.colno}: {exc.msg}")
        return {
            "ok": False,
            "exit_code": 2,
            "plan_path": str(Path(plan_path).resolve()).replace("\\", "/"),
            "schema_errors": schema_errors,
            "semantic_errors": semantic_errors,
        }

    try:
        plan = LayoutPlan.model_validate(raw_obj)
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
            msg = err.get("msg", "validation error")
            schema_errors.append(f"[{loc}] {msg}")
        return {
            "ok": False,
            "exit_code": 2,
            "plan_path": str(Path(plan_path).resolve()).replace("\\", "/"),
            "schema_errors": schema_errors,
            "semantic_errors": semantic_errors,
        }

    semantic_errors = validate_plan_semantics(plan, context, constraints)
    ok = len(schema_errors) == 0 and len(semantic_errors) == 0
    return {
        "ok": ok,
        "exit_code": 0 if ok else 2,
        "plan_path": str(Path(plan_path).resolve()).replace("\\", "/"),
        "schema_errors": schema_errors,
        "semantic_errors": semantic_errors,
        "summary": {
            "iteration": plan.iteration,
            "placement_mode": plan.assembly_policy.placement_mode,
            "zones": len(plan.zones),
            "edge_locks": len(plan.edge_locks),
            "decoupling_pairings": len(plan.decoupling_pairings),
            "ordered_chains": len(plan.ordered_chains),
            "power_delivery_plan": len(plan.power_delivery_plan),
            "crystal_protections": len(plan.crystal_protections),
            "constraint_responses": len(plan.constraint_responses),
        },
    }


def run_build(
    *,
    project_path: str | Path,
    context_path: str | Path,
    constraints_path: str | Path,
    plan_path: str | Path,
    out_dir: str | Path,
    profile_path: str | Path | None = None,
    iteration: int | None = None,
    router_preference: Literal["builtin", "freerouting", "none"] = "builtin",
    route_timeout_sec: int = 90,
    client: str = "agent",
    provider: str | None = None,
    model: str = "host-agent",
    benchmark_csv: str | Path | None = None,
    fail_on_eval_fail: bool = False,
    headless: bool = True,
    keep_open: bool = False,
    watch_delay_ms: int = 350,
    save_to_eda_projects: bool = True,
    eda_project_name: str | None = None,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Validate plan, execute Module 4 deterministic build + Module 5 independent fresh-session DRC eval."""
    t_total = time.perf_counter()

    val_res = run_validate_plan(
        context_path=context_path,
        constraints_path=constraints_path,
        plan_path=plan_path,
    )
    if not val_res["ok"]:
        return {
            "ok": False,
            "stage": "validate-plan",
            "exit_code": 2,
            "schema_errors": val_res["schema_errors"],
            "semantic_errors": val_res["semantic_errors"],
        }

    context = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
    constraints = LayoutConstraints.model_validate_json(Path(constraints_path).read_text(encoding="utf-8-sig"))
    plan = LayoutPlan.model_validate_json(Path(plan_path).read_text(encoding="utf-8-sig"))
    profile = load_engineering_profile(profile_path)
    eff_iter = iteration if iteration is not None else plan.iteration

    eff_provider: ProviderName = (
        _normalize_provider(provider) if provider else _infer_provider_from_client(client, model)
    )

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    out_proj_dir = out_root / "output_project"

    # Snapshot the exact plan used for traceability (guard against identical source/dest path)
    plan_src = Path(plan_path).resolve()
    plan_snap = (out_root / "layout_plan.json").resolve()
    if plan_src != plan_snap:
        shutil.copy2(plan_src, plan_snap)

    active_cli = cli or LcedaCli()
    engine = LayoutEngineExecutor(cli=active_cli, profile=profile)
    evaluator = FreshSessionEvaluator(cli=active_cli)

    exec_res = engine.execute(
        project_path=project_path,
        context=context,
        plan=plan,
        output_project_dir=out_proj_dir,
        router_preference=router_preference,
        autoroute_timeout_sec=route_timeout_sec,
        headless=headless,
        keep_open=keep_open,
        watch_delay_ms=watch_delay_ms,
        save_to_eda_projects=save_to_eda_projects,
        eda_project_name=eda_project_name,
    )

    if exec_res.v2_stats:
        (out_root / "v2_engineering_trace.json").write_text(
            json.dumps(exec_res.v2_stats, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_id = f"{context.project.name}_{client}_{model}_i{eff_iter}_{ts_tag}"

    telemetry = RunTelemetry(
        client=client,
        provider=eff_provider,
        model=model,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        llm_latency_sec=0.0,
        engine_latency_sec=exec_res.engine_latency_sec,
        total_latency_sec=exec_res.engine_latency_sec,
        router_backend=exec_res.router_backend,
    )

    preview_path = out_root / "preview.png"
    # Always run independent fresh-session DRC verification in headless mode so visible --keep-open stays undisturbed!
    report = evaluator.evaluate(
        eprj3_path=exec_res.output_eprj3_file,
        run_id=run_id,
        iteration=eff_iter,
        context=context,
        constraints=constraints,
        plan=plan,
        telemetry=telemetry,
        initial_ratlines=exec_res.initial_ratlines,
        screenshot_out_path=preview_path,
        profile=profile,
        headless=True,
    )

    rep_json_path = out_root / "eval_report.json"
    rep_md_path = out_root / "eval_report.md"
    rep_json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    rep_md_path.write_text(render_eval_markdown(report), encoding="utf-8")

    total_wall_sec = round(time.perf_counter() - t_total, 3)
    m = report.metrics
    csv_target = Path(benchmark_csv).resolve() if benchmark_csv else (out_root / "benchmark_summary.csv")
    csv_row: dict[str, object] = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "project_name": context.project.name,
        "copper_layers": m.copper_layer_count,
        "planner_mode": "agent-skill",
        "client": client,
        "provider": eff_provider,
        "model": model,
        "iterations_run": eff_iter,
        "best_iter": eff_iter,
        "total_tokens": 0,
        "llm_latency_sec": 0.0,
        "engine_latency_sec": exec_res.engine_latency_sec,
        "total_latency_sec": total_wall_sec,
        "router_backend": exec_res.router_backend,
        "drc_errors": m.drc_error_count,
        "unrouted_ratlines": m.unrouted_ratlines,
        "unrouted_rate": m.unrouted_rate,
        "total_trace_length_mm": m.total_trace_length_mm,
        "via_count": m.via_count,
        "diff_pair_max_skew_mm": m.diff_pair_max_skew_mm if m.diff_pair_max_skew_mm is not None else "",
        "primary_side_smd_ratio": m.side_distribution.primary_side_smd_ratio,
        "avg_decoupling_distance_mm": m.avg_decoupling_distance_mm if m.avg_decoupling_distance_mm is not None else "",
        "constraint_compliance_rate": m.constraint_compliance_rate,
        "overall_pass": report.pass_status.overall_pass,
    }
    append_benchmark_csv(csv_target, csv_row)

    exit_code = 3 if (fail_on_eval_fail and not report.pass_status.overall_pass) else 0
    return {
        "ok": True,
        "exit_code": exit_code,
        "run_id": run_id,
        "iteration": eff_iter,
        "overall_pass": report.pass_status.overall_pass,
        "reopened_in_fresh_session": report.verification_session.reopened_in_fresh_session,
        "drc_state": report.verification_session.drc_state,
        "drc_error_count": m.drc_error_count,
        "unrouted_ratlines": m.unrouted_ratlines,
        "unrouted_rate": m.unrouted_rate,
        "total_trace_length_mm": m.total_trace_length_mm,
        "via_count": m.via_count,
        "diff_pair_max_skew_mm": m.diff_pair_max_skew_mm,
        "constraint_compliance_rate": m.constraint_compliance_rate,
        "engine_latency_sec": exec_res.engine_latency_sec,
        "total_latency_sec": total_wall_sec,
        "blocking_reasons": report.pass_status.blocking_reasons,
        "feedback_for_next_iter": report.feedback_for_next_iter,
        "warnings": exec_res.warnings,
        "artifacts": {
            "output_eprj3": str(exec_res.output_eprj3_file.resolve()).replace("\\", "/"),
            "eda_project_eprj3": (
                str(exec_res.eda_project_eprj3.resolve()).replace("\\", "/")
                if exec_res.eda_project_eprj3 is not None
                else None
            ),
            "eval_report_json": str(rep_json_path.resolve()).replace("\\", "/"),
            "eval_report_md": str(rep_md_path.resolve()).replace("\\", "/"),
            "preview_png": str(preview_path.resolve()).replace("\\", "/") if preview_path.is_file() else None,
            "benchmark_csv": str(csv_target.resolve()).replace("\\", "/"),
        },
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zhibu-layout",
        description="zhibu-layout atomic PCB layout & routing CLI for AI Agents and hardware engineers.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check Python deps, asset paths, and lceda-pro / easyeda-pro readiness")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_prof = sub.add_parser("profile", help="Inspect default engineering_profile.yaml or initialize an editable copy")
    p_prof.add_argument("--show", action="store_true", help="Show active profile summary (default action)")
    p_prof.add_argument("--init", default=None, help="Copy editable engineering_profile.yaml to this destination path")
    p_prof.add_argument("--profile", default=None, help="Read a specific engineering_profile.yaml instead of default")
    p_prof.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_prep = sub.add_parser("prepare", help="Parse .eprj3 + run 3-tier traceable knowledge funnel -> compact summary")
    p_prep.add_argument("--project", required=True, help="Input .eprj3 file or project folder")
    p_prep.add_argument("--out-dir", required=True, help="Output directory for context, constraints, and prepare_summary")
    p_prep.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_prep.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_prep.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_val = sub.add_parser("validate-plan", help="Sub-second zero-coordinate Schema & semantic guardrail validation")
    p_val.add_argument("--context", required=True, help="Path to board_context.json")
    p_val.add_argument("--constraints", required=True, help="Path to layout_constraints.json")
    p_val.add_argument("--plan", required=True, help="Path to candidate layout_plan.json")
    p_val.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_bld = sub.add_parser("build", help="Deterministic legalize + EDA writeback + route + pour + fresh-session DRC eval")
    p_bld.add_argument("--project", required=True, help="Input .eprj3 file or project folder")
    p_bld.add_argument("--context", required=True, help="Path to board_context.json")
    p_bld.add_argument("--constraints", required=True, help="Path to layout_constraints.json")
    p_bld.add_argument("--plan", required=True, help="Path to validated layout_plan.json")
    p_bld.add_argument("--out-dir", required=True, help="Output directory for build artifacts & eval_report")
    p_bld.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_bld.add_argument("--iteration", type=int, default=None, help="Iteration index (defaults to plan.iteration)")
    p_bld.add_argument("--router", choices=["builtin", "freerouting", "none"], default="builtin")
    p_bld.add_argument("--route-timeout", type=int, default=90, help="Autorouting timeout (sec)")
    p_bld.add_argument("--client", default="agent", help="Host AI client label (codex, claude-code, antigravity, cursor, workbuddy, cline)")
    p_bld.add_argument("--provider", default=None, help=f"Model provider ({', '.join(VALID_PROVIDERS)})")
    p_bld.add_argument("--model", default="host-agent", help="Host LLM model label for telemetry")
    p_bld.add_argument("--benchmark-csv", default=None, help="Optional benchmark_summary.csv path to append telemetry")
    p_bld.add_argument("--fail-on-eval-fail", action="store_true", help="Exit with code 3 if overall_pass is false")
    p_bld.add_argument("--visible", action="store_true", help="Show live JLCEDA Pro GUI window and animate layout/routing stages")
    p_bld.add_argument("--keep-open", action="store_true", help="With --visible, keep the finished PCB open in JLCEDA Pro for interactive inspection")
    p_bld.add_argument("--watch-delay-ms", type=int, default=350, help="Pause duration (ms) between visual beats in --visible watch mode (default: 350)")
    p_bld.add_argument(
        "--save-to-eda",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Persist a named review project directly in JLCEDA Pro APP_PROJECT_DIR (default: enabled; pass --no-save-to-eda to disable)",
    )
    p_bld.add_argument(
        "--eda-project-name",
        default=None,
        help="Optional project folder name under JLCEDA Pro APP_PROJECT_DIR (defaults to zhibu-<project_name>)",
    )
    p_bld.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    console = Console()

    if args.command == "doctor":
        res = run_doctor()
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            status = "[bold green]READY[/bold green]" if res["ready"] else "[bold red]NOT READY[/bold red]"
            console.print(f"zhibu-layout doctor: {status}")
            console.print(f"  Python: {res['python_version']} | Home: {res['zhibu_home']}")
            console.print(f"  Default Profile: {res['default_profile_path']}")
            eda = res["eda"]
            console.print(
                f"  EDA CLI: {eda['distribution'] or 'NOT FOUND'} {eda['version'] or ''} "
                f"({eda['edition'] or '-'}, mode={eda['run_mode'] or '-'}, bridge_connected={eda['bridge_connected']})"
            )
            for w in res["warnings"]:
                console.print(f"  [yellow]WARN:[/yellow] {w}")
            for e in res["errors"]:
                console.print(f"  [red]ERROR:[/red] {e}")
        return int(res["exit_code"])

    if args.command == "profile":
        res = run_profile(init_dest=args.init, profile_path=args.profile)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            console.print(f"[bold cyan]zhibu-layout profile[/bold cyan]: {res['profile_path']}")
            if res["written_path"]:
                console.print(f"[green]Initialized editable profile at:[/green] {res['written_path']}")
            for k, v in res["highlights"].items():
                console.print(f"  - {k}: {v}")
        return 0

    if args.command == "prepare":
        res = run_prepare(
            project_path=args.project,
            out_dir=args.out_dir,
            profile_path=args.profile,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            console.print(
                f"[bold green]Prepared '{res['project_name']}'[/bold green] "
                f"({res['copper_layer_count']}L, {res['board_size_mm'][0]}x{res['board_size_mm'][1]}mm, "
                f"{res['component_count']} comps, L3_review={res['needs_human_review_count']})"
            )
            console.print(f"  Summary MD:   {res['artifacts']['prepare_summary_md']}")
            console.print(f"  Context JSON: {res['artifacts']['board_context']}")
            console.print(f"  Constraints:  {res['artifacts']['layout_constraints']}")
        return 0

    if args.command == "validate-plan":
        res = run_validate_plan(
            context_path=args.context,
            constraints_path=args.constraints,
            plan_path=args.plan,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if res["ok"]:
                s = res["summary"]
                console.print(
                    f"[bold green]PASS validate-plan[/bold green]: iter={s['iteration']}, "
                    f"mode={s['placement_mode']}, zones={s['zones']}, edge_locks={s['edge_locks']}, "
                    f"decoupling={s['decoupling_pairings']}, responses={s['constraint_responses']}"
                )
            else:
                console.print("[bold red]FAIL validate-plan[/bold red]")
                idx = 1
                for e in res["schema_errors"]:
                    console.print(f"  {idx}. [Schema] {e}")
                    idx += 1
                for e in res["semantic_errors"]:
                    console.print(f"  {idx}. [Semantic] {e}")
                    idx += 1
        return int(res["exit_code"])

    if args.command == "build":
        res = run_build(
            project_path=args.project,
            context_path=args.context,
            constraints_path=args.constraints,
            plan_path=args.plan,
            out_dir=args.out_dir,
            profile_path=args.profile,
            iteration=args.iteration,
            router_preference=args.router,
            route_timeout_sec=args.route_timeout,
            client=args.client,
            provider=args.provider,
            model=args.model,
            benchmark_csv=args.benchmark_csv,
            fail_on_eval_fail=args.fail_on_eval_fail,
            headless=not args.visible,
            keep_open=args.keep_open,
            watch_delay_ms=args.watch_delay_ms,
            save_to_eda_projects=args.save_to_eda,
            eda_project_name=args.eda_project_name,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res.get("ok"):
                console.print("[bold red]FAIL build (blocked by validate-plan)[/bold red]")
                for e in res.get("schema_errors", []):
                    console.print(f"  [Schema] {e}")
                for e in res.get("semantic_errors", []):
                    console.print(f"  [Semantic] {e}")
            else:
                tbl = Table(title=f"zhibu-layout build ({res['run_id']})")
                tbl.add_column("Metric", style="cyan")
                tbl.add_column("Value", style="bold")
                tbl.add_row("Overall Pass", "PASS" if res["overall_pass"] else "NEEDS_ITERATION")
                tbl.add_row("Fresh-Session DRC", f"{res['drc_error_count']} ({res['drc_state']})")
                tbl.add_row("Unrouted Ratlines", f"{res['unrouted_ratlines']} ({res['unrouted_rate']*100:.2f}%)")
                tbl.add_row("Trace Length / Vias", f"{res['total_trace_length_mm']:.2f} mm / {res['via_count']} vias")
                if res["diff_pair_max_skew_mm"] is not None:
                    tbl.add_row("Diff Pair Max Skew", f"{res['diff_pair_max_skew_mm']:.3f} mm")
                tbl.add_row("Constraint Compliance", f"{res['constraint_compliance_rate']*100:.1f}%")
                tbl.add_row("Engine / Wall Latency", f"{res['engine_latency_sec']}s / {res['total_latency_sec']}s")
                tbl.add_row("Output .eprj3", str(res["artifacts"]["output_eprj3"]))
                if res["artifacts"].get("eda_project_eprj3"):
                    tbl.add_row("JLCEDA Project", str(res["artifacts"]["eda_project_eprj3"]))
                tbl.add_row("Preview PNG", str(res["artifacts"]["preview_png"]))
                tbl.add_row("Eval Report", str(res["artifacts"]["eval_report_md"]))
                console.print(tbl)
                for fb in res["feedback_for_next_iter"]:
                    console.print(f"  [yellow]Feedback:[/yellow] {fb}")
        return int(res["exit_code"])

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
