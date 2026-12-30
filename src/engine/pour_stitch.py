"""Deterministic pour & GND stitching tool (`zhibu-layout pour-stitch`).

Covers everything native auto-routers omit on 4L/2L boards:
  - Main IC EPAD thermal GND via arrays (auto-sized 3×3 / 2×2 inside large GND SMD pads)
  - TVS/ESD center GND vias (D* components with GND thermal/center pads)
  - Decoupling capacitor close GND return vias (≤ 1.5 mm from SMD GND pads)
  - Board-perimeter & open-area GND stitching vias
  - High-priority 1oz BOTTOM local copper pours (priority=0) for power rails failing IPC-2152
    (never steals TOP GND return area or relies on 0.5oz INNER_2 traces!)
  - Full-board 4L/2L solid GND pours (priority=1), inset cleanly from the exact board outline polygon
  - Live DRC rollback safety: if any newly placed via hits an invisible embedded NPTH hole, deletes ONLY
    the offending new via, rebuilds copper regions cleanly, and reports it explicitly.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from shapely.geometry import Point, Polygon

from src.bridge.lceda_cli import LcedaCli, parse_project_ref
from src.bridge.units import mm_to_mil
from src.engine.coupled_router import BoardScene, fetch_live_board_geom
from src.engine.exoskeleton import _check_mutation_target_policy, _resolve_active_alias
from src.engine.power_calc import compute_power_net_plans
from src.parser.board_parser import PARSE_SCRIPT, normalize_raw_board
from src.schemas.board_context import BoardContext
from src.schemas.engineering_profile import load_engineering_profile


def plan_epad_and_tvs_gnd_vias(
    scene: BoardScene,
    *,
    via_dia_mil: float = 16.0,
    via_hole_mil: float = 8.0,
    via_clr_mil: float = 11.5,
) -> dict[str, int]:
    """Place thermal 3×3 / 2×2 GND vias on IC EPADs and center GND vias on TVS/ESD packages."""
    added = {"epad_vias": 0, "tvs_vias": 0}
    ground_nets = {"GND"}
    for pd in scene.pads:
        net_u = str(pd.get("net") or "").upper()
        if net_u not in ground_nets or int(pd.get("layer", 1)) == 12:
            continue
        des = str(pd.get("des") or "")
        minx, miny, maxx, maxy = pd["poly"].bounds
        pw = maxx - minx
        ph = maxy - miny
        px, py = float(pd["x"]), float(pd["y"])

        # Large IC EPAD (e.g. QFN-64 5.3x5.3mm => ~210 mil): 3x3 or 2x2 grid
        if des.startswith("U") and pw >= 75.0 and ph >= 75.0:
            cols = 3 if pw >= 150.0 else (2 if pw >= 90.0 else 1)
            rows = 3 if ph >= 150.0 else (2 if ph >= 90.0 else 1)
            dx = min(56.0, (pw - 52.0) / max(1, cols - 1)) if cols > 1 else 0.0
            dy = min(56.0, (ph - 52.0) / max(1, rows - 1)) if rows > 1 else 0.0
            for r_i in range(rows):
                for c_i in range(cols):
                    vx = px + (c_i - (cols - 1) * 0.5) * dx
                    vy = py + (r_i - (rows - 1) * 0.5) * dy
                    if scene.via_clear(str(pd["net"]), vx, vy, via_dia_mil, pad_clr=5.2, track_clr=5.2, via_clr=via_clr_mil):
                        scene.add_via(str(pd["net"]), vx, vy, via_hole_mil, via_dia_mil)
                        added["epad_vias"] += 1
        elif des.startswith("U") and (pw >= 55.0 or ph >= 55.0):
            # Smaller QFN/DFN thermal slug: 1-3 vias along major axis
            if pw >= ph:
                offsets = [(-28.0, 0.0), (0.0, 0.0), (28.0, 0.0)] if pw >= 110.0 else [(0.0, 0.0)]
            else:
                offsets = [(0.0, -28.0), (0.0, 0.0), (0.0, 28.0)] if ph >= 110.0 else [(0.0, 0.0)]
            for ox, oy in offsets:
                vx, vy = px + ox, py + oy
                if scene.via_clear(str(pd["net"]), vx, vy, via_dia_mil, pad_clr=5.2, track_clr=5.2, via_clr=via_clr_mil):
                    scene.add_via(str(pd["net"]), vx, vy, via_hole_mil, via_dia_mil)
                    added["epad_vias"] += 1
        elif des.startswith("D") and max(pw, ph) >= 24.0:
            # TVS / ESD package GND center pad (skip if a GND via already sits within 25 mil)
            if any(v["net"].upper() in ground_nets and math.hypot(float(v["x"]) - px, float(v["y"]) - py) <= 25.0 for v in scene.vias):
                continue
            if scene.via_clear(str(pd["net"]), px, py, via_dia_mil, pad_clr=5.2, track_clr=5.2, via_clr=via_clr_mil):
                scene.add_via(str(pd["net"]), px, py, via_hole_mil, via_dia_mil)
                added["tvs_vias"] += 1
    return added


def plan_decoupling_and_stitch_gnd_vias(
    scene: BoardScene,
    *,
    via_dia_mil: float = 16.0,
    via_hole_mil: float = 8.0,
    via_clr_mil: float = 12.5,
    add_stitch_grid: bool = True,
) -> dict[str, int]:
    """Ensure every decoupling cap GND pad has a close GND via (<= 1.65mm) plus perimeter/grid stitching."""
    added = {"decoupling_vias": 0, "stitch_vias": 0}

    for pd in scene.pads:
        des = str(pd.get("des") or "")
        if not des.startswith("C"):
            continue
        if str(pd.get("net") or "").upper() != "GND" or int(pd.get("layer", 1)) == 12:
            continue
        px, py = float(pd["x"]), float(pd["y"])
        if any(str(v.get("net") or "").upper() == "GND" and math.hypot(float(v["x"]) - px, float(v["y"]) - py) <= 65.0 for v in scene.vias):
            continue
        placed = False
        for rad in (28.0, 38.0, 48.0, 60.0):
            for ang in range(0, 360, 30):
                vx = px + rad * math.cos(math.radians(ang))
                vy = py + rad * math.sin(math.radians(ang))
                if scene.via_clear("GND", vx, vy, via_dia_mil, pad_clr=5.8, track_clr=5.8, via_clr=via_clr_mil, board_margin=24.0):
                    scene.add_via("GND", vx, vy, via_hole_mil, via_dia_mil)
                    added["decoupling_vias"] += 1
                    placed = True
                    break
            if placed:
                break

    if add_stitch_grid:
        minx, miny, maxx, maxy = scene.board_poly.bounds
        cand_pts: list[tuple[float, float]] = []
        gx = minx + 180.0
        while gx < maxx - 160.0:
            cand_pts.append((gx, miny + 60.0))
            cand_pts.append((gx, maxy - 60.0))
            gx += 260.0
        gy = miny + 260.0
        while gy < maxy - 240.0:
            cand_pts.append((minx + 60.0, gy))
            cand_pts.append((maxx - 60.0, gy))
            gy += 260.0
        gx = minx + 320.0
        while gx < maxx - 280.0:
            gy = miny + 320.0
            while gy < maxy - 280.0:
                cand_pts.append((gx, gy))
                gy += 320.0
            gx += 360.0

        for vx, vy in cand_pts:
            if any(str(v.get("net") or "").upper() == "GND" and math.hypot(float(v["x"]) - vx, float(v["y"]) - vy) < 120.0 for v in scene.vias):
                continue
            if scene.via_clear("GND", vx, vy, via_dia_mil, pad_clr=5.8, track_clr=5.8, via_clr=via_clr_mil, board_margin=24.0):
                scene.add_via("GND", vx, vy, via_hole_mil, via_dia_mil)
                added["stitch_vias"] += 1
    return added


def _poly_to_eda_pts(poly: Polygon) -> list[Any]:
    coords = list(poly.exterior.coords)
    if len(coords) < 4:
        return []
    out: list[Any] = [round(float(coords[0][0]), 2), round(float(coords[0][1]), 2), "L"]
    for x, y in coords[1:]:
        out.extend([round(float(x), 2), round(float(y), 2)])
    return out


def plan_power_and_gnd_pours(
    scene: BoardScene,
    context: BoardContext,
    *,
    profile_path: str | Path | None = None,
    explicit_power_nets: list[str] | None = None,
    via_dia_mil: float = 16.0,
    via_hole_mil: float = 8.0,
    via_clr_mil: float = 11.5,
    inset_mil: float = 12.0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Build priority-0 1oz BOTTOM local power pours (for failing IPC rails) + priority-1 full-board GND pours."""
    profile = load_engineering_profile(profile_path)
    power_plans = compute_power_net_plans(context, None, profile)
    copper_layers = int(context.stackup.copper_layer_count)
    gnd_layers = [1, 15, 16, 2] if copper_layers >= 4 else [1, 2]

    # Identify rails needing 1oz BOTTOM local copper pour
    pour_rails: list[tuple[str, list[str]]] = []
    explicit_set = {n.strip() for n in (explicit_power_nets or []) if n.strip()}
    for p in power_plans:
        if p.net_name in explicit_set:
            pour_rails.append((p.net_name, list(p.pour_anchor_designators)))
            continue
        if explicit_set:
            continue
        segs = [s for s in scene.segs if s["net"] == p.net_name]
        # Flag any rail routed on 0.5oz INNER_2 (>=15) under internal IPC width OR <80% compliant on outer layers
        w_outer_mm = p.ipc_min_width_mm
        w_inner_mm = w_outer_mm * 5.0  # conservative 0.5oz internal warning threshold (matches IPC ~5.2x)
        bad_inner = any(
            int(s["layer"]) >= 15
            and float(s["w"]) * 0.0254 + 0.025 < w_inner_mm
            and math.hypot(float(s["x2"]) - float(s["x1"]), float(s["y2"]) - float(s["y1"])) * 0.0254 >= 1.5
            for s in segs
        )
        tot = sum(math.hypot(float(s["x2"]) - float(s["x1"]), float(s["y2"]) - float(s["y1"])) for s in segs)
        ok_len = sum(
            math.hypot(float(s["x2"]) - float(s["x1"]), float(s["y2"]) - float(s["y1"]))
            for s in segs
            if int(s["layer"]) < 15 and float(s["w"]) * 0.0254 + 0.025 >= w_outer_mm
        )
        if bad_inner or (tot > 0 and ok_len / tot < 0.72) or (tot == 0 and p.expected_current_a >= 1.0):
            pour_rails.append((p.net_name, list(p.pour_anchor_designators)))

    bminx, bminy, bmaxx, bmaxy = scene.board_poly.bounds
    local_pours: list[dict[str, Any]] = []
    pwr_vias_added = 0
    for nm, anchors in pour_rails:
        anchor_set = set(anchors)
        apts = [(float(p["x"]), float(p["y"])) for p in scene.pads if p["net"] == nm and p.get("des") in anchor_set]
        all_pts = [(float(p["x"]), float(p["y"])) for p in scene.pads if p["net"] == nm]
        for s in scene.segs:
            if s["net"] == nm:
                all_pts.extend([(float(s["x1"]), float(s["y1"])), (float(s["x2"]), float(s["y2"]))])
        use_pts = apts if len(apts) >= 2 else all_pts
        if not use_pts:
            continue
        x0 = max(bminx + 30.0, min(x for x, _ in use_pts) - 65.0)
        x1 = min(bmaxx - 30.0, max(x for x, _ in use_pts) + 65.0)
        y0 = max(bminy + 30.0, min(y for _, y in use_pts) - 65.0)
        y1 = min(bmaxy - 30.0, max(y for _, y in use_pts) + 65.0)
        local_pours.append(
            {
                "net": nm,
                "layer": 2,  # 1oz BOTTOM so TOP GND stays unbroken around SMD parts
                "name": f"PWR_{nm}",
                "priority": 0,
                "pts": [round(x0, 2), round(y0, 2), "L", round(x1, 2), round(y0, 2), round(x1, 2), round(y1, 2), round(x0, 2), round(y1, 2), round(x0, 2), round(y0, 2)],
            }
        )
        # Ensure up to 2 solid stitching vias tie the rail into BOTTOM copper pour
        added_pv = 0
        for px, py in use_pts:
            if added_pv >= 2:
                break
            for rad in (0.0, 22.0, 34.0):
                for ang in (0, 90, 180, 270):
                    vx = px + rad * math.cos(math.radians(ang))
                    vy = py + rad * math.sin(math.radians(ang))
                    if scene.via_clear(nm, vx, vy, via_dia_mil, pad_clr=5.5, track_clr=5.5, via_clr=via_clr_mil):
                        if rad > 0:
                            if not scene.seg_clear(nm, 1, (px, py), (vx, vy), 10.0, pad_clr=5.2, track_clr=4.8):
                                continue
                            scene.add_seg(nm, 1, (px, py), (vx, vy), 10.0)
                        scene.add_via(nm, vx, vy, via_hole_mil, via_dia_mil)
                        added_pv += 1
                        pwr_vias_added += 1
                        break
                if added_pv >= 2:
                    break

    eroded = scene.board_poly.buffer(-inset_mil)
    gnd_poly = eroded if (not eroded.is_empty and eroded.geom_type == "Polygon") else scene.board_poly
    gnd_pts = _poly_to_eda_pts(gnd_poly)
    gnd_pours = [
        {"net": "GND", "layer": lid, "name": f"GND_L{lid}", "priority": 1, "pts": gnd_pts}
        for lid in gnd_layers
    ]
    return (local_pours, gnd_pours, {"power_pours": len(local_pours), "power_vias": pwr_vias_added})


