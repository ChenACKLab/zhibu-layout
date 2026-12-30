"""Thin, safe wrapper around JLCEDA Pro native `ULTRA_FAST` auto-router (`zhibu-layout route-native`).

Design invariants (verified on JLCEDA Pro v4.1.128):
  - On 4L+ boards whose Inner1 has stackup type `SIGNAL`, passing `use: 'plane'` fails with
    "top and bottom layer must be signal layers". Always mask `INNER_1 (15)` via `{ id: 15, use: 'none' }`.
  - Never enables `pairClasses` on complex dual-row Type-C / ESD flow-through boards (v4.1.128 emits
    `PAIR FAIL ... same part` and degrades to uncoupled single-ended routing). Route critical diff pairs
    first with `zhibu-layout route-pair`, lock/skip them here, and let `ULTRA_FAST` finish low-speed/power nets.
  - Exposes `viaCost`, `powerLayers` (default `[1, 2]` to avoid `0.5oz INNER_2` IPC-2152 failures),
    and `skipNets` directly so the calling AI model retains full engineering control.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.bridge.lceda_cli import LcedaCli, parse_project_ref, sanitize_cloud_project_slug
from src.engine.exoskeleton import _check_mutation_target_policy, _resolve_active_alias
from src.engine.impedance_calc import compute_impedance_plan
from src.engine.power_calc import compute_power_net_plans
from src.engine.topology_discovery import discover_diff_pairs
from src.parser.board_parser import PARSE_SCRIPT, normalize_raw_board
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import load_engineering_profile


def build_native_route_config(
    context: BoardContext,
    *,
    profile_path: str | Path | None = None,
    allowed_layers: list[int] | None = None,
    power_layers: list[int] | None = None,
    protect_inner1: bool = True,
    skip_nets: list[str] | None = None,
    skip_diff_pairs: bool = True,
    skip_gnd: bool = True,
    signal_width_mil: float = 5.5,
    signal_neck_mil: float = 4.5,
    signal_via_cost: int = 38,
    power_via_cost: int = 26,
    via_diameter_mil: float = 16.0,
    via_drill_mil: float = 8.0,
    clearance_mil: float = 4.5,
    pad_clearance_mil: float = 5.0,
    edge_clearance_mil: float = 10.0,
    hole_to_hole_mil: float = 10.0,
    rounds: int = 4,
    pf_passes: int = 5,
    optimization: int = 2,
    existing_mode: str = "keep",
    live_diff_pair_nets: list[str] | None = None,
) -> dict[str, Any]:
    """Build deterministic JLCEDA Pro `startAutoRouting` props JSON (zero hidden magic)."""
    profile = load_engineering_profile(profile_path)
    copper_layers = int(context.stackup.copper_layer_count)
    if allowed_layers is None:
        if copper_layers >= 4:
            allowed_layers = [1, 16, 2] if protect_inner1 else [1, 15, 16, 2]
        else:
            allowed_layers = [1, 2]
    else:
        allowed_layers = [int(lid) for lid in allowed_layers]
        if protect_inner1 and copper_layers >= 4:
            allowed_layers = [lid for lid in allowed_layers if lid != 15]

    if power_layers is None:
        # Prefer 1oz outer layers [1, 2] so 0.5oz INNER_2 never triggers IPC-2152 failures!
        power_layers = [lid for lid in (1, 2) if lid in allowed_layers] or list(allowed_layers)
    else:
        power_layers = [lid for lid in (int(x) for x in power_layers) if lid in allowed_layers] or list(allowed_layers)

    # Layer options: explicit `use: 'none'` for INNER_1 (15) on 4L+ boards
    layer_opts: list[dict[str, Any]] = []
    if copper_layers >= 4:
        for lid, direction in ((1, "H"), (15, None), (16, "V"), (2, "V")):
            if lid in allowed_layers:
                layer_opts.append({"id": lid, "use": "signal", "dir": direction or "V"})
            else:
                layer_opts.append({"id": lid, "use": "none"})
    else:
        for lid, direction in ((1, "H"), (2, "V")):
            if lid in allowed_layers:
                layer_opts.append({"id": lid, "use": "signal", "dir": direction})
            else:
                layer_opts.append({"id": lid, "use": "none"})

    # Compute deterministic power classes from IPC-2152
    power_plans = compute_power_net_plans(context, None, profile)
    _ = compute_impedance_plan(context, profile)
    classes: list[dict[str, Any]] = []
    for idx, p in enumerate(power_plans):
        widths_mil = [round(max(float(w), signal_width_mil), 2) for w in (p.widths_mil or [p.trunk_width_mm / 0.0254])]
        classes.append(
            {
                "name": f"PWR_{p.net_name.replace('+', 'P').replace('-', 'N')}",
                "nets": [p.net_name],
                "widths": widths_mil,
                "neck": round(max(6.0, float(p.neck_mil or 6.0)), 2),
                "priority": max(70, 98 - idx * 2),
                "viaCost": int(power_via_cost),
                "layers": list(power_layers),
            }
        )
    classes.append(
        {
            "name": "LOW_SPEED_SIG",
            "nets": ["*"],
            "width": round(float(signal_width_mil), 2),
            "neck": round(float(signal_neck_mil), 2),
            "priority": 50,
            "viaCost": int(signal_via_cost),
            "layers": list(allowed_layers),
        }
    )

    skip_set: set[str] = {str(n).strip() for n in (skip_nets or []) if str(n).strip()}
    if skip_gnd:
        skip_set.add("GND")
        for n in context.nets:
            if n.net_type == "GROUND":
                skip_set.add(n.name)
    if skip_diff_pairs:
        for dp in discover_diff_pairs(context):
            skip_set.add(dp.pos_net)
            skip_set.add(dp.neg_net)
        for nm in live_diff_pair_nets or []:
            if nm:
                skip_set.add(nm)

    return {
        "optimization": int(optimization),
        "existingPrimitiveMode": existing_mode,
        "engineConfig": {
            "rules": {
                "clearance": round(float(clearance_mil), 2),
                "padClearance": round(float(pad_clearance_mil), 2),
                "edge": round(float(edge_clearance_mil), 2),
                "holeToHole": round(float(hole_to_hole_mil), 2),
                "width": round(float(signal_width_mil), 2),
                "via": {"d": round(float(via_diameter_mil), 2), "h": round(float(via_drill_mil), 2)},
                "viaInPadMin": 9999.0,
                "viaPadGap": round(float(pad_clearance_mil), 2),
            },
            "layers": layer_opts,
            "classes": classes,
            "skipNets": sorted(skip_set),
            "keepExisting": existing_mode == "keep",
            "rounds": int(rounds),
            "pfPasses": int(pf_passes),
        },
    }


def run_native_route(
    *,
    project_path: str | Path,
    in_place: bool = False,
    clone_name: str | None = None,
    context_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    allowed_layers: list[int] | None = None,
    power_layers: list[int] | None = None,
    protect_inner1: bool = True,
    skip_nets: list[str] | None = None,
    skip_diff_pairs: bool = True,
    skip_gnd: bool = True,
    signal_width_mil: float = 5.5,
    signal_via_cost: int = 38,
    power_via_cost: int = 26,
    rounds: int = 4,
    timeout_sec: int = 180,
    existing_mode: str = "keep",
    dry_run: bool = False,
    board_name: str | None = None,
    cloud_team: str | None = None,
    cloud_folder: str | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Run native JLCEDA `ULTRA_FAST` safely on the working board (protecting `INNER_1` and skipping locked nets)."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)

    if not dry_run:
        guard_err = _check_mutation_target_policy(
            resolved, in_place=in_place, clone_name=clone_name, command_name="route-native"
        )
        if guard_err is not None:
            return guard_err

    cached_ctx: BoardContext | None = (
        BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig"))
        if context_path is not None
        else None
    )

    if dry_run:
        if cached_ctx is None:
            cached_ctx = parse_eprj3_project_compat(resolved, board_name=board_name, cli=active_cli, headless=headless)
        cfg = build_native_route_config(
            cached_ctx,
            profile_path=profile_path,
            allowed_layers=allowed_layers,
            power_layers=power_layers,
            protect_inner1=protect_inner1,
            skip_nets=skip_nets,
            skip_diff_pairs=skip_diff_pairs,
            skip_gnd=skip_gnd,
            signal_width_mil=signal_width_mil,
            signal_via_cost=signal_via_cost,
            power_via_cost=power_via_cost,
            rounds=rounds,
            existing_mode=existing_mode,
        )
        payload = {"ok": True, "exit_code": 0, "dry_run": True, "props": cfg}
        if out_dir:
            out_root = Path(out_dir).resolve()
            out_root.mkdir(parents=True, exist_ok=True)
            (out_root / "route_native_config.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        return payload

    cli_version = active_cli.get_version()
    run_mode = active_cli.mode_query()

    def _exec_in_session(session_id: str, source_label: str | Path) -> dict[str, Any]:
        eff_ctx = cached_ctx
        if eff_ctx is None:
            raw_parse = active_cli.invoke_file(
                session_id,
                PARSE_SCRIPT,
                args={"boardName": board_name, "skipSchematic": True},
                timeout_ms=90000,
            )
            eff_ctx = normalize_raw_board(
                raw_parse, project_path=source_label, cli_version=cli_version, run_mode=run_mode
            )

        if cached_ctx is not None:
            active_cli.invoke_code(
                session_id,
                """
const __pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
const __ordered = __pcbs.filter(p => !p.parentBoardName || p.name === 'PCB1' || p.parentBoardName === 'Board1').concat(__pcbs.filter(p => p.parentBoardName && p.name !== 'PCB1' && p.parentBoardName !== 'Board1'));
for (const cand of __ordered) {
  const tab = await eda.dmt_EditorControl.openDocument(cand.uuid);
  if (tab) { await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000); await eda.dmt_EditorControl.activateDocument(tab); }
  const probe = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (probe.length > 0 || __ordered.length === 1) break;
}
return true;
""",
                timeout_ms=45000,
            )
        live_dp_nets: list[str] = []
        if skip_diff_pairs:
            dp_res = active_cli.invoke_code(
                session_id,
                """
const dps = (await eda.pcb_Drc.getAllDifferentialPairs()) || [];
const nets = [];
for (const dp of dps) {
  if (dp.positiveNet) nets.push(String(dp.positiveNet));
  if (dp.negativeNet) nets.push(String(dp.negativeNet));
}
return nets;
""",
                timeout_ms=20000,
            )
            if isinstance(dp_res, list):
                live_dp_nets = [str(x) for x in dp_res if x]

        props = build_native_route_config(
            eff_ctx,
            profile_path=profile_path,
            allowed_layers=allowed_layers,
            power_layers=power_layers,
            protect_inner1=protect_inner1,
            skip_nets=skip_nets,
            skip_diff_pairs=skip_diff_pairs,
            skip_gnd=skip_gnd,
            signal_width_mil=signal_width_mil,
            signal_via_cost=signal_via_cost,
            power_via_cost=power_via_cost,
            rounds=rounds,
            existing_mode=existing_mode,
            live_diff_pair_nets=live_dp_nets,
        )
        job = active_cli.invoke_code(
            session_id,
            "return await eda.pcb_Document.startAutoRouting(__CLI__.args.props);",
            args={"props": props},
            timeout_ms=45000,
        )
        job_id = (job or {}).get("jobId")
        if not job_id:
            return {"ok": False, "exit_code": 1, "error": f"startAutoRouting returned no jobId: {job}", "props": props}

        deadline = time.time() + max(20, int(timeout_sec))
        st_final: dict[str, Any] | None = None
        while time.time() < deadline:
            time.sleep(2.5)
            st = active_cli.invoke_code(
                session_id,
                "return await eda.pcb_Document.getAutoJobStatus(__CLI__.args.id);",
                args={"id": job_id},
                timeout_ms=30000,
            )
            state = (st or {}).get("state")
            if state in ("completed", "succeeded", "failed", "cancelled", "error"):
                st_final = st
                break
        timed_out = st_final is None
        if timed_out:
            active_cli.invoke_code(
                session_id,
                "return await eda.pcb_Document.cancelAutoJob(__CLI__.args.id);",
                args={"id": job_id},
                timeout_ms=30000,
            )
        log = active_cli.invoke_code(
            session_id,
            "return await eda.pcb_Document.getAutoJobLog(__CLI__.args.id);",
            args={"id": job_id},
            timeout_ms=30000,
        )
        summary = active_cli.invoke_code(
            session_id,
            """
const saved = await eda.pcb_Document.save();
await new Promise(r => setTimeout(r, 700));
await eda.pcb_Document.startCalculatingRatline();
for (let i = 0; i < 20; i++) {
  const rs = await eda.pcb_Document.getCalculatingRatlineStatus();
  if (!rs || rs === 'idle' || rs === 0 || (typeof rs === 'object' && !rs.active)) break;
  await new Promise(r => setTimeout(r, 150));
}
const rl = await eda.pcb_Document.getRatlines({ limit: 500 });
const byNet = {};
for (const it of (rl?.items || [])) byNet[it.net || '<UNNAMED>'] = (byNet[it.net || '<UNNAMED>'] || 0) + 1;
const lines = ((await eda.pcb_PrimitiveLine.getAll()) || []).filter(l => [1,2,15,16].includes(Number(l.getState_Layer())));
const byLayer = {};
let inner1NonGnd = 0;
for (const l of lines) {
  const ly = Number(l.getState_Layer());
  byLayer[ly] = (byLayer[ly] || 0) + 1;
  if (ly === 15 && String(l.getState_Net() || '').toUpperCase() !== 'GND') inner1NonGnd += 1;
}
const vias = (await eda.pcb_PrimitiveVia.getAll()) || [];
const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
const drcC = {};
for (const v of (drc?.violations || [])) {
  if (v.errorType !== 'No Connection') drcC[v.errorType] = (drcC[v.errorType] || 0) + 1;
}
return {
  saved: Boolean(saved),
  lines: lines.length,
  byLayer,
  inner1NonGnd,
  vias: vias.length,
  ratlineTotal: rl?.total ?? (rl?.items || []).length,
  unroutedByNet: byNet,
  nonNoConnDrc: drcC,
};
""",
            timeout_ms=60000,
        )
        ok_state = (not timed_out) and ((st_final or {}).get("state") in ("completed", "succeeded"))
        tail_logs = ((log or {}).get("logs") or [])[-15:]
        return {
            "ok": ok_state,
            "exit_code": 0 if ok_state else 1,
            "project_name": eff_ctx.project.name,
            "job_id": job_id,
            "job_state": "timeout_cancelled" if timed_out else (st_final or {}).get("state"),
            "props": props,
            "summary": summary,
            "log_tail": tail_logs,
        }

    ref = parse_project_ref(resolved)
    target_cloud_uuid: str | None = None
    if ref.kind == "cloud" and ref.cloud_uuid:
        if in_place:
            cm = active_cli.open_cloud_project(ref.cloud_uuid, headless=headless)
        else:
            assert clone_name is not None
            ts_slug = datetime.now(timezone.utc).strftime("%m%d%H%M%S")
            cm = active_cli.open_cloud_project(
                None,
                headless=headless,
                clone_from_uuid=ref.cloud_uuid,
                friendly_name=clone_name,
                project_name=f"{sanitize_cloud_project_slug(clone_name)}-{ts_slug}",
                team_hint=cloud_team,
                folder_uuid=cloud_folder,
            )
        with cm as cs:
            target_cloud_uuid = cs.project_uuid
            out = _exec_in_session(cs.session.session_id, f"cloud:{cs.project_uuid}")
        target_ref = f"cloud:{target_cloud_uuid}"
    else:
        raise ValueError("`zhibu-layout route-native` currently targets `cloud:<uuid>` or `active` projects.")

    out["target_ref"] = target_ref
    out["elapsed_sec"] = round(time.perf_counter() - t0, 3)
    if out_dir is not None:
        out_root = Path(out_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        rep = out_root / "route_native_report.json"
        rep.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        out["artifacts"] = {"route_native_report": str(rep).replace("\\", "/")}
    return out


def parse_eprj3_project_compat(resolved: str | Path, *, board_name: str | None, cli: LcedaCli, headless: bool) -> BoardContext:
    from src.parser.board_parser import parse_eprj3_project

    return parse_eprj3_project(resolved, board_name=board_name, cli=cli, headless=headless, skip_schematic=True)
