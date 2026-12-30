"""Atomic, CWD-independent CLI for zhibu-layout (`zhibu-layout doctor | profile | prepare | validate-plan | build`).

Designed for universal interoperability across AI coding/hardware Agents
(Codex, Claude Code, Antigravity, Cursor, WorkBuddy, Gemini CLI, Cline) as well
as human engineers and CI scripts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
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
from src.bridge.lceda_cli import (
    EdaCliError,
    LcedaCli,
    parse_project_ref,
    parse_version_tuple,
    sanitize_cloud_project_slug,
)
from src.engine import LayoutEngineExecutor
from src.engine.exoskeleton import (
    run_place_only,
    run_rules_spec,
    run_silkscreen_only,
    run_standalone_audit,
)
from src.engine.coupled_router import run_route_pairs_cli
from src.engine.native_route import run_native_route
from src.engine.pour_stitch import run_pour_stitch
from src.evaluator import FreshSessionEvaluator, render_eval_html, render_eval_markdown
from src.knowledge import KnowledgeRetriever
from src.paths import (
    get_bridge_script_path,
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

ATOMIC_SUBCOMMANDS = frozenset(
    {
        "doctor",
        "profile",
        "rules",
        "place",
        "route-pair",
        "route-native",
        "pour-stitch",
        "silkscreen",
        "audit",
        "prepare",
        "validate-plan",
        "build",
        "cloud",
        "export",
    }
)
EXPORT_MFG_SCRIPT = get_bridge_script_path("export_manufacturing.js")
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
            eda_info["cloud_ready"] = str(mode).upper() == "ONLINE"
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


def _resolve_active_project_alias(project_path: str | Path, cli: LcedaCli) -> str | Path:
    """Allow `--project active` to bind to the user's currently open JLCEDA Pro project (read-only)."""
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
    resolved_project = _resolve_active_project_alias(project_path, active_cli)
    profile = load_engineering_profile(profile_path)

    context = parse_eprj3_project(resolved_project, cli=active_cli, headless=headless)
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


def run_cloud_list(
    *,
    team_hint: str | None = None,
    limit: int = 50,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """List cloud teams and projects when JLCEDA Pro desktop client is in ONLINE mode."""
    active_cli = cli or LcedaCli()
    mode = str(active_cli.mode_query()).upper()
    if mode != "ONLINE":
        raise EdaCliError(
            f"JLCEDA Cloud listing requires ONLINE mode (current mode: '{mode}'). "
            "Switch JLCEDA Pro to 全在线模式 and sign in first.",
            code="CLOUD_REQUIRES_ONLINE_MODE",
        )
    with active_cli.session(None, headless=True) as sess:
        teams = active_cli.list_cloud_teams(session_id=sess.session_id)
        projects = active_cli.list_cloud_projects(
            team_hint=team_hint,
            limit=limit,
            session_id=sess.session_id,
        )
    return {
        "ok": True,
        "run_mode": mode,
        "teams": [{"uuid": t.uuid, "name": t.name, "identity": t.identity} for t in teams],
        "projects": [
            {
                "uuid": p.uuid,
                "ref": f"cloud:{p.uuid}",
                "friendly_name": p.friendly_name,
                "team_uuid": p.team_uuid,
                "folder_uuid": p.folder_uuid,
                "item_type": p.item_type,
            }
            for p in projects
        ],
    }


def run_cloud_import(
    *,
    source_path: str | Path,
    friendly_name: str | None = None,
    project_name: str | None = None,
    description: str = "",
    team_hint: str | None = None,
    folder_uuid: str | None = None,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Import a local `.epro2`/`.epro` or `.eprj3` project directly into JLCEDA Cloud."""
    active_cli = cli or LcedaCli()
    mode = str(active_cli.mode_query()).upper()
    if mode != "ONLINE":
        raise EdaCliError(
            f"JLCEDA Cloud import requires ONLINE mode (current mode: '{mode}'). "
            "Switch JLCEDA Pro to 全在线模式 and sign in first.",
            code="CLOUD_REQUIRES_ONLINE_MODE",
        )
    ref = parse_project_ref(source_path)
    if ref.kind == "cloud":
        raise EdaCliError("Input is already a JLCEDA Cloud project reference.", code="ALREADY_CLOUD_PROJECT")

    if ref.kind == "eprj3":
        raise EdaCliError(
            "Opening a local `.eprj3` folder via CLI in ONLINE mode silently downgrades JLCEDA Pro's bridge "
            "to HALF_OFFLINE before cloud import can run. Export the `.eprj3` to `.epro2` first (in JLCEDA Pro "
            "or HALF_OFFLINE mode), then run `zhibu-layout cloud import --file <board.epro2>`.",
            code="EPRJ3_IN_ONLINE_MODE",
        )
    if ref.kind != "epro" or ref.path is None:
        raise FileNotFoundError(f"Unsupported project source for cloud import: {source_path}")

    eff_friendly = friendly_name or ref.path.stem
    imported = active_cli.import_epro2_to_cloud(
        ref.path,
        friendly_name=eff_friendly,
        project_name=project_name,
        description=description or f"Imported by zhibu-layout from {ref.path.name}",
        team_hint=team_hint,
        folder_uuid=folder_uuid,
    )

    return {
        "ok": True,
        "run_mode": mode,
        "uuid": imported.uuid,
        "ref": f"cloud:{imported.uuid}",
        "friendly_name": imported.friendly_name,
        "team_uuid": imported.team_uuid,
        "folder_uuid": imported.folder_uuid,
    }


def run_cloud_active(*, cli: LcedaCli | None = None) -> dict[str, Any]:
    """Inspect the active project currently open in the user's running JLCEDA Pro window (read-only)."""
    active_cli = cli or LcedaCli()
    active = active_cli.get_active_user_project()
    if not active:
        return {
            "ok": False,
            "exit_code": 1,
            "active": None,
            "message": "No active project found in a running JLCEDA Pro user window.",
        }
    return {
        "ok": True,
        "exit_code": 0,
        "active": active,
        "suggested_prepare_cmd": f'zhibu-layout prepare --project "{active["ref"]}" --out-dir "./zhibu_work"',
    }


def run_export_manufacturing(
    *,
    project_path: str | Path,
    out_dir: str | Path,
    board_name: str | None = None,
    include_3d: bool = True,
    include_ibom: bool = True,
    include_pdf: bool = True,
    allow_drc_errors: bool = False,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """DRC=0-gated JLCPCB production package exporter (Gerber, BOM, CPL, 3D STEP, iBOM, PDF)."""
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_project_alias(project_path, active_cli)
    ref = parse_project_ref(resolved)
    mode = str(active_cli.mode_query() or "").upper()
    cli_version = active_cli.get_version()

    def _run_export_in_session(session_id: str, file_prefix: str) -> tuple[dict[str, Any], dict[str, bytes]]:
        raw_res = active_cli.invoke_file(
            session_id,
            EXPORT_MFG_SCRIPT,
            args={
                "action": "run",
                "boardName": board_name,
                "filePrefix": file_prefix,
                "allowDrcErrors": bool(allow_drc_errors),
                "include3d": bool(include_3d),
                "includeIbom": bool(include_ibom),
                "includePdf": bool(include_pdf),
            },
            timeout_ms=180000,
        )
        if not isinstance(raw_res, dict):
            raise RuntimeError(f"export_manufacturing.js returned unexpected payload: {type(raw_res)}")

        decoded_files: dict[str, bytes] = {}
        for key, payload in (raw_res.get("files") or {}).items():
            if not isinstance(payload, dict):
                continue
            if payload.get("chunked") and int(payload.get("totalChunks") or 0) > 0:
                parts: list[str] = []
                total_chunks = int(payload["totalChunks"])
                for idx in range(total_chunks):
                    ch = active_cli.invoke_file(
                        session_id,
                        EXPORT_MFG_SCRIPT,
                        args={"action": "read_chunk", "key": key, "chunkIndex": idx},
                        timeout_ms=60000,
                    )
                    if isinstance(ch, dict) and ch.get("chunk"):
                        parts.append(str(ch["chunk"]))
                full_b64 = "".join(parts)
                if full_b64:
                    decoded_files[key] = base64.b64decode(full_b64)
            elif payload.get("b64"):
                decoded_files[key] = base64.b64decode(payload["b64"])
        return raw_res, decoded_files

    if ref.kind == "cloud" and ref.cloud_uuid:
        if mode != "ONLINE":
            raise EdaCliError(
                f"Exporting cloud project '{resolved}' requires ONLINE mode (current mode: '{mode}').",
                code="CLOUD_REQUIRES_ONLINE_MODE",
            )
        prefix = sanitize_cloud_project_slug(ref.cloud_uuid[:12], default_prefix="zhibu")
        with active_cli.open_cloud_project(ref.cloud_uuid, headless=True) as cs:
            raw, decoded_files = _run_export_in_session(
                cs.session.session_id,
                sanitize_cloud_project_slug(cs.friendly_name or prefix),
            )
    elif ref.kind == "eprj3" and ref.path is not None:
        if mode == "ONLINE":
            raise EdaCliError(
                "JLCEDA Pro is in ONLINE mode. Opening a local `.eprj3` via CLI would downgrade the bridge "
                "to HALF_OFFLINE. Export directly from `cloud:<uuid>` instead.",
                code="EPRJ3_IN_ONLINE_MODE",
            )
        with active_cli.open_eprj3(ref.path, headless=True, force_stage_copy=True) as staged:
            raw, decoded_files = _run_export_in_session(
                staged.session.session_id,
                sanitize_cloud_project_slug(ref.path.stem),
            )
    else:
        raise EdaCliError(
            f"`zhibu-layout export` supports `cloud:<uuid>` or `.eprj3` projects, got: {project_path}",
            code="UNSUPPORTED_EXPORT_SOURCE",
        )

    drc = raw.get("drc") or {}
    drc_state = str(drc.get("state") or "notChecked")
    drc_count = 0 if drc_state == "passed" else int(drc.get("totalCount") or 0)
    unrouted = int(raw.get("unroutedRatlines") or 0)
    drc_gate_passed = drc_state == "passed" and drc_count == 0 and unrouted == 0

    if not drc_gate_passed and not allow_drc_errors:
        return {
            "ok": False,
            "exit_code": 3,
            "project": str(resolved),
            "project_name": raw.get("projectName"),
            "board_name": raw.get("boardName"),
            "drc_state": drc_state,
            "drc_error_count": drc_count,
            "unrouted_ratlines": unrouted,
            "message": (
                f"Manufacturing export BLOCKED by DRC=0 safety gate (drc_state={drc_state}, "
                f"drc_errors={drc_count}, unrouted_ratlines={unrouted}). Fix layout/routing first "
                "or pass `--allow-drc-errors` for draft inspection."
            ),
            "artifacts": {},
        }

    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    written: dict[str, str] = {}
    file_meta: dict[str, dict[str, Any]] = {}

    for key, payload in (raw.get("files") or {}).items():
        if not isinstance(payload, dict) or key not in decoded_files:
            continue
        fname = str(payload.get("fileName") or f"{key}.bin")
        safe_fname = re.sub(r'[<>:"/\\|?*]', "_", fname)
        raw_bytes = decoded_files[key]
        dest = out_root / safe_fname
        dest.write_bytes(raw_bytes)
        written[key] = str(dest).replace("\\", "/")
        file_meta[key] = {
            "path": written[key],
            "size_bytes": len(raw_bytes),
            "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        }
        # JLCEDA Pro BOM CSV is UTF-16LE tab-delimited; also emit a clean UTF-8 CSV copy for tools/Excel/Git
        if key == "bom" and safe_fname.lower().endswith(".csv"):
            try:
                decoded = raw_bytes.decode("utf-16")
                utf8_dest = out_root / (dest.stem + "_utf8.csv")
                utf8_dest.write_text(decoded, encoding="utf-8")
                written["bom_utf8"] = str(utf8_dest).replace("\\", "/")
                file_meta["bom_utf8"] = {
                    "path": written["bom_utf8"],
                    "size_bytes": utf8_dest.stat().st_size,
                    "sha256": hashlib.sha256(utf8_dest.read_bytes()).hexdigest(),
                }
            except UnicodeDecodeError:
                pass

    manifest = {
        "schema_version": "1.0",
        "exported_at_utc": datetime.now(timezone.utc).isoformat(),
        "cli_version": cli_version,
        "source_project": str(resolved),
        "project_name": raw.get("projectName"),
        "board_name": raw.get("boardName"),
        "drc_gate_passed": drc_gate_passed,
        "drc_state": drc_state,
        "drc_error_count": drc_count,
        "unrouted_ratlines": unrouted,
        "allow_drc_errors": allow_drc_errors,
        "files": file_meta,
        "order_urls": raw.get("orderUrls") or {},
        "warnings": raw.get("errors") or [],
    }
    manifest_path = out_root / "mfg_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    written["manifest"] = str(manifest_path).replace("\\", "/")

    return {
        "ok": True,
        "exit_code": 0,
        "project": str(resolved),
        "project_name": raw.get("projectName"),
        "board_name": raw.get("boardName"),
        "drc_state": drc_state,
        "drc_error_count": drc_count,
        "unrouted_ratlines": unrouted,
        "order_urls": raw.get("orderUrls") or {},
        "warnings": raw.get("errors") or [],
        "artifacts": written,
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
    router_preference: Literal["builtin", "none"] = "builtin",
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
    save_target: Literal["auto", "cloud", "local"] = "auto",
    cloud_team: str | None = None,
    cloud_folder: str | None = None,
    cloud_in_place: bool = False,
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
    resolved_project = _resolve_active_project_alias(project_path, active_cli)
    engine = LayoutEngineExecutor(cli=active_cli, profile=profile)
    evaluator = FreshSessionEvaluator(cli=active_cli)

    exec_res = engine.execute(
        project_path=resolved_project,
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
        save_target=save_target,
        cloud_team=cloud_team,
        cloud_folder_uuid=cloud_folder,
        cloud_in_place=cloud_in_place,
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
    eval_target_eprj3 = (
        exec_res.output_eprj3_file
        if exec_res.output_eprj3_file is not None
        else (f"cloud:{exec_res.cloud_project_uuid}" if exec_res.cloud_project_uuid else None)
    )
    report = evaluator.evaluate(
        eprj3_path=eval_target_eprj3,
        cloud_project_uuid=exec_res.cloud_project_uuid,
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
    rep_html_path = out_root / "eval_report.html"
    rep_json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    rep_md_path.write_text(render_eval_markdown(report), encoding="utf-8")
    rep_html_path.write_text(
        render_eval_html(report, v2_stats=exec_res.v2_stats, preview_path=preview_path),
        encoding="utf-8",
    )

    # Cloud lock-safe --keep-open: reopen the verified Cloud board visibly AFTER fresh-session DRC eval!
    if exec_res.cloud_project_uuid and keep_open and not headless:
        try:
            reopened_sess = active_cli.reopen_cloud_project_visible(
                exec_res.cloud_project_uuid,
                board_name=context.project.board_name,
            )
            if isinstance(exec_res.v2_stats.get("liveWatch"), dict):
                exec_res.v2_stats["liveWatch"]["liveSessionId"] = reopened_sess.session_id
        except Exception as exc:
            exec_res.warnings.append(f"Visible cloud reopen warning: {exc}")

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
            "output_eprj3": (
                str(exec_res.output_eprj3_file.resolve()).replace("\\", "/")
                if exec_res.output_eprj3_file is not None
                else None
            ),
            "output_epro2": (
                str(exec_res.output_epro2_file.resolve()).replace("\\", "/")
                if exec_res.output_epro2_file is not None
                else None
            ),
            "eda_project_eprj3": (
                str(exec_res.eda_project_eprj3.resolve()).replace("\\", "/")
                if exec_res.eda_project_eprj3 is not None
                else None
            ),
            "cloud_project_uuid": exec_res.cloud_project_uuid,
            "cloud_project_name": exec_res.cloud_project_name,
            "cloud_project_ref": f"cloud:{exec_res.cloud_project_uuid}" if exec_res.cloud_project_uuid else None,
            "eval_report_json": str(rep_json_path.resolve()).replace("\\", "/"),
            "eval_report_md": str(rep_md_path.resolve()).replace("\\", "/"),
            "eval_report_html": str(rep_html_path.resolve()).replace("\\", "/"),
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

    p_rules = sub.add_parser(
        "rules",
        help="Read-only hardware engineering parameter book (stackup impedance, IPC-2152 power, cap order, L3 fallback)",
    )
    p_rules.add_argument("--project", default=None, help="Input `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_rules.add_argument("--context", default=None, help="Cached board_context.json (pure offline recompute < 0.5s)")
    p_rules.add_argument("--out-dir", required=True, help="Output directory for engineering_rules.md/.json & board_context.json")
    p_rules.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_rules.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_rules.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_rules.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_place = sub.add_parser(
        "place",
        help="Deterministic 0-collision placement only (no routing/pours/locks; hands control back to AI + easyeda-cli)",
    )
    p_place.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_place.add_argument("--in-place", action="store_true", help="Modify this project directly in place (zero clones)")
    p_place.add_argument("--clone-name", default=None, help="Create one named working copy in JLCEDA Cloud before placing")
    p_place.add_argument("--plan", default=None, help="Optional zero-coordinate layout_plan.json (omit for auto baseline)")
    p_place.add_argument("--context", default=None, help="Optional cached board_context.json")
    p_place.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_place.add_argument("--out-dir", default=None, help="Optional directory to save placement_summary.json (and local copy)")
    p_place.add_argument("--clear-routing", action="store_true", help="Confirm clearing existing traces/pours on a routed board")
    p_place.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_place.add_argument("--cloud-team", default=None, help="Optional JLCEDA Cloud team name or UUID")
    p_place.add_argument("--cloud-folder", default=None, help="Optional JLCEDA Cloud folder UUID")
    p_place.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_place.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_silk = sub.add_parser(
        "silkscreen",
        help="Standalone 0-collision / 0-upside-down silkscreen cleanup on ANY routed PCB (never touches traces/vias/parts)",
    )
    p_silk.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_silk.add_argument("--in-place", action="store_true", help="Update silkscreen in place on this project (zero clones)")
    p_silk.add_argument("--clone-name", default=None, help="Create one named working copy in JLCEDA Cloud before cleaning silkscreen")
    p_silk.add_argument("--context", default=None, help="Optional cached board_context.json")
    p_silk.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_silk.add_argument("--out-dir", default=None, help="Optional directory to save silkscreen_report.json")
    p_silk.add_argument("--no-port-labels", action="store_false", dest="add_port_labels", default=True, help="Disable auto USB/Type-C port silkscreen labels")
    p_silk.add_argument("--no-hide-crowded", action="store_false", dest="hide_crowded", default=True, help="Keep all tiny dense-board passive designators visible")
    p_silk.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_silk.add_argument("--cloud-team", default=None, help="Optional JLCEDA Cloud team name or UUID")
    p_silk.add_argument("--cloud-folder", default=None, help="Optional JLCEDA Cloud folder UUID")
    p_silk.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_silk.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_aud = sub.add_parser(
        "audit",
        help="Strictly read-only fresh-session hardware audit + surgical coordinate-precise fix list + preview.png",
    )
    p_aud.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, or `.eprj3` (read-only, never clones)")
    p_aud.add_argument("--out-dir", required=True, help="Output directory for audit_report.md/.json/.html & preview.png")
    p_aud.add_argument("--context", default=None, help="Optional cached board_context.json to skip parse probe")
    p_aud.add_argument("--plan", default=None, help="Optional layout_plan.json if auditing against a formal plan")
    p_aud.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_aud.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_aud.add_argument("--no-screenshot", action="store_false", dest="capture_screenshot", default=True, help="Skip preview.png capture")
    p_aud.add_argument("--fail-on-issues", action="store_true", help="Exit with code 3 when overall_pass is false")
    p_aud.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_aud.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_rn = sub.add_parser(
        "route-native",
        help="Safe wrapper around JLCEDA Pro ULTRA_FAST router (protects INNER_1=15 via use:'none', configurable viaCost/powerLayers)",
    )
    p_rn.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_rn.add_argument("--in-place", action="store_true", help="Route remaining nets in place on this working board")
    p_rn.add_argument("--clone-name", default=None, help="Clone into one named cloud copy before routing")
    p_rn.add_argument("--context", default=None, help="Optional cached board_context.json")
    p_rn.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_rn.add_argument("--out-dir", default=None, help="Optional directory to save route_native_report.json")
    p_rn.add_argument("--layers", default=None, help="Comma-separated allowed copper layer IDs (e.g. 1,16,2)")
    p_rn.add_argument("--power-layers", default=None, help="Comma-separated power layer IDs (default: 1,2 outer 1oz)")
    p_rn.add_argument("--allow-inner1", action="store_false", dest="protect_inner1", default=True, help="Allow routing on INNER_1 (not recommended on 4L+)")
    p_rn.add_argument("--skip-nets", default="", help="Comma-separated extra nets to skip/lock")
    p_rn.add_argument("--no-skip-diff-pairs", action="store_false", dest="skip_diff_pairs", default=True, help="Do not auto-skip differential pairs")
    p_rn.add_argument("--signal-width-mil", type=float, default=5.5, help="Default signal trace width in mil")
    p_rn.add_argument("--signal-via-cost", type=int, default=38, help="Via cost for low-speed signals (higher => fewer vias)")
    p_rn.add_argument("--power-via-cost", type=int, default=26, help="Via cost for power nets")
    p_rn.add_argument("--rounds", type=int, default=4, help="ULTRA_FAST routing rounds")
    p_rn.add_argument("--timeout-sec", type=int, default=180, help="Auto-route timeout in seconds")
    p_rn.add_argument("--dry-run", action="store_true", help="Emit exact engineConfig JSON without running EDA")
    p_rn.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_rn.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_rn.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_ps = sub.add_parser(
        "pour-stitch",
        help="Deterministic EPAD 3x3 + TVS GND vias, decoupling GND vias, 1oz BOTTOM power pours & 4L GND pours with DRC rollback",
    )
    p_ps.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_ps.add_argument("--in-place", action="store_true", help="Modify this working board directly in place")
    p_ps.add_argument("--clone-name", default=None, help="Optional clone name (policy guard)")
    p_ps.add_argument("--context", default=None, help="Optional cached board_context.json")
    p_ps.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_ps.add_argument("--npth-json", default=None, help="Optional JSON list of [x_mil, y_mil, r_mil] embedded NPTH keepouts")
    p_ps.add_argument("--power-pour-nets", default="", help="Optional comma-separated nets for priority-0 1oz BOTTOM pours")
    p_ps.add_argument("--no-epad-tvs", action="store_false", dest="add_epad_tvs", default=True, help="Skip EPAD/TVS GND via placement")
    p_ps.add_argument("--no-stitch-grid", action="store_false", dest="add_stitch_grid", default=True, help="Skip perimeter/grid GND stitching vias")
    p_ps.add_argument("--out-dir", default=None, help="Optional directory to save pour_stitch_report.json")
    p_ps.add_argument("--board-name", default=None, help="Optional board name for multi-board projects")
    p_ps.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_ps.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_rp = sub.add_parser(
        "route-pair",
        help="Strict coupled twin-rail diff-pair router (zero silent single-ended fallback by default)",
    )
    p_rp.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `active`, `.epro2`, or `.eprj3`")
    p_rp.add_argument("--edges-json", required=True, help="JSON file describing caller-ordered edges/bridges")
    p_rp.add_argument("--in-place", action="store_true", help="Commit routed pairs directly onto this working board")
    p_rp.add_argument("--clone-name", default=None, help="Optional clone name (policy guard)")
    p_rp.add_argument("--context", default=None, help="Optional cached board_context.json")
    p_rp.add_argument("--npth-json", default=None, help="Optional JSON list of [x_mil, y_mil, r_mil] embedded NPTH keepouts")
    p_rp.add_argument("--out-dir", default=None, help="Optional directory to save route_pair_report.json")
    p_rp.add_argument("--width-mil", type=float, default=5.0, help="Differential trace width in mil")
    p_rp.add_argument("--gap-mil", type=float, default=5.0, help="Differential edge-to-edge gap in mil")
    p_rp.add_argument("--layers", default="1,2", help="Allowed copper layer IDs (default: 1,2 — never INNER_1)")
    p_rp.add_argument("--allow-fallback", action="store_false", dest="strict", default=True, help="Explicitly opt into single-ended A* fallback when coupled corridor is blocked")
    p_rp.add_argument("--no-crossover-via", action="store_false", dest="allow_crossover_via", default=True, help="Disallow 2-via polarity-swap underpass when P/N flip sides")
    p_rp.add_argument("--tune-skew-mm", type=float, default=None, help="[DISABLED] Pending live primitive deletion; returns error to prevent overlapping double tracks")
    p_rp.add_argument("--visible", action="store_true", help="Show EDA window instead of headless mode")
    p_rp.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_prep = sub.add_parser("prepare", help="Parse .eprj3 / .epro2 / cloud:<uuid> + run 3-tier knowledge funnel -> compact summary")
    p_prep.add_argument("--project", required=True, help="Input .eprj3 path, .epro2 file, or cloud:<uuid>")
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
    p_bld.add_argument("--project", required=True, help="Input .eprj3 path, .epro2 file, or cloud:<uuid>")
    p_bld.add_argument("--context", required=True, help="Path to board_context.json")
    p_bld.add_argument("--constraints", required=True, help="Path to layout_constraints.json")
    p_bld.add_argument("--plan", required=True, help="Path to validated layout_plan.json")
    p_bld.add_argument("--out-dir", required=True, help="Output directory for build artifacts & eval_report")
    p_bld.add_argument("--profile", default=None, help="Optional custom engineering_profile.yaml")
    p_bld.add_argument("--iteration", type=int, default=None, help="Iteration index (defaults to plan.iteration)")
    p_bld.add_argument("--router", choices=["builtin", "none"], default="builtin")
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
        help="Optional project name (cloud friendlyName in ONLINE mode, or folder name under APP_PROJECT_DIR in local mode)",
    )
    p_bld.add_argument(
        "--save-target",
        choices=["auto", "cloud", "local"],
        default="auto",
        help="Where to build & persist the review project: auto (JLCEDA Cloud when ONLINE, local APP_PROJECT_DIR otherwise), cloud, or local",
    )
    p_bld.add_argument(
        "--cloud-team",
        default=None,
        help="Optional JLCEDA Cloud team name or UUID (defaults to Personal)",
    )
    p_bld.add_argument(
        "--cloud-folder",
        default=None,
        help="Optional JLCEDA Cloud folder UUID (defaults to team root)",
    )
    p_bld.add_argument(
        "--in-place",
        action="store_true",
        help="With `cloud:<uuid>` input, modify that cloud project in place instead of cloning a new review project",
    )
    p_bld.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_cld = sub.add_parser("cloud", help="List or import projects in JLCEDA Cloud (requires ONLINE mode)")
    cld_sub = p_cld.add_subparsers(dest="cloud_action", required=True)
    p_cl_list = cld_sub.add_parser("list", help="List JLCEDA Cloud teams and projects (returns cloud:<uuid> refs)")
    p_cl_list.add_argument("--team", default=None, help="Filter by cloud team name or UUID (defaults to Personal)")
    p_cl_list.add_argument("--limit", type=int, default=50, help="Max projects to list (default: 50)")
    p_cl_list.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_cl_imp = cld_sub.add_parser("import", help="Import a local .epro2/.epro or .eprj3 project into JLCEDA Cloud")
    p_cl_imp.add_argument("--file", required=True, help="Local .epro2/.epro archive or .eprj3 project folder/manifest")
    p_cl_imp.add_argument("--name", default=None, help="Friendly project name in JLCEDA Cloud")
    p_cl_imp.add_argument("--project-slug", default=None, help="Optional ASCII project slug [a-zA-Z0-9-]")
    p_cl_imp.add_argument("--description", default="", help="Optional project description")
    p_cl_imp.add_argument("--team", default=None, help="Target cloud team name or UUID (defaults to Personal)")
    p_cl_imp.add_argument("--folder", default=None, help="Target cloud folder UUID")
    p_cl_imp.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_cl_act = cld_sub.add_parser("active", help="Inspect the active project currently open in JLCEDA Pro user window (read-only)")
    p_cl_act.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

    p_exp = sub.add_parser("export", help="DRC=0-gated JLCPCB production package export (Gerber, BOM, CPL, 3D STEP, iBOM, PDF)")
    p_exp.add_argument("--project", required=True, help="Target `cloud:<uuid>`, `.eprj3` path, or `active`")
    p_exp.add_argument("--out-dir", required=True, help="Output directory for Gerber/BOM/CPL/STEP/iBOM/PDF package")
    p_exp.add_argument("--board-name", default=None, help="Optional board name if project has multiple boards")
    p_exp.add_argument("--no-3d", action="store_false", dest="include_3d", default=True, help="Skip 3D STEP model export")
    p_exp.add_argument("--no-ibom", action="store_false", dest="include_ibom", default=True, help="Skip interactive HTML BOM export")
    p_exp.add_argument("--no-pdf", action="store_false", dest="include_pdf", default=True, help="Skip assembly PDF export")
    p_exp.add_argument("--allow-drc-errors", action="store_true", help="Bypass DRC=0 safety gate for draft inspection")
    p_exp.add_argument("--json", action="store_true", dest="as_json", help="Emit pure JSON output")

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

    if args.command == "rules":
        res = run_rules_spec(
            out_dir=args.out_dir,
            project_path=args.project,
            context_path=args.context,
            profile_path=args.profile,
            board_name=args.board_name,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            console.print(
                f"[bold green]zhibu-layout rules[/bold green] '{res['project_name']}' "
                f"({res['copper_layer_count']}L, {res['board_size_mm'][0]}x{res['board_size_mm'][1]}mm, "
                f"{res['component_count']} comps, {len(res['diff_pairs'])} diff pairs, "
                f"{len(res['power_rails'])} power rails, L3={len(res['l3_fallback_notices'])}) in {res['elapsed_sec']}s"
            )
            console.print(f"  Rules Book MD: {res['artifacts']['engineering_rules_md']}")
            console.print(f"  Rules JSON:    {res['artifacts']['engineering_rules_json']}")
            console.print(f"  Context Cache: {res['artifacts']['board_context']}")
        return int(res["exit_code"])

    if args.command == "place":
        res = run_place_only(
            project_path=args.project,
            in_place=args.in_place,
            clone_name=args.clone_name,
            plan_path=args.plan,
            context_path=args.context,
            profile_path=args.profile,
            out_dir=args.out_dir,
            clear_routing=args.clear_routing,
            board_name=args.board_name,
            cloud_team=args.cloud_team,
            cloud_folder=args.cloud_folder,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res.get("ok"):
                console.print(f"[bold red]FAIL place[/bold red]: {res.get('error')}")
            else:
                d = res["diagnostics"]
                console.print(
                    f"[bold green]zhibu-layout place[/bold green] -> {res['target_ref']} "
                    f"(moved={res['modified_count']}, overlaps={d['overlap_count']}, "
                    f"out_of_board={d['out_of_board_count']}, holes={d['hole_violation_count']}, "
                    f"saved={res['saved']}) in {res['elapsed_sec']}s"
                )
        return int(res["exit_code"])

    if args.command == "silkscreen":
        res = run_silkscreen_only(
            project_path=args.project,
            in_place=args.in_place,
            clone_name=args.clone_name,
            context_path=args.context,
            profile_path=args.profile,
            out_dir=args.out_dir,
            add_port_labels=args.add_port_labels,
            hide_crowded=args.hide_crowded,
            board_name=args.board_name,
            cloud_team=args.cloud_team,
            cloud_folder=args.cloud_folder,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res.get("ok"):
                console.print(f"[bold red]FAIL silkscreen[/bold red]: {res.get('error')}")
            else:
                st = res["silkscreen_stats"]
                console.print(
                    f"[bold green]zhibu-layout silkscreen[/bold green] -> {res['target_ref']} "
                    f"(updated={st.get('designatorsUpdated', 0)}, hidden_crowded={st.get('designatorsHiddenCrowded', 0)}, "
                    f"user_nudged={st.get('userStringsNudged', 0)}, unresolved={st.get('designatorsUnresolvedCollision', 0)}, "
                    f"saved={res['saved']}) in {res['elapsed_sec']}s"
                )
        return int(res["exit_code"])

    if args.command == "audit":
        res = run_standalone_audit(
            project_path=args.project,
            out_dir=args.out_dir,
            context_path=args.context,
            plan_path=args.plan,
            profile_path=args.profile,
            capture_screenshot=args.capture_screenshot,
            board_name=args.board_name,
            fail_on_issues=args.fail_on_issues,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            tbl = Table(title=f"zhibu-layout audit ({res['project_name']})")
            tbl.add_column("Metric", style="cyan")
            tbl.add_column("Value", style="bold")
            tbl.add_row("Overall Pass", "PASS" if res["overall_pass"] else "NEEDS_FIX")
            tbl.add_row("Fresh-Session DRC", f"{res['drc_error_count']} ({res['drc_state']})")
            tbl.add_row("Unrouted Ratlines", str(res["unrouted_ratlines"]))
            tbl.add_row("Copper / Length / Vias", f"{res['copper_layer_count']}L / {res['total_trace_length_mm']:.1f} mm / {res['via_count']} vias")
            if res["diff_pairs_total"] > 0:
                tbl.add_row("Diff Pairs Passed", f"{res['diff_pairs_passed']} / {res['diff_pairs_total']} (max skew {res['diff_pair_max_skew_mm']} mm)")
            if res["inner1_signal_line_count"] is not None:
                tbl.add_row("INNER_1 Non-GND Lines", str(res["inner1_signal_line_count"]))
            tbl.add_row("Silkscreen Collisions / Upside", f"{res['silkscreen_collision_count']} / {res['silkscreen_upside_down_count']}")
            tbl.add_row("Actionable Fixes", str(res["actionable_fix_count"]))
            tbl.add_row("Wall Latency", f"{res['elapsed_sec']}s")
            tbl.add_row("Audit Report MD", str(res["artifacts"]["audit_report_md"]))
            tbl.add_row("Audit Report HTML", str(res["artifacts"]["audit_report_html"]))
            if res["artifacts"].get("preview_png"):
                tbl.add_row("Preview PNG", str(res["artifacts"]["preview_png"]))
            console.print(tbl)
            for fx in res["actionable_fixes"][:10]:
                console.print(f"  [yellow][{fx['fix_id']}][{fx['severity']}][{fx['category']}][/yellow] {fx['root_cause']} -> {fx['suggested_action']}")
        return int(res["exit_code"])

    if args.command == "route-native":
        res = run_native_route(
            project_path=args.project,
            in_place=args.in_place,
            clone_name=args.clone_name,
            context_path=args.context,
            profile_path=args.profile,
            out_dir=args.out_dir,
            allowed_layers=[int(x) for x in args.layers.split(",") if x.strip()] if args.layers else None,
            power_layers=[int(x) for x in args.power_layers.split(",") if x.strip()] if args.power_layers else None,
            protect_inner1=args.protect_inner1,
            skip_nets=[x.strip() for x in args.skip_nets.split(",") if x.strip()],
            skip_diff_pairs=args.skip_diff_pairs,
            signal_width_mil=args.signal_width_mil,
            signal_via_cost=args.signal_via_cost,
            power_via_cost=args.power_via_cost,
            rounds=args.rounds,
            timeout_sec=args.timeout_sec,
            dry_run=args.dry_run,
            board_name=args.board_name,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif not res.get("ok"):
            console.print(f"[bold red]FAIL route-native[/bold red]: {res.get('error') or res.get('job_state')}")
        elif res.get("dry_run"):
            console.print(f"[bold cyan]route-native dry-run OK[/bold cyan] (layers={res['props']['engineConfig']['layers']})")
        else:
            sm = res.get("summary") or {}
            console.print(
                f"[bold green]zhibu-layout route-native[/bold green] -> {res['target_ref']} "
                f"(state={res.get('job_state')}, lines={sm.get('lines')}, INNER_1={sm.get('inner1NonGnd')}, "
                f"vias={sm.get('vias')}, ratlines={sm.get('ratlineTotal')}, drc={sm.get('nonNoConnDrc')}) in {res.get('elapsed_sec')}s"
            )
        return int(res["exit_code"])

    if args.command == "pour-stitch":
        res = run_pour_stitch(
            project_path=args.project,
            in_place=args.in_place,
            clone_name=args.clone_name,
            context_path=args.context,
            profile_path=args.profile,
            npth_json_path=args.npth_json,
            power_pour_nets=[x.strip() for x in args.power_pour_nets.split(",") if x.strip()] or None,
            add_epad_tvs=args.add_epad_tvs,
            add_stitch_grid=args.add_stitch_grid,
            out_dir=args.out_dir,
            board_name=args.board_name,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif not res.get("ok"):
            console.print(f"[bold red]FAIL pour-stitch[/bold red]: {res.get('error') or res.get('result')}")
        else:
            rs = res.get("result") or {}
            console.print(
                f"[bold green]zhibu-layout pour-stitch[/bold green] -> {res['target_ref']} "
                f"(stats={res['stats']}, pours={rs.get('pours')}, rolled_back={len(rs.get('rolledBackVias') or [])}, "
                f"ratlines={rs.get('ratlines')}, drc={rs.get('nonNoConnDrc')}) in {res['elapsed_sec']}s"
            )
        return int(res["exit_code"])

    if args.command == "route-pair":
        res = run_route_pairs_cli(
            project_path=args.project,
            edges_json_path=args.edges_json,
            in_place=args.in_place,
            clone_name=args.clone_name,
            context_path=args.context,
            npth_json_path=args.npth_json,
            out_dir=args.out_dir,
            width_mil=args.width_mil,
            gap_mil=args.gap_mil,
            allowed_layers=tuple(int(x) for x in args.layers.split(",") if x.strip()),
            strict=args.strict,
            allow_crossover_via=args.allow_crossover_via,
            tune_skew_mm=args.tune_skew_mm,
            headless=not args.visible,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif res.get("error"):
            console.print(f"[bold red]FAIL route-pair[/bold red]: {res['error']}")
        else:
            style = "bold green" if res.get("ok") else "bold yellow"
            console.print(
                f"[{style}]zhibu-layout route-pair[/{style}] -> {res.get('target_ref')} "
                f"(coupled={res.get('coupled_count')}/{res.get('total_edges')}, blocked={res.get('blocked_count')}, "
                f"segs={res.get('added_segs')}, vias={res.get('added_vias')}) in {res.get('elapsed_sec')}s"
            )
            for b in res.get("blocked") or []:
                console.print(f"  [red]BLOCKED {b['name']}[/red]: {b.get('reason')} blocker={b.get('blocker')}")
        return int(res["exit_code"])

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

    if args.command == "cloud":
        if args.cloud_action == "list":
            res = run_cloud_list(team_hint=args.team, limit=args.limit)
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                team_label = ", ".join(t["name"] for t in res["teams"]) or "Personal"
                tbl = Table(title=f"JLCEDA Cloud Projects — {team_label} ({len(res['projects'])})")
                tbl.add_column("Friendly Name", style="cyan")
                tbl.add_column("Cloud Ref", style="bold", no_wrap=True, overflow="fold")
                for p in res["projects"]:
                    tbl.add_row(p["friendly_name"], p["ref"])
                console.print(tbl)
            return 0
        if args.cloud_action == "active":
            res = run_cloud_active()
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                if not res["ok"]:
                    console.print(f"[yellow]{res['message']}[/yellow]")
                else:
                    act = res["active"]
                    console.print(
                        f"[bold green]Active Project[/bold green]: {act['friendly_name']} "
                        f"([bold]{act['ref']}[/bold], online={act['is_online_mode']}, "
                        f"board={act['board_name']}, pcbs={act['pcb_count']})"
                    )
                    console.print(f"  Next: {res['suggested_prepare_cmd']}")
            return int(res["exit_code"])
        if args.cloud_action == "import":
            res = run_cloud_import(
                source_path=args.file,
                friendly_name=args.name,
                project_name=args.project_slug,
                description=args.description,
                team_hint=args.team,
                folder_uuid=args.folder,
            )
            if args.as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                console.print(
                    f"[bold green]Imported to JLCEDA Cloud[/bold green]: "
                    f"{res['friendly_name']} ({res['ref']})"
                )
            return 0

    if args.command == "export":
        res = run_export_manufacturing(
            project_path=args.project,
            out_dir=args.out_dir,
            board_name=args.board_name,
            include_3d=args.include_3d,
            include_ibom=args.include_ibom,
            include_pdf=args.include_pdf,
            allow_drc_errors=args.allow_drc_errors,
        )
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if not res["ok"]:
                console.print(f"[bold red]EXPORT BLOCKED[/bold red]: {res.get('message')}")
            else:
                tbl = Table(title=f"JLCPCB Production Package ({res['project_name']})")
                tbl.add_column("Artifact", style="cyan")
                tbl.add_column("Path", style="bold")
                tbl.add_row("Fresh DRC / Unrouted", f"{res['drc_error_count']} ({res['drc_state']}) / {res['unrouted_ratlines']}")
                for k, v in res["artifacts"].items():
                    tbl.add_row(k, str(v))
                for k, v in (res.get("order_urls") or {}).items():
                    tbl.add_row(k, str(v))
                console.print(tbl)
                for w in res.get("warnings") or []:
                    console.print(f"  [yellow]WARN:[/yellow] {w}")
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
            save_target=args.save_target,
            cloud_team=args.cloud_team,
            cloud_folder=args.cloud_folder,
            cloud_in_place=args.in_place,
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
                if res["artifacts"].get("cloud_project_ref"):
                    tbl.add_row(
                        "JLCEDA Cloud Project",
                        f"{res['artifacts'].get('cloud_project_name') or ''} ({res['artifacts']['cloud_project_ref']})",
                    )
                if res["artifacts"].get("output_epro2"):
                    tbl.add_row("Output .epro2", str(res["artifacts"]["output_epro2"]))
                if res["artifacts"].get("output_eprj3"):
                    tbl.add_row("Output .eprj3", str(res["artifacts"]["output_eprj3"]))
                if res["artifacts"].get("eda_project_eprj3"):
                    tbl.add_row("JLCEDA Local Project", str(res["artifacts"]["eda_project_eprj3"]))
                tbl.add_row("Preview PNG", str(res["artifacts"]["preview_png"]))
                tbl.add_row("Eval Report MD", str(res["artifacts"]["eval_report_md"]))
                tbl.add_row("Eval Report HTML", str(res["artifacts"]["eval_report_html"]))
                console.print(tbl)
                for fb in res["feedback_for_next_iter"]:
                    console.print(f"  [yellow]Feedback:[/yellow] {fb}")
        return int(res["exit_code"])

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