def run_pour_stitch(
    *,
    project_path: str | Path,
    in_place: bool = False,
    clone_name: str | None = None,
    context_path: str | Path | None = None,
    profile_path: str | Path | None = None,
    npth_json_path: str | Path | None = None,
    power_pour_nets: list[str] | None = None,
    add_epad_tvs: bool = True,
    add_stitch_grid: bool = True,
    out_dir: str | Path | None = None,
    board_name: str | None = None,
    headless: bool = True,
    cli: LcedaCli | None = None,
) -> dict[str, Any]:
    """Commit EPAD/TVS vias, decoupling GND vias, 1oz BOTTOM power pours, 4L GND pours, and DRC auto-rollback."""
    t0 = time.perf_counter()
    active_cli = cli or LcedaCli()
    resolved = _resolve_active_alias(project_path, active_cli)
    guard_err = _check_mutation_target_policy(
        resolved, in_place=in_place, clone_name=clone_name, command_name="pour-stitch"
    )
    if guard_err is not None:
        return guard_err

    ref = parse_project_ref(resolved)
    if not (ref.kind == "cloud" and ref.cloud_uuid and in_place):
        raise ValueError("`zhibu-layout pour-stitch` expects `--in-place` on your working `cloud:<uuid>` or `active` project.")

    npth_holes: list[tuple[float, float, float]] = []
    if npth_json_path:
        raw_h = json.loads(Path(npth_json_path).read_text(encoding="utf-8-sig"))
        npth_holes = [(float(h[0]), float(h[1]), float(h[2]) if len(h) >= 3 else 17.0) for h in raw_h]

    cached_ctx = BoardContext.model_validate_json(Path(context_path).read_text(encoding="utf-8-sig")) if context_path else None
    cli_version = active_cli.get_version()
    run_mode = active_cli.mode_query()

    with active_cli.open_cloud_project(ref.cloud_uuid, headless=headless) as cs:
        sid = cs.session.session_id
        eff_ctx = cached_ctx
        if eff_ctx is None:
            raw_parse = active_cli.invoke_file(sid, PARSE_SCRIPT, args={"boardName": board_name, "skipSchematic": True}, timeout_ms=90000)
            eff_ctx = normalize_raw_board(raw_parse, project_path=f"cloud:{ref.cloud_uuid}", cli_version=cli_version, run_mode=run_mode)

        live = fetch_live_board_geom(active_cli, sid)
        scene = BoardScene.from_live(live, context=eff_ctx, npth_holes_mil=npth_holes)
        seg0, via0 = len(scene.segs), len(scene.vias)

        stats: dict[str, Any] = {}
        if add_epad_tvs:
            stats.update(plan_epad_and_tvs_gnd_vias(scene))
        stats.update(plan_decoupling_and_stitch_gnd_vias(scene, add_stitch_grid=add_stitch_grid))
        local_pours, gnd_pours, p_stats = plan_power_and_gnd_pours(
            scene, eff_ctx, profile_path=profile_path, explicit_power_nets=power_pour_nets
        )
        stats.update(p_stats)

        new_segs = scene.segs[seg0:]
        new_vias = scene.vias[via0:]

        js = """
const { segs, vias, localPours, gndPours } = __CLI__.args;
const createdViaIds = [];
const cg = await eda.pcb_Document.beginCommandGroup('zhibu-pour-stitch');
try {
  for (const s of segs) await eda.pcb_PrimitiveLine.create(s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w, false);
  for (const v of vias) {
    const pv = await eda.pcb_PrimitiveVia.create(v.net, v.x, v.y, v.h, v.d, 0, null, null, false);
    const vid = pv && pv.getState_PrimitiveId ? pv.getState_PrimitiveId() : null;
    if (vid) createdViaIds.push({ id: vid, x: v.x, y: v.y, net: v.net });
  }
  const oldP = (await eda.pcb_PrimitivePour.getAll()) || [];
  if (oldP.length) await eda.pcb_PrimitivePour.delete(oldP.map((p) => p.getState_PrimitiveId()).filter(Boolean));
  for (const lp of localPours) {
    const poly = eda.pcb_MathPolygon.createPolygon(lp.pts);
    await eda.pcb_PrimitivePour.create(lp.net, lp.layer, poly, 'solid', false, lp.name, lp.priority, 10, false);
  }
  for (const gp of gndPours) {
    const poly = eda.pcb_MathPolygon.createPolygon(gp.pts);
    await eda.pcb_PrimitivePour.create(gp.net, gp.layer, poly, 'solid', false, gp.name, gp.priority, 10, false);
  }
  if (cg && cg.groupId) await eda.pcb_Document.commitCommandGroup(cg.groupId);
} catch (e) {
  if (cg && cg.groupId) { try { await eda.pcb_Document.rollbackCommandGroup(cg.groupId); } catch (_) {} }
  throw e;
}

await new Promise((r) => setTimeout(r, 500));
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
await new Promise((r) => setTimeout(r, 400));
await eda.pcb_PrimitivePour.rebuildAllCopperRegions();

// Auto-rollback ONLY newly placed vias that hit invisible embedded NPTH holes or clearance rules!
let rolledBackVias = [];
let drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
const badVias = new Set();
for (const v of (drc?.violations || [])) {
  if (v.errorType === 'No Connection') continue;
  const vx = Number(v.position?.x || 0), vy = Number(v.position?.y || 0);
  for (const cv of createdViaIds) {
    if (Math.hypot(cv.x - vx, cv.y - vy) <= 22.0) badVias.add(cv.id);
  }
}
if (badVias.size > 0) {
  const dropIds = Array.from(badVias);
  rolledBackVias = createdViaIds.filter((c) => badVias.has(c.id));
  await eda.pcb_PrimitiveVia.delete(dropIds);
  await new Promise((r) => setTimeout(r, 400));
  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
}

await eda.pcb_Document.save();
await new Promise((r) => setTimeout(r, 700));
await eda.pcb_Document.startCalculatingRatline();
for (let i = 0; i < 20; i++) {
  const rs = await eda.pcb_Document.getCalculatingRatlineStatus();
  if (!rs || rs === 'idle' || rs === 0 || (typeof rs === 'object' && !rs.active)) break;
  await new Promise((r) => setTimeout(r, 150));
}
const rl = await eda.pcb_Document.getRatlines({ limit: 500 });
const drcC = {};
for (const v of (drc?.violations || [])) {
  if (v.errorType !== 'No Connection') drcC[v.errorType] = (drcC[v.errorType] || 0) + 1;
}
return {
  addedSegs: segs.length,
  addedVias: vias.length - rolledBackVias.length,
  rolledBackVias,
  pours: ((await eda.pcb_PrimitivePour.getAll()) || []).length,
  ratlines: rl?.total ?? (rl?.items || []).length,
  nonNoConnDrc: drcC,
};
"""
        res = active_cli.invoke_code(
            sid,
            js,
            args={"segs": new_segs, "vias": new_vias, "localPours": local_pours, "gndPours": gnd_pours},
            timeout_ms=90000,
        )

    ok_flag = len((res or {}).get("nonNoConnDrc") or {}) == 0
    payload = {
        "ok": ok_flag,
        "exit_code": 0 if ok_flag else 1,
        "target_ref": f"cloud:{ref.cloud_uuid}",
        "stats": stats,
        "local_power_pours": [lp["net"] for lp in local_pours],
        "gnd_pour_layers": [gp["layer"] for gp in gnd_pours],
        "result": res,
        "elapsed_sec": round(time.perf_counter() - t0, 3),
    }
    if out_dir is not None:
        out_root = Path(out_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        (out_root / "pour_stitch_report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload
