// JLCEDA Pro editor execution script: apply legalized placements, autoroute, copper pour, and save.
// Executed via: lceda-pro invoke --session <id> --code-file src/bridge/scripts/apply_layout_and_route.js

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const placements = args.placements || [];
const pourLayers = args.pourLayers || [1, 2]; // EPCB_LayerId values: TOP=1, BOTTOM=2, INNER_1=15, ...
const pourPolygonMil = args.pourPolygonMil || null;
const routerMode = args.routerMode || 'builtin'; // 'builtin' | 'export_dsn' | 'none'
const engineConfig = args.engineConfig || null;
const routeOptimization = typeof args.routeOptimization === 'number' ? args.routeOptimization : 2;
const shellKeepouts = args.shellKeepouts || [];
const ignoreNets = args.ignoreNets || undefined;
const autoRouteTimeoutMs = Number(args.autoRouteTimeoutMs || 90000);
const targetBoardName = args.boardName || null;

// 1. Wait for project & activate PCB tab
let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (!project || !project.uuid) throw new Error('No active project loaded in apply_layout_and_route.js');
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!pcbs.length) throw new Error('Project has no PCB document');
let targetPcb = pcbs[0];
if (targetBoardName) {
  const m = pcbs.find((p) => p.parentBoardName === targetBoardName || p.name === targetBoardName);
  if (m) targetPcb = m;
}
const pcbTab = await eda.dmt_EditorControl.openDocument(targetPcb.uuid);
if (pcbTab) {
  await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
  await eda.dmt_EditorControl.activateDocument(pcbTab);
}

// 2. Clear existing routes & pours, then apply all component poses inside a command group
const existingComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const byDesignator = {};
const byPid = {};
for (const c of existingComps) {
  const pid = c.getState_PrimitiveId();
  const des = c.getState_Designator ? c.getState_Designator() : '';
  byPid[pid] = c;
  if (des) byDesignator[des] = c;
}

const applyErrors = [];
let modifiedCount = 0;

let groupId = null;
try {
  const cg = await eda.pcb_Document.beginCommandGroup('zhibu-layout-apply');
  groupId = cg && cg.groupId ? cg.groupId : null;
  try {
    await eda.pcb_Document.clearRouting('all');
  } catch (_) {}

  // Remove old pours so re-iterations never stack duplicate copper pours
  try {
    const oldPours = (await eda.pcb_PrimitivePour.getAll()) || [];
    const oldPourIds = oldPours.map((p) => p.getState_PrimitiveId()).filter(Boolean);
    if (oldPourIds.length) {
      await eda.pcb_PrimitivePour.delete(oldPourIds);
    }
  } catch (_) {}

  for (const item of placements) {
    const comp = byPid[item.primitiveId] || byDesignator[item.designator];
    if (!comp) {
      applyErrors.push(`Component not found in PCB: ${item.designator} (${item.primitiveId})`);
      continue;
    }
    const pid = comp.getState_PrimitiveId();
    const res = await eda.pcb_PrimitiveComponent.modify(pid, {
      layer: item.layerId,
      x: item.xMil,
      y: item.yMil,
      rotation: item.rotationDeg,
    });
    if (!res) {
      applyErrors.push(`modify() returned falsy for ${item.designator}`);
    } else {
      modifiedCount += 1;
    }
  }
  if (groupId) await eda.pcb_Document.commitCommandGroup(groupId);
} catch (err) {
  if (groupId) {
    try { await eda.pcb_Document.rollbackCommandGroup(groupId); } catch (_) {}
  }
  throw err;
}

// 3. Recompute ratlines after placement to record initial unrouted count
let initialRatlines = 0;
try {
  await eda.pcb_Document.startCalculatingRatline();
  for (let i = 0; i < 20; i++) {
    const st = await eda.pcb_Document.getCalculatingRatlineStatus();
    if (!st || st === 'idle' || st === 0 || (typeof st === 'object' && !st.active)) break;
    await new Promise((r) => setTimeout(r, 300));
  }
  const rl = await eda.pcb_Document.getRatlines({ limit: 500 });
  initialRatlines = typeof rl?.total === 'number' ? rl.total : (rl?.items ? rl.items.length : 0);
} catch (_) {}

// 3.5 Create temporary NO_WIRES keepout regions over MIXED connector shell slots
const tempKeepoutIds = [];
for (const ko of shellKeepouts) {
  try {
    const poly = eda.pcb_MathPolygon.createPolygon(ko.polygonMil);
    // ruleType [5] = EPCB_PrimitiveRegionRuleType.NO_WIRES
    const reg = await eda.pcb_PrimitiveRegion.create(ko.layerId, poly, [5], ko.name || '_ZHIBU_KO', 8, false);
    if (reg && reg.getState_PrimitiveId) {
      tempKeepoutIds.push(reg.getState_PrimitiveId());
    }
  } catch (_) {}
}

// 4. Routing step (builtin async job OR export DSN for external Freerouting)
const routingInfo = {
  backend: 'placement_only_fallback',
  state: 'skipped',
  progress: 0,
  error: null,
  dsnBase64: null,
};

if (routerMode === 'builtin') {
  try {
    const routeProps = {
      cornerStyle: 0, // DEGREE_45
      existingPrimitiveMode: 'remove',
      optimization: routeOptimization, // 2=ULTRA_FAST (2L), 0=FASTER (4+L stackup-safe)
    };
    if (routeOptimization === 2 && engineConfig && typeof engineConfig === 'object') {
      routeProps.engineConfig = engineConfig;
    }
    if (Array.isArray(ignoreNets) && ignoreNets.length) {
      routeProps.ignoreNets = ignoreNets;
    }
    const handle = await eda.pcb_Document.startAutoRouting(routeProps);
    if (handle && handle.jobId) {
      routingInfo.backend = 'lceda_builtin';
      const deadline = Date.now() + autoRouteTimeoutMs;
      let status = null;
      while (Date.now() < deadline) {
        status = await eda.pcb_Document.getAutoJobStatus(handle.jobId);
        routingInfo.state = status ? String(status.state) : 'unknown';
        routingInfo.progress = status && typeof status.progress === 'number' ? status.progress : routingInfo.progress;
        if (status && ['completed', 'failed', 'canceled'].includes(String(status.state))) {
          if (status.error) routingInfo.error = status.error;
          break;
        }
        await new Promise((r) => setTimeout(r, 1000));
      }
      if (routingInfo.state !== 'completed') {
        try { await eda.pcb_Document.cancelAutoJob(handle.jobId); } catch (_) {}
        if (!routingInfo.error) routingInfo.error = { code: 'TIMEOUT_OR_INCOMPLETE', message: `state=${routingInfo.state}` };
      }
    } else {
      routingInfo.error = { code: 'NO_JOB_HANDLE', message: 'startAutoRouting did not return jobId' };
    }
  } catch (err) {
    routingInfo.backend = 'placement_only_fallback';
    routingInfo.state = 'failed';
    routingInfo.error = { code: 'AUTOROUTE_EXCEPTION', message: String(err) };
  }
} else if (routerMode === 'export_dsn') {
  try {
    const dsnFile = await eda.pcb_ManufactureData.getDsnFile('zhibu_board.dsn');
    if (dsnFile) {
      routingInfo.dsnBase64 = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
        reader.readAsDataURL(dsnFile);
      });
      routingInfo.backend = 'freerouting_dsn_ses';
      routingInfo.state = 'dsn_exported';
    }
  } catch (err) {
    routingInfo.error = { code: 'DSN_EXPORT_FAILED', message: String(err) };
  }
}

// Remove temporary connector shell keepouts after routing finishes
if (tempKeepoutIds.length) {
  try { await eda.pcb_PrimitiveRegion.delete(tempKeepoutIds); } catch (_) {}
}

// 4.5 Transactional 45-degree serpentine length tuner for differential pairs (clears diff-pair skew DRC)
const diffTuneResults = [];
if (routerMode !== 'export_dsn' && routerMode !== 'none') {
  try {
    const dps = (await eda.pcb_Drc.getAllDifferentialPairs()) || [];
    const targetSkewMil = 8.0; // strictly inside JLCEDA default 0.254mm (10 mil) tolerance
    for (const dp of dps) {
      const pNet = dp.positiveNet;
      const nNet = dp.negativeNet;
      if (!pNet || !nNet) continue;
      const lenP = Number(await eda.pcb_Net.getNetLength(pNet) || 0);
      const lenN = Number(await eda.pcb_Net.getNetLength(nNet) || 0);
      const diffMil = Math.abs(lenP - lenN);
      if (lenP <= 0 || lenN <= 0 || diffMil <= targetSkewMil) {
        diffTuneResults.push({ pair: dp.name, tuned: false, skewBeforeMil: +diffMil.toFixed(2), reason: 'within_tolerance' });
        continue;
      }

      const shortNet = lenP < lenN ? pNet : nNet;
      const allLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
      // Collect axis-aligned (H or V) candidate segments on the shorter net, longest first
      const cands = [];
      for (const ln of allLines) {
        if ((ln.getState_Net ? ln.getState_Net() : '') !== shortNet) continue;
        const x1 = ln.getState_StartX();
        const y1 = ln.getState_StartY();
        const x2 = ln.getState_EndX();
        const y2 = ln.getState_EndY();
        const dx = Math.abs(x2 - x1);
        const dy = Math.abs(y2 - y1);
        const segLen = Math.hypot(dx, dy);
        if (segLen < 45) continue;
        if (dy < 0.5 || dx < 0.5) {
          cands.push({
            id: ln.getState_PrimitiveId(),
            layer: ln.getState_Layer(),
            width: ln.getState_LineWidth(),
            isHoriz: dy < 0.5,
            x1, y1, x2, y2, segLen,
          });
        }
      }
      cands.sort((a, b) => b.segLen - a.segLen);

      let baselineDrc = null;
      try { baselineDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true }); } catch (_) {}
      const baseClearanceErrs = (baselineDrc?.violations || []).filter((v) => v.errorType !== 'Differential Pair Error').length;

      let tunedSuccess = false;
      const chamfer = 5.0; // mil
      const minStepW = 24.0; // compact mil per bump so amplitude H stays small

      // Temporarily remove existing pours so meander DRC checks real tracks/pads cleanly;
      // Step 5 will rebuild clean GND pours around the finalized serpentine traces.
      const preTunePours = (await eda.pcb_PrimitivePour.getAll()) || [];
      if (preTunePours.length) {
        try { await eda.pcb_PrimitivePour.delete(preTunePours.map((p) => p.getState_PrimitiveId()).filter(Boolean)); } catch (_) {}
      }

      for (const seg of cands.slice(0, 5)) {
        if (tunedSuccess) break;
        const usable = seg.segLen - 20.0;
        const maxBumps = Math.min(8, Math.floor(usable / minStepW));
        if (maxBumps < 1) continue;

        const bumpCounts = [...new Set([maxBumps, Math.max(1, Math.floor(maxBumps * 0.65)), Math.max(1, Math.floor(maxBumps / 2)), 2, 1])].filter((b) => b >= 1 && b <= maxBumps);

        for (const numBumps of bumpCounts) {
          if (tunedSuccess) break;
          const bumpW = Math.min(44.0, usable / numBumps);
          const neededPerBump = diffMil / numBumps;
          const H = (neededPerBump + 4.0 * (2.0 - Math.SQRT2) * chamfer) / 2.0;
          if (H < 2.2 * chamfer || H > 140.0) continue;

          const totalSpan = bumpW * numBumps;
          const maxLead = Math.max(10.0, seg.segLen - totalSpan - 10.0);
          const leadCandidates = [...new Set([
            (seg.segLen - totalSpan) / 2.0,
            10.0,
            maxLead,
          ])].filter((ld) => ld >= 8.0 && ld + totalSpan <= seg.segLen - 8.0);

          for (const dir of [1, -1]) {
            if (tunedSuccess) break;
            for (const lead of leadCandidates) {
              const cg = await eda.pcb_Document.beginCommandGroup(`zhibu-tune-${dp.name}`);
              const gid = cg && cg.groupId ? cg.groupId : null;
              let committed = false;
              try {
                await eda.pcb_PrimitiveLine.delete([seg.id]);
                const pts = [];
                if (seg.isHoriz) {
                  const sgn = seg.x2 >= seg.x1 ? 1 : -1;
                  const y0 = seg.y1;
                  pts.push([seg.x1, y0]);
                  for (let b = 0; b < numBumps; b++) {
                    const bx0 = seg.x1 + sgn * (lead + b * bumpW);
                    const bx1 = bx0 + sgn * bumpW;
                    const c = chamfer;
                    pts.push([bx0, y0]);
                    pts.push([bx0 + sgn * c, y0 + dir * c]);
                    pts.push([bx0 + sgn * c, y0 + dir * (H - c)]);
                    pts.push([bx0 + sgn * (2 * c), y0 + dir * H]);
                    pts.push([bx1 - sgn * (2 * c), y0 + dir * H]);
                    pts.push([bx1 - sgn * c, y0 + dir * (H - c)]);
                    pts.push([bx1 - sgn * c, y0 + dir * c]);
                    pts.push([bx1, y0]);
                  }
                  pts.push([seg.x2, y0]);
                } else {
                  const sgn = seg.y2 >= seg.y1 ? 1 : -1;
                  const x0 = seg.x1;
                  pts.push([x0, seg.y1]);
                  for (let b = 0; b < numBumps; b++) {
                    const by0 = seg.y1 + sgn * (lead + b * bumpW);
                    const by1 = by0 + sgn * bumpW;
                    const c = chamfer;
                    pts.push([x0, by0]);
                    pts.push([x0 + dir * c, by0 + sgn * c]);
                    pts.push([x0 + dir * (H - c), by0 + sgn * c]);
                    pts.push([x0 + dir * H, by0 + sgn * (2 * c)]);
                    pts.push([x0 + dir * H, by1 - sgn * (2 * c)]);
                    pts.push([x0 + dir * (H - c), by1 - sgn * c]);
                    pts.push([x0 + dir * c, by1 - sgn * c]);
                    pts.push([x0, by1]);
                  }
                  pts.push([x0, seg.y2]);
                }

                for (let k = 0; k < pts.length - 1; k++) {
                  const [ax, ay] = pts[k];
                  const [bx, by] = pts[k + 1];
                  if (Math.hypot(bx - ax, by - ay) < 0.2) continue;
                  await eda.pcb_PrimitiveLine.create(shortNet, seg.layer, ax, ay, bx, by, seg.width, false);
                }

                // Commit BEFORE running DRC so checkDetailed inspects live committed geometry
                if (gid) {
                  await eda.pcb_Document.commitCommandGroup(gid);
                  committed = true;
                }

                const newP = Number(await eda.pcb_Net.getNetLength(pNet) || 0);
                const newN = Number(await eda.pcb_Net.getNetLength(nNet) || 0);
                const newSkew = Math.abs(newP - newN);
                const afterDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                const afterClrErrs = (afterDrc?.violations || []).filter((v) => v.errorType !== 'Differential Pair Error').length;
                const afterDiffErrs = (afterDrc?.violations || []).filter((v) => v.errorType === 'Differential Pair Error').length;

                if (afterClrErrs <= baseClearanceErrs && afterDiffErrs === 0 && newSkew <= targetSkewMil) {
                  tunedSuccess = true;
                  diffTuneResults.push({
                    pair: dp.name,
                    tuned: true,
                    shortNet,
                    bumps: numBumps,
                    heightMil: +H.toFixed(1),
                    dir,
                    leadMil: +lead.toFixed(1),
                    skewBeforeMil: +diffMil.toFixed(2),
                    skewAfterMil: +newSkew.toFixed(2),
                    afterClrErrs,
                    afterDiffErrs,
                  });
                  break;
                } else {
                  await eda.pcb_Document.undoLastCommandGroup();
                }
              } catch (e) {
                try {
                  if (committed) await eda.pcb_Document.undoLastCommandGroup();
                  else if (gid) await eda.pcb_Document.rollbackCommandGroup(gid);
                } catch (_) {}
              }
            }
          }
        }
      }
      if (!tunedSuccess) {
        diffTuneResults.push({ pair: dp.name, tuned: false, skewBeforeMil: +diffMil.toFixed(2), reason: 'no_clearance_free_meander_found' });
      }
    }
  } catch (err) {
    diffTuneResults.push({ error: String(err) });
  }
}

// 5. Multi-layer GND copper pours (ensure every requested pour layer has a built GND copper pour)
const pourResults = [];
if (routerMode !== 'export_dsn' && pourPolygonMil && Array.isArray(pourPolygonMil) && pourPolygonMil.length >= 4) {
  try {
    const existingPours = (await eda.pcb_PrimitivePour.getAll()) || [];
    const coveredLayers = new Set(existingPours.map((p) => p.getState_Layer ? p.getState_Layer() : -1));
    const polyObj = eda.pcb_MathPolygon.createPolygon(pourPolygonMil);
    for (const lid of pourLayers) {
      if (coveredLayers.has(lid)) {
        pourResults.push({ layerId: lid, ok: true, source: 'engine_pour' });
        continue;
      }
      try {
        const created = await eda.pcb_PrimitivePour.create(
          'GND',
          lid,
          polyObj,
          'solid',
          false,
          `ZHIBU_GND_L${lid}`,
          0,
          10,
          false
        );
        pourResults.push({ layerId: lid, ok: Boolean(created), source: 'explicit_pour' });
      } catch (e) {
        pourResults.push({ layerId: lid, ok: false, error: String(e) });
      }
    }
    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  } catch (err) {
    pourResults.push({ layerId: -1, ok: false, error: String(err) });
  }
}

// 6. Save PCB to disk and allow persistence to settle
const saved = await eda.pcb_Document.save();
await new Promise((r) => setTimeout(r, 2000));

return {
  modifiedCount,
  applyErrors,
  initialRatlines,
  routingInfo,
  diffTuneResults,
  pourResults,
  saved: Boolean(saved),
};
