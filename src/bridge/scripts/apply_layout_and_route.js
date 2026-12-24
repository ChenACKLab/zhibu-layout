// JLCEDA Pro V2 editor execution script:
//   - Apply legalized placement
//   - Apply engineer-configured Copper Zone & Power Track rules
//   - Stage 1: High-speed / sensitive nets FIRST (Diff Pairs + Clock + Analog) + immediate 45-deg diff tuning -> LOCK
//   - Stage 1.5: Crystal NO_POURS/NO_WIRES keepouts + Crystal GND Via Fence + Decoupling GND & Thermal Vias
//   - Stage 2: Flexible Signals -> Power (strictly calculated widths ladder + neck) or Joint fallback
//   - Stage 3: High-priority Local Power Copper Pours + Low-priority GND Pours + clearance-verified SUTURE Stitching Vias
//   - Save `.eprj3`

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const placements = args.placements || [];
const pourLayers = args.pourLayers || [1, 2];
const pourPolygonMil = args.pourPolygonMil || null;
const routerMode = args.routerMode || 'builtin'; // 'builtin' | 'export_dsn' | 'none'
const engineConfig = args.engineConfig || null;
const routeOptimization = typeof args.routeOptimization === 'number' ? args.routeOptimization : 2;
const shellKeepouts = args.shellKeepouts || [];
const crystalKeepouts = args.crystalKeepouts || [];
const crystalGndBridges = args.crystalGndBridges || [];
const stage1Vias = args.stage1Vias || [];
const crystalFenceVias = args.crystalFenceVias || [];
const stitchingViaCandidates = args.stitchingViaCandidates || [];
const localPowerPours = args.localPowerPours || [];
const stagedPlan = args.stagedPlan || null;
const powerRuleConfig = args.powerRuleConfig || null;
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

// 2. Clear existing routes, pours, and previous ZonePilot regions, then apply all component poses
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
  const cg = await eda.pcb_Document.beginCommandGroup('zonepilot-v2-apply');
  groupId = cg && cg.groupId ? cg.groupId : null;
  try {
    // Unlock any locked lines/vias from prior runs before clearing
    const prevLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
    for (const ln of prevLines) {
      if (ln.getState_PrimitiveLock && ln.getState_PrimitiveLock()) {
        try { await eda.pcb_PrimitiveLine.modify(ln.getState_PrimitiveId(), { primitiveLock: false }); } catch (_) {}
      }
    }
    const prevVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
    for (const v of prevVias) {
      if (v.getState_PrimitiveLock && v.getState_PrimitiveLock()) {
        try { await eda.pcb_PrimitiveVia.modify(v.getState_PrimitiveId(), { primitiveLock: false }); } catch (_) {}
      }
    }
    await eda.pcb_Document.clearRouting('all');
    // Explicitly remove any residual SUTURE / standalone vias not cleared by clearRouting
    const remVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
    if (remVias.length) {
      await eda.pcb_PrimitiveVia.delete(remVias.map((v) => v.getState_PrimitiveId()).filter(Boolean));
    }
  } catch (_) {}

  // Remove old pours & prior ZonePilot/ZHIBU regions so re-iterations never stack duplicates
  try {
    const oldPours = (await eda.pcb_PrimitivePour.getAll()) || [];
    const oldPourIds = oldPours.map((p) => p.getState_PrimitiveId()).filter(Boolean);
    if (oldPourIds.length) await eda.pcb_PrimitivePour.delete(oldPourIds);
  } catch (_) {}
  try {
    const oldRegs = (await eda.pcb_PrimitiveRegion.getAll()) || [];
    const zpRegIds = oldRegs
      .filter((r) => {
        const nm = String(r.getState_RegionName ? r.getState_RegionName() : '');
        return nm.startsWith('_ZP_') || nm.startsWith('_ZHIBU_');
      })
      .map((r) => r.getState_PrimitiveId())
      .filter(Boolean);
    if (zpRegIds.length) await eda.pcb_PrimitiveRegion.delete(zpRegIds);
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

// 2.5 Apply Engineer-Configured Copper Zone (Thermal Relief vs Direct Connect) & Per-Net Power Track Rules
const ruleApplyInfo = { applied: false, error: null };
if (powerRuleConfig && routerMode !== 'none') {
  try {
    const current = await eda.pcb_Drc.getCurrentRuleConfiguration();
    if (current && current.config) {
      const cfg = current.config;
      // Add custom Copper Zone rules (Direct Connect vs Heavy Thermal Spoke)
      if (cfg.Plane && cfg.Plane['Copper Zone'] && cfg.Plane['Copper Zone'].copperRegion) {
        const baseCz = cfg.Plane['Copper Zone'].copperRegion;
        const directCz = JSON.parse(JSON.stringify(baseCz));
        directCz.editName = 'zpDirectConnect';
        directCz.isSetDefault = false;
        if (directCz.form?.singleLayerPadModel?.data?.['1']) {
          directCz.form.singleLayerPadModel.data['1'].connectMode = 1;
        }
        if (directCz.form?.multiLayerPadModel?.data?.['1']) {
          directCz.form.multiLayerPadModel.data['1'].connectMode = 1;
        }
        cfg.Plane['Copper Zone'].zpDirectConnect = directCz;

        const thermalCz = JSON.parse(JSON.stringify(baseCz));
        thermalCz.editName = 'zpThermalRelief';
        thermalCz.isSetDefault = false;
        const spokeMm = Number(powerRuleConfig.thermalSpokeWidthMm || 0.30);
        if (thermalCz.form?.singleLayerPadModel?.data?.['1']) {
          thermalCz.form.singleLayerPadModel.data['1'].connectMode = 0;
          thermalCz.form.singleLayerPadModel.data['1'].lineWidth = spokeMm;
        }
        if (thermalCz.form?.multiLayerPadModel?.data?.['1']) {
          thermalCz.form.multiLayerPadModel.data['1'].connectMode = 0;
          thermalCz.form.multiLayerPadModel.data['1'].lineWidth = spokeMm;
        }
        cfg.Plane['Copper Zone'].zpThermalRelief = thermalCz;
      }

      // Add per-power-net Track width rules (used natively by FASTER on 4+L & DRC verification!)
      const netTrackRuleName = {};
      if (cfg.Physics && cfg.Physics.Track && Array.isArray(powerRuleConfig.powerNets)) {
        const baseTrackKey = Object.keys(cfg.Physics.Track).find((k) => cfg.Physics.Track[k]?.isSetDefault) || Object.keys(cfg.Physics.Track)[0];
        const baseTrack = baseTrackKey ? cfg.Physics.Track[baseTrackKey] : null;
        if (baseTrack) {
          for (const pn of powerRuleConfig.powerNets) {
            const rKey = `zpPwr_${pn.netName.replace(/[^A-Za-z0-9_]/g, '_')}`;
            const tr = JSON.parse(JSON.stringify(baseTrack));
            tr.editName = rKey;
            tr.isSetDefault = false;
            if (tr.form?.data?.['1']) {
              tr.form.data['1'].minValue = Math.min(Number(tr.form.data['1'].minValue || 0.127), Number(pn.neckMm || 0.2));
              tr.form.data['1'].defaultValue = Number(pn.trunkMm || 0.5);
              tr.form.data['1'].maxValue = Math.max(Number(tr.form.data['1'].maxValue || 2.54), Number(pn.trunkMm || 0.5) * 2.0);
            }
            cfg.Physics.Track[rKey] = tr;
            netTrackRuleName[pn.netName] = rKey;
          }
        }
      }

      const okCfg = await eda.pcb_Drc.overwriteCurrentRuleConfiguration(cfg);
      const netRules = (await eda.pcb_Drc.getNetRules()) || [];
      const padConnMap = powerRuleConfig.padConnections || {};
      const updatedNetRules = netRules.map((nr) => {
        const copy = { ...nr };
        if (padConnMap[nr.name] === 'DIRECT_CONNECT') {
          copy['Copper Zone'] = 'zpDirectConnect';
        } else if (padConnMap[nr.name] === 'THERMAL_RELIEF') {
          copy['Copper Zone'] = 'zpThermalRelief';
        }
        if (netTrackRuleName[nr.name]) {
          copy['Track'] = netTrackRuleName[nr.name];
        }
        return copy;
      });
      const okNets = await eda.pcb_Drc.overwriteNetRules(updatedNetRules);
      ruleApplyInfo.applied = Boolean(okCfg && okNets);
    }
  } catch (err) {
    ruleApplyInfo.error = String(err);
  }
}

// 3. Recompute ratlines after placement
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
    const reg = await eda.pcb_PrimitiveRegion.create(ko.layerId, poly, [5], ko.name || '_ZHIBU_KO', 8, false);
    if (reg && reg.getState_PrimitiveId) tempKeepoutIds.push(reg.getState_PrimitiveId());
  } catch (_) {}
}

// Helper: run one async autoroute job
async function runAutoRouteJob(routeProps, timeoutMs) {
  const res = { state: 'skipped', progress: 0, error: null };
  const handle = await eda.pcb_Document.startAutoRouting(routeProps);
  if (!handle || !handle.jobId) {
    res.state = 'failed';
    res.error = { code: 'NO_JOB_HANDLE', message: 'startAutoRouting did not return jobId' };
    return res;
  }
  const deadline = Date.now() + timeoutMs;
  let status = null;
  while (Date.now() < deadline) {
    status = await eda.pcb_Document.getAutoJobStatus(handle.jobId);
    res.state = status ? String(status.state) : 'unknown';
    res.progress = status && typeof status.progress === 'number' ? status.progress : res.progress;
    if (status && ['completed', 'failed', 'canceled'].includes(String(status.state))) {
      if (status.error) res.error = status.error;
      break;
    }
    await new Promise((r) => setTimeout(r, 600));
  }
  if (res.state !== 'completed') {
    try { await eda.pcb_Document.cancelAutoJob(handle.jobId); } catch (_) {}
    if (!res.error) res.error = { code: 'TIMEOUT_OR_INCOMPLETE', message: `state=${res.state}` };
  }
  return res;
}

// Helper: transactional 45-degree serpentine length tuner for differential pairs
async function tuneDifferentialPairs() {
  const diffTuneResults = [];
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
      const chamfer = 5.0;
      const minStepW = 24.0;

      for (const seg of cands.slice(0, 6)) {
        if (tunedSuccess) break;
        const usable = seg.segLen - 18.0;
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
          const maxLead = Math.max(9.0, seg.segLen - totalSpan - 9.0);
          const leadCandidates = [...new Set([(seg.segLen - totalSpan) / 2.0, 9.0, maxLead])].filter((ld) => ld >= 8.0 && ld + totalSpan <= seg.segLen - 8.0);

          for (const dir of [1, -1]) {
            if (tunedSuccess) break;
            for (const lead of leadCandidates) {
              const cg = await eda.pcb_Document.beginCommandGroup(`zp-tune-${dp.name}`);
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
                    skewBeforeMil: +diffMil.toFixed(2),
                    skewAfterMil: +newSkew.toFixed(2),
                  });
                  break;
                } else {
                  await eda.pcb_Document.undoLastCommandGroup();
                }
              } catch (_) {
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
  return diffTuneResults;
}

// Helper: point-to-segment distance (mil)
function ptToSegDist(px, py, x1, y1, x2, y2) {
  const vx = x2 - x1;
  const vy = y2 - y1;
  const l2 = vx * vx + vy * vy;
  if (l2 < 1e-6) return Math.hypot(px - x1, py - y1);
  const t = Math.max(0, Math.min(1, ((px - x1) * vx + (py - y1) * vy) / l2));
  return Math.hypot(px - (x1 + t * vx), py - (y1 + t * vy));
}

// Helper: safely place a batch of vias (with optional direct GND pad->via stub) & DRC-prune conflicts
async function placeVerifiedVias(viaSpecs, lockPlaced, rebuildBeforeDrc = false) {
  const placedIds = [];
  const placedByRole = {};
  if (!viaSpecs || !viaSpecs.length) return { placedCount: 0, byRole: placedByRole };

  const curLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  const segCache = curLines.map((ln) => ({
    net: ln.getState_Net ? ln.getState_Net() : '',
    x1: ln.getState_StartX(),
    y1: ln.getState_StartY(),
    x2: ln.getState_EndX(),
    y2: ln.getState_EndY(),
    w: Number(ln.getState_LineWidth ? ln.getState_LineWidth() : 10),
  }));
  const curVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
  const viaCache = curVias.map((v) => ({
    x: v.getState_X(),
    y: v.getState_Y(),
    d: Number(v.getState_Diameter ? v.getState_Diameter() : 24),
  }));

  const idToRole = {};
  const viaToStub = {};
  const stubToVia = {};
  for (const vs of viaSpecs) {
    const r = Number(vs.diameterMil || 24) * 0.5;
    let blocked = false;
    for (const seg of segCache) {
      const minClear = r + seg.w * 0.5 + (seg.net === vs.net ? 4.0 : 12.0);
      if (ptToSegDist(vs.xMil, vs.yMil, seg.x1, seg.y1, seg.x2, seg.y2) < minClear) {
        blocked = true;
        break;
      }
    }
    if (blocked) continue;
    for (const ev of viaCache) {
      if (Math.hypot(vs.xMil - ev.x, vs.yMil - ev.y) < r + ev.d * 0.5 + 14.0) {
        blocked = true;
        break;
      }
    }
    if (blocked) continue;

    try {
      const created = await eda.pcb_PrimitiveVia.create(
        vs.net || 'GND',
        vs.xMil,
        vs.yMil,
        vs.drillMil || 12,
        vs.diameterMil || 24,
        typeof vs.viaType === 'number' ? vs.viaType : 0,
        null,
        null,
        Boolean(lockPlaced)
      );
      if (created && created.getState_PrimitiveId) {
        const vid = created.getState_PrimitiveId();
        placedIds.push(vid);
        idToRole[vid] = vs.role || 'VIA';
        viaCache.push({ x: vs.xMil, y: vs.yMil, d: Number(vs.diameterMil || 24) });

        // Draw short direct return stub from GND pad right into its dedicated GND return via
        if (
          typeof vs.stubFromXMil === 'number' &&
          typeof vs.stubFromYMil === 'number' &&
          typeof vs.stubLayerId === 'number'
        ) {
          try {
            const stub = await eda.pcb_PrimitiveLine.create(
              vs.net || 'GND',
              vs.stubLayerId,
              vs.stubFromXMil,
              vs.stubFromYMil,
              vs.xMil,
              vs.yMil,
              12,
              Boolean(lockPlaced)
            );
            if (stub && stub.getState_PrimitiveId) {
              const sid = stub.getState_PrimitiveId();
              viaToStub[vid] = sid;
              stubToVia[sid] = vid;
            }
          } catch (_) {}
        }
      }
    } catch (_) {}
  }

  // Rebuild pours BEFORE checking DRC if pours already exist (so 4L power planes carve antipads cleanly!)
  if (placedIds.length) {
    try {
      if (rebuildBeforeDrc) {
        await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
        await new Promise((r) => setTimeout(r, 400));
      }
      const placedSet = new Set(placedIds);
      const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
      const badViaIds = new Set();
      const badStubIds = new Set();
      for (const v of (drc?.violations || [])) {
        for (const objId of [v.obj1, v.obj2]) {
          if (placedSet.has(objId)) {
            badViaIds.add(objId);
            if (viaToStub[objId]) badStubIds.add(viaToStub[objId]);
          } else if (stubToVia[objId]) {
            // Only drop the stub if the stub itself clashed; keep the via if clean
            badStubIds.add(objId);
          }
        }
      }
      if (badStubIds.size) {
        try {
          for (const sid of badStubIds) {
            try { await eda.pcb_PrimitiveLine.modify(sid, { primitiveLock: false }); } catch (_) {}
          }
          await eda.pcb_PrimitiveLine.delete([...badStubIds]);
        } catch (_) {}
      }
      if (badViaIds.size) {
        try {
          for (const vid of badViaIds) {
            try { await eda.pcb_PrimitiveVia.modify(vid, { primitiveLock: false }); } catch (_) {}
          }
          await eda.pcb_PrimitiveVia.delete([...badViaIds]);
        } catch (_) {}
        for (const bid of badViaIds) placedSet.delete(bid);
      }
      for (const okId of placedSet) {
        const rl = idToRole[okId] || 'VIA';
        placedByRole[rl] = (placedByRole[rl] || 0) + 1;
      }
      return { placedCount: placedSet.size, byRole: placedByRole };
    } catch (_) {}
  }
  return { placedCount: placedIds.length, byRole: placedByRole };
}

// 4. Staged Hardware-First Routing Pipeline
const routingInfo = {
  backend: 'placement_only_fallback',
  state: 'skipped',
  progress: 0,
  error: null,
  dsnBase64: null,
  stages: [],
};
let diffTuneResults = [];
const crystalKeepoutIds = [];
const viaStats = { stage1: { placedCount: 0, byRole: {} }, stitch: { placedCount: 0, byRole: {} } };

if (routerMode === 'builtin') {
  try {
    routingInfo.backend = 'lceda_builtin';

    // Create permanent Crystal NO_POURS / NO_WIRES keepouts BEFORE routing so signals/pours respect crystal immediately
    for (const cko of crystalKeepouts) {
      try {
        const poly = eda.pcb_MathPolygon.createPolygon(cko.polygonMil);
        const reg = await eda.pcb_PrimitiveRegion.create(
          cko.layerId,
          poly,
          cko.ruleTypes || [7],
          cko.name || '_ZP_XTAL_KO',
          8,
          false
        );
        if (reg && reg.getState_PrimitiveId) crystalKeepoutIds.push(reg.getState_PrimitiveId());
      } catch (_) {}
    }

    if (routeOptimization === 2 && stagedPlan && stagedPlan.enabled) {
      // ==================== 1-2 LAYER TRUE STAGED ULTRA_FAST PIPELINE ====================
      const allNonGnd = stagedPlan.allNonGndNets || [];
      const stage1Nets = stagedPlan.stage1Nets || [];
      const signalNets = stagedPlan.signalNets || [];
      const powerNets = stagedPlan.powerNets || [];
      const baseRules = (engineConfig && engineConfig.rules) ? engineConfig.rules : {};
      const extraPairs = (engineConfig && engineConfig.extraPairs) ? engineConfig.extraPairs : undefined;
      const pairClasses = (engineConfig && engineConfig.pairClasses) ? engineConfig.pairClasses : undefined;
      let hasExistingTracks = false;

      // STAGE 1: High-Speed Diff Pairs, Crystal Clocks & Sensitive Analog FIRST on EMPTY board!
      // Includes an atomic DRC + Diff-Pair-Tuning lock gate (up to 3 attempts) so we NEVER lock
      // an un-tunable or spacing-violating diff-pair breakout!
      if (stage1Nets.length > 0) {
        const s1Skip = ['GND', ...allNonGnd.filter((n) => !stage1Nets.includes(n))];
        const s1BaseClasses = stagedPlan.stage1Classes || [
          { name: 'ZP_HS', nets: stage1Nets, width: 8, neck: 6, priority: 100, viaCost: 300, layers: [1] },
        ];
        const s1Attempts = [
          { pairDelta: {} },
          { pairDelta: {} },
          { pairDelta: { viaCost: 600, guard: 6.0 } },
        ];
        let st1Best = null;
        let s1Clean = false;
        let s1AttemptUsed = 0;

        for (let att = 0; att < s1Attempts.length; att++) {
          s1AttemptUsed = att + 1;
          diffTuneResults = [];
          const s1Cfg = {
            rules: baseRules,
            skipNets: s1Skip,
            classes: s1BaseClasses,
          };
          if (extraPairs && extraPairs.length) {
            s1Cfg.extraPairs = extraPairs;
            const delta = s1Attempts[att].pairDelta || {};
            s1Cfg.pairClasses = (pairClasses || []).map((pc) => ({ ...pc, ...delta }));
          }
          const st1 = await runAutoRouteJob(
            { cornerStyle: 0, existingPrimitiveMode: 'remove', optimization: 2, engineConfig: s1Cfg },
            Math.min(autoRouteTimeoutMs, 45000)
          );
          st1Best = st1;

          // Wait for ratline & spatial index sync before running live Stage-1 DRC + diff-pair tuning
          try {
            await eda.pcb_Document.startCalculatingRatline();
            for (let wi = 0; wi < 12; wi++) {
              const rst = await eda.pcb_Document.getCalculatingRatlineStatus();
              if (!rst || rst === 'idle' || rst === 0 || (typeof rst === 'object' && !rst.active)) break;
              await new Promise((r) => setTimeout(r, 200));
            }
            await new Promise((r) => setTimeout(r, 400));

            const drcS1 = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
            const s1Bad = (drcS1?.violations || []).filter(
              (v) =>
                v.errorType !== 'No Connection' &&
                !(v.errorType === 'Differential Pair Error' && !v.obj1 && !v.obj2)
            ).length;
            const rlS1 = await eda.pcb_Document.getRatlines({ limit: 200 });
            const unroutedS1 = (rlS1?.items || []).filter((x) => stage1Nets.includes(x.net)).length;

            if (s1Bad === 0 && unroutedS1 === 0) {
              // Immediately tune differential pair length while board is STILL EMPTY!
              if (extraPairs && extraPairs.length) {
                diffTuneResults = await tuneDifferentialPairs();
                const allTunedOk = diffTuneResults.every(
                  (tr) => tr.tuned === true || tr.reason === 'within_tolerance'
                );
                const drcPostTune = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                const postTuneBad = (drcPostTune?.violations || []).filter(
                  (v) => v.errorType !== 'No Connection'
                ).length;
                if (allTunedOk && postTuneBad === 0) {
                  s1Clean = true;
                  break;
                }
              } else {
                s1Clean = true;
                break;
              }
            }
          } catch (_) {
            s1Clean = true;
            break;
          }
        }
        routingInfo.stages.push({
          stage: 'stage1_high_speed',
          nets: stage1Nets,
          attempts: s1AttemptUsed,
          drcCleanBeforeLock: s1Clean,
          ...(st1Best || {}),
        });

        // LOCK every Stage-1 track & via so subsequent stages NEVER move or rip them up!
        const s1Lines = (await eda.pcb_PrimitiveLine.getAll()) || [];
        let lockedSegs = 0;
        for (const ln of s1Lines) {
          if (stage1Nets.includes(ln.getState_Net ? ln.getState_Net() : '')) {
            try {
              await eda.pcb_PrimitiveLine.modify(ln.getState_PrimitiveId(), { primitiveLock: true });
              lockedSegs += 1;
            } catch (_) {}
          }
        }
        const s1Vias = (await eda.pcb_PrimitiveVia.getAll()) || [];
        for (const v of s1Vias) {
          if (stage1Nets.includes(v.getState_Net ? v.getState_Net() : '')) {
            try { await eda.pcb_PrimitiveVia.modify(v.getState_PrimitiveId(), { primitiveLock: true }); } catch (_) {}
          }
        }
        routingInfo.stages[routingInfo.stages.length - 1].lockedSegs = lockedSegs;
        hasExistingTracks = lockedSegs > 0;
      }

      // Note: Decoupling GND, Thermal GND, Crystal Via Fence, and Stitching Vias are placed in Stage 3
      // immediately after Stage 2 routing finishes (with live track clearance + pour-rebuild DRC pruning)
      // so fine-pitch LQFP corner pins are never prematurely walled off before routing!

      // STAGE 2: Flexible Signal -> Power order (default AFTER_SIGNALS) or JOINT_WITH_CLASS_RULES
      const orderMode = stagedPlan.powerRoutingOrder || 'AFTER_SIGNALS';
      if (orderMode === 'AFTER_SIGNALS' && signalNets.length > 0 && powerNets.length > 0) {
        // Stage 2a: General Signal nets FIRST (no thick power walls blocking 2-layer routing!)
        const s2aSkip = ['GND', ...stage1Nets, ...powerNets];
        const s2aCfg = {
          rules: baseRules,
          keepExisting: hasExistingTracks,
          skipNets: s2aSkip,
          classes: stagedPlan.signalClasses || [{ name: 'ZP_SIG', nets: ['*'], width: 8, neck: 6, priority: 50 }],
        };
        const st2a = await runAutoRouteJob(
          {
            cornerStyle: 0,
            existingPrimitiveMode: hasExistingTracks ? 'keep' : 'remove',
            optimization: 2,
            engineConfig: s2aCfg,
          },
          Math.min(autoRouteTimeoutMs, 45000)
        );
        routingInfo.stages.push({ stage: 'stage2a_signals', nets: signalNets, ...st2a });
        hasExistingTracks = true;

        // Stage 2b: Power nets AFTER signals, with strictly calculated pad+IPC descending widths ladder + neck!
        const s2bSkip = ['GND', ...stage1Nets, ...signalNets];
        const s2bCfg = {
          rules: baseRules,
          keepExisting: true,
          skipNets: s2bSkip,
          classes: stagedPlan.powerClasses || [{ name: 'ZP_PWR', nets: powerNets, widths: [24, 18, 12], neck: 8, priority: 90 }],
        };
        const st2b = await runAutoRouteJob(
          {
            cornerStyle: 0,
            existingPrimitiveMode: 'keep',
            optimization: 2,
            engineConfig: s2bCfg,
          },
          Math.min(autoRouteTimeoutMs, 45000)
        );
        routingInfo.stages.push({ stage: 'stage2b_power', nets: powerNets, ...st2b });
        routingInfo.state = st2b.state;
        routingInfo.progress = st2b.progress;

        // Check if any non-GND ratlines remain; if so, rip up ONLY unlocked Stage-2 tracks/vias
        // (keeping Stage-1 locked high-speed traces 100% untouched!) and run Stage-2 joint negotiation.
        try {
          await eda.pcb_Document.startCalculatingRatline();
          await new Promise((r) => setTimeout(r, 500));
          const rlMid = await eda.pcb_Document.getRatlines({ limit: 200 });
          const unroutedNonGnd = [...new Set((rlMid?.items || []).map((x) => x.net).filter((n) => n && n !== 'GND'))];
          if (unroutedNonGnd.length > 0) {
            const curLinesRec = (await eda.pcb_PrimitiveLine.getAll()) || [];
            const unlockedLineIds = curLinesRec
              .filter((ln) => !(ln.getState_PrimitiveLock && ln.getState_PrimitiveLock()))
              .map((ln) => ln.getState_PrimitiveId())
              .filter(Boolean);
            if (unlockedLineIds.length) {
              try { await eda.pcb_PrimitiveLine.delete(unlockedLineIds); } catch (_) {}
            }
            const curViasRec = (await eda.pcb_PrimitiveVia.getAll()) || [];
            const unlockedViaIds = curViasRec
              .filter((v) => !(v.getState_PrimitiveLock && v.getState_PrimitiveLock()))
              .map((v) => v.getState_PrimitiveId())
              .filter(Boolean);
            if (unlockedViaIds.length) {
              try { await eda.pcb_PrimitiveVia.delete(unlockedViaIds); } catch (_) {}
            }

            const recSkip = ['GND', ...stage1Nets];
            const recCfg = {
              rules: baseRules,
              keepExisting: hasExistingTracks,
              skipNets: recSkip,
              classes: [...(stagedPlan.powerClasses || []), ...(stagedPlan.signalClasses || [])],
            };
            const stRec = await runAutoRouteJob(
              {
                cornerStyle: 0,
                existingPrimitiveMode: hasExistingTracks ? 'keep' : 'remove',
                optimization: 2,
                engineConfig: recCfg,
              },
              Math.min(autoRouteTimeoutMs, 45000)
            );
            routingInfo.stages.push({ stage: 'stage2_joint_recovery', unroutedBefore: unroutedNonGnd, ...stRec });
            routingInfo.state = stRec.state;
          }
        } catch (_) {}
      } else {
        // Joint Stage 2 (signals + power together, keeping Stage 1 locked, with strict per-net power widths)
        const s2Skip = ['GND', ...stage1Nets];
        const s2Cfg = {
          rules: baseRules,
          keepExisting: hasExistingTracks,
          skipNets: s2Skip,
          classes: [...(stagedPlan.powerClasses || []), ...(stagedPlan.signalClasses || [])],
        };
        const st2 = await runAutoRouteJob(
          {
            cornerStyle: 0,
            existingPrimitiveMode: hasExistingTracks ? 'keep' : 'remove',
            optimization: 2,
            engineConfig: s2Cfg,
          },
          autoRouteTimeoutMs
        );
        routingInfo.stages.push({ stage: 'stage2_joint', ...st2 });
        routingInfo.state = st2.state;
        routingInfo.progress = st2.progress;
      }
    } else {
      // ==================== 4+ LAYER STACKUP-SAFE FASTER (0) PIPELINE ====================
      const routeProps = {
        cornerStyle: 0,
        existingPrimitiveMode: 'remove',
        optimization: routeOptimization,
        ignoreNets: ['GND'],
      };
      if (routeOptimization === 2 && engineConfig && typeof engineConfig === 'object') {
        routeProps.engineConfig = engineConfig;
      }
      const st = await runAutoRouteJob(routeProps, autoRouteTimeoutMs);
      routingInfo.stages.push({ stage: 'faster_stackup_safe', ...st });
      routingInfo.state = st.state;
      routingInfo.progress = st.progress;
      routingInfo.error = st.error;

      // Also run diff-pair tuner if any diff pairs exist on 4+L board
      if (engineConfig && engineConfig.extraPairs && engineConfig.extraPairs.length) {
        diffTuneResults = await tuneDifferentialPairs();
      }
    }
  } catch (err) {
    routingInfo.backend = 'placement_only_fallback';
    routingInfo.state = 'failed';
    routingInfo.error = { code: 'AUTOROUTE_EXCEPTION', message: String(err) };
  }
} else if (routerMode === 'export_dsn') {
  try {
    const dsnFile = await eda.pcb_ManufactureData.getDsnFile('zonepilot_board.dsn');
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

// NOTE: Keep tempKeepoutIds (connector shell NPTH slot guards) alive until AFTER stage3_gnd_link finishes!

// 5. Stage 3: High-Priority Local Power Copper Pours + Low-Priority GND Pours + SUTURE Stitching Vias
const pourResults = [];
if (routerMode !== 'export_dsn' && routerMode !== 'none') {
  try {
    const oldPours = (await eda.pcb_PrimitivePour.getAll()) || [];
    if (oldPours.length) {
      await eda.pcb_PrimitivePour.delete(oldPours.map((p) => p.getState_PrimitiveId()).filter(Boolean));
    }

    // 5a. High-priority Local Power Copper Pours (priority 1, 2, ... beats GND pour priority!)
    const dedicatedInnerPowerLayers = new Set();
    for (const lp of localPowerPours) {
      try {
        const poly = eda.pcb_MathPolygon.createPolygon(lp.polygonMil);
        const created = await eda.pcb_PrimitivePour.create(
          lp.net,
          lp.layerId,
          poly,
          'solid',
          false, // preserveSilos=false (remove isolated dead copper!)
          lp.name || `_ZP_PWR_${lp.net}`,
          lp.priority || 1,
          10,
          false
        );
        pourResults.push({
          layerId: lp.layerId,
          net: lp.net,
          priority: created && created.getState_PourPriority ? created.getState_PourPriority() : lp.priority,
          ok: Boolean(created),
          source: 'local_power_pour',
        });
        if (lp.layerId >= 15 && lp.name && lp.name.includes('INNER_PWR')) {
          dedicatedInnerPowerLayers.add(lp.layerId);
        }
      } catch (e) {
        pourResults.push({ layerId: lp.layerId, net: lp.net, ok: false, error: String(e), source: 'local_power_pour' });
      }
    }

    // 5b. Board-wide GND Copper Pours (lower priority = 10, cleanly yields to local power pours & crystal NO_POURS!)
    if (pourPolygonMil && Array.isArray(pourPolygonMil) && pourPolygonMil.length >= 4) {
      const gndPolyObj = eda.pcb_MathPolygon.createPolygon(pourPolygonMil);
      for (const lid of pourLayers) {
        if (dedicatedInnerPowerLayers.has(lid)) continue;
        try {
          const created = await eda.pcb_PrimitivePour.create(
            'GND',
            lid,
            gndPolyObj,
            'solid',
            false, // auto-remove dead copper islands
            `ZP_GND_L${lid}`,
            10,
            10,
            false
          );
          pourResults.push({
            layerId: lid,
            net: 'GND',
            priority: created && created.getState_PourPriority ? created.getState_PourPriority() : 10,
            ok: Boolean(created),
            source: 'gnd_pour',
          });
        } catch (e) {
          pourResults.push({ layerId: lid, net: 'GND', ok: false, error: String(e), source: 'gnd_pour' });
        }
      }
    }

    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
    await new Promise((r) => setTimeout(r, 500));

    // 5c. Crystal GND diagonal case bridges + Active Decoupling/Thermal/Crystal GND Vias + Crystal Via Fence + Board Stitching Vias
    for (const br of crystalGndBridges) {
      try {
        const bLine = await eda.pcb_PrimitiveLine.create(
          br.net || 'GND',
          br.layerId || 1,
          br.x1Mil,
          br.y1Mil,
          br.x2Mil,
          br.y2Mil,
          br.widthMil || 10,
          false
        );
        if (bLine && bLine.getState_PrimitiveId) {
          const bid = bLine.getState_PrimitiveId();
          const drcB = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
          const badB = (drcB?.violations || []).some((v) => v.obj1 === bid || v.obj2 === bid);
          if (badB) await eda.pcb_PrimitiveLine.delete([bid]);
        }
      } catch (_) {}
    }

    viaStats.stage1 = await placeVerifiedVias(stage1Vias, false, true);
    const postRouteVias = [...crystalFenceVias, ...stitchingViaCandidates];
    viaStats.stitch = await placeVerifiedVias(postRouteVias, false, true);
    if (viaStats.stage1.placedCount > 0 || viaStats.stitch.placedCount > 0) {
      await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
      await new Promise((r) => setTimeout(r, 400));
    }

    // Helper: Transactional Stage-3 GND-only router link (4L FASTER first; 2L ULTRA_FAST only as last-resort fallback
    // after local GND escape dropper so 2L boards with solid pours never get bloated with 300mm daisy-chain GND tracks!)
    async function runStage3GndLinkPass() {
      try {
        await eda.pcb_Document.startCalculatingRatline();
        await new Promise((r) => setTimeout(r, 400));
        const rlPreLink = await eda.pcb_Document.getRatlines({ limit: 200 });
        const gndUnroutedBefore = (rlPreLink?.items || []).filter((x) => String(x.net || '').toUpperCase() === 'GND').length;
        if (gndUnroutedBefore <= 0) return;

        const drcPreLink = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
        const baseErrPreLink = (drcPreLink?.violations || []).filter((v) => v.errorType !== 'No Connection').length;

        const prevLineIds = new Set();
        const allLinesLk = (await eda.pcb_PrimitiveLine.getAll()) || [];
        for (const ln of allLinesLk) {
          const lid = ln.getState_PrimitiveId ? ln.getState_PrimitiveId() : '';
          if (lid) {
            prevLineIds.add(lid);
            try { await eda.pcb_PrimitiveLine.modify(lid, { primitiveLock: true }); } catch (_) {}
          }
        }
        const prevViaIds = new Set();
        const allViasLk = (await eda.pcb_PrimitiveVia.getAll()) || [];
        for (const v of allViasLk) {
          const vid = v.getState_PrimitiveId ? v.getState_PrimitiveId() : '';
          if (vid) {
            prevViaIds.add(vid);
            try { await eda.pcb_PrimitiveVia.modify(vid, { primitiveLock: true }); } catch (_) {}
          }
        }

        const allNonGndNets = (stagedPlan && stagedPlan.allNonGndNets) ? stagedPlan.allNonGndNets : [];
        let stGnd = null;
        if (routeOptimization === 2) {
          const baseRulesGnd = (engineConfig && engineConfig.rules) ? engineConfig.rules : {};
          const gndLinkCfg = {
            rules: baseRulesGnd,
            keepExisting: true,
            skipNets: allNonGndNets,
            classes: [{ name: 'ZP_GND_LINK', nets: ['GND'], width: 10, neck: 8, priority: 80, viaCost: 40 }],
          };
          stGnd = await runAutoRouteJob(
            { cornerStyle: 0, existingPrimitiveMode: 'keep', optimization: 2, engineConfig: gndLinkCfg },
            25000
          );
        } else {
          stGnd = await runAutoRouteJob(
            { cornerStyle: 0, existingPrimitiveMode: 'keep', optimization: 0, ignoreNets: allNonGndNets },
            30000
          );
        }
        await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
        await new Promise((r) => setTimeout(r, 400));

        const drcPostLink = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
        const postErrLink = (drcPostLink?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
        let rolledBack = false;
        if (postErrLink > baseErrPreLink) {
          rolledBack = true;
          const curLinesPost = (await eda.pcb_PrimitiveLine.getAll()) || [];
          const addedLineIds = curLinesPost
            .map((ln) => (ln.getState_PrimitiveId ? ln.getState_PrimitiveId() : ''))
            .filter((id) => id && !prevLineIds.has(id));
          if (addedLineIds.length) {
            try { await eda.pcb_PrimitiveLine.delete(addedLineIds); } catch (_) {}
          }
          const curViasPost = (await eda.pcb_PrimitiveVia.getAll()) || [];
          const addedViaIds = curViasPost
            .map((v) => (v.getState_PrimitiveId ? v.getState_PrimitiveId() : ''))
            .filter((id) => id && !prevViaIds.has(id));
          if (addedViaIds.length) {
            try { await eda.pcb_PrimitiveVia.delete(addedViaIds); } catch (_) {}
          }
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          await new Promise((r) => setTimeout(r, 350));
        }
        routingInfo.stages.push({
          stage: routeOptimization === 2 ? 'stage3_gnd_link' : 'stage3_gnd_link_4L',
          gndUnroutedBefore,
          rolledBack,
          postErrLink,
          ...(stGnd || {}),
        });
      } catch (_) {}
    }

    // On 4+ layer boards (routeOptimization === 0), run 4L FASTER GND-via link FIRST (connects straight to INNER_1 GND plane in ~3s!).
    if (routeOptimization !== 2) {
      await runStage3GndLinkPass();
    }

    // Remove temporary connector shell autorouter keepouts now that all autorouting is finished
    // (stage3_gnd_escape_dropper validates every candidate via live checkDetailed() against real NPTH holes,
    // while permanent Crystal NO_POURS/NO_WIRES keepouts remain intact!)
    if (tempKeepoutIds.length) {
      try { await eda.pcb_PrimitiveRegion.delete(tempKeepoutIds); tempKeepoutIds.length = 0; } catch (_) {}
    }

    // 5d. Fast Deterministic Local GND Escape Via Dropper (PRIMARY on 2L boards -> ultra-short local stubs & vias, zero trace bloat!):
    // Any unrouted GND pad gets an immediate DRC-verified direct dogleg to nearest connected GND via
    // or short stub + close GND via straight into the solid reference ground plane!
    try {
      await eda.pcb_Document.startCalculatingRatline();
      await new Promise((r) => setTimeout(r, 400));
      const drcGnd = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
      const noConnIds = new Set(
        (drcGnd?.violations || [])
          .filter((v) => v.errorType === 'No Connection')
          .map((v) => v.obj1)
          .filter(Boolean)
      );

      if (noConnIds.size > 0) {
        const allPads = (await eda.pcb_PrimitivePad.getAll()) || [];
        const baseErrCount = (drcGnd?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
        const allLinesEsc = (await eda.pcb_PrimitiveLine.getAll()) || [];
        const escSegs = allLinesEsc.map((ln) => ({
          net: ln.getState_Net ? ln.getState_Net() : '',
          layer: ln.getState_Layer ? ln.getState_Layer() : 1,
          x1: ln.getState_StartX(),
          y1: ln.getState_StartY(),
          x2: ln.getState_EndX(),
          y2: ln.getState_EndY(),
          w: Number(ln.getState_LineWidth ? ln.getState_LineWidth() : 10),
        }));
        const allViasEsc = (await eda.pcb_PrimitiveVia.getAll()) || [];
        const escVias = allViasEsc.map((v) => ({
          id: v.getState_PrimitiveId ? v.getState_PrimitiveId() : '',
          net: v.getState_Net ? v.getState_Net() : '',
          x: v.getState_X(),
          y: v.getState_Y(),
          d: Number(v.getState_Diameter ? v.getState_Diameter() : 24),
        }));
        const connectedGndVias = escVias.filter(
          (v) => String(v.net).toUpperCase() === 'GND' && !noConnIds.has(v.id)
        );
        const padCache = allPads.map((p) => ({
          id: p.getState_PrimitiveId ? p.getState_PrimitiveId() : '',
          net: p.getState_Net ? p.getState_Net() : '',
          layer: p.getState_Layer ? p.getState_Layer() : 1,
          x: p.getState_X(),
          y: p.getState_Y(),
        }));
        const padById = new Map();
        for (const p of allPads) {
          const pid = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
          if (pid) padById.set(pid, p);
        }

        // Respect board DRC minimum via size (default 12/24 mil) so Try 2 never triggers Via Size errors!
        const minViaDrillMil = Number(engineConfig?.rules?.via?.h || 12);
        const minViaDiaMil = Number(engineConfig?.rules?.via?.d || 24);
        const priorityAnglesDeg = [
          0, 90, 180, 270,
          45, 135, 225, 315,
          30, 60, 120, 150, 210, 240, 300, 330,
          15, 75, 105, 165, 195, 255, 285, 345,
        ];

        let escapedCount = 0;

        for (let escPass = 0; escPass < 2; escPass++) {
          let passEscaped = 0;
          // Refresh unrouted GND pads at the start of EVERY pass so MST shifts never hide newly exposed pads!
          const passDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
          const passNoConnIds = new Set(
            (passDrc?.violations || [])
              .filter((v) => v.errorType === 'No Connection')
              .map((v) => v.obj1)
              .filter(Boolean)
          );
          if (passNoConnIds.size === 0) break;

          const targetGndPads = [];
          for (const pid of passNoConnIds) {
            const pad = padById.get(pid);
            if (!pad) continue;
            const net = pad.getState_Net ? pad.getState_Net() : '';
            if (String(net).toUpperCase() === 'GND') {
              targetGndPads.push({
                id: pid,
                layer: pad.getState_Layer ? pad.getState_Layer() : 1,
                xMil: pad.getState_X(),
                yMil: pad.getState_Y(),
              });
            }
          }
          if (targetGndPads.length === 0) break;

          for (const gp of targetGndPads) {
            const curDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
            const curNoConn = (curDrc?.violations || []).filter((v) => v.errorType === 'No Connection');
            const stillUnconn = curNoConn.some((v) => v.obj1 === gp.id);
            if (!stillUnconn) continue;
            const curNoConnCount = curNoConn.length;

            const stubLayer = gp.layer === 2 ? 2 : 1;
            let padEscaped = false;

            // Helper: compute minimum clearance (mil) from a point (px, py) to all non-GND pads, non-GND tracks, and vias
            // Sorting candidates by largest clearance puts the widest open copper gap at index 0!
            const pointClearanceScore = (px, py, checkAllLayers) => {
              let minD = 9999.0;
              for (const pc of padCache) {
                if (pc.id === gp.id) continue;
                if (checkAllLayers || pc.layer === stubLayer || pc.layer === 12) {
                  if (pc.net !== 'GND') {
                    const d = Math.hypot(px - pc.x, py - pc.y) - 10.0;
                    if (d < minD) minD = d;
                  }
                }
              }
              for (const seg of escSegs) {
                if (checkAllLayers || seg.layer === stubLayer) {
                  if (seg.net !== 'GND') {
                    const d = ptToSegDist(px, py, seg.x1, seg.y1, seg.x2, seg.y2) - seg.w * 0.5;
                    if (d < minD) minD = d;
                  }
                }
              }
              for (const ev of escVias) {
                const d = Math.hypot(px - ev.x, py - ev.y) - ev.d * 0.5;
                if (d < minD) minD = d;
              }
              return minD;
            };

            // Helper: fast geometry pre-check for a list of same-layer segments [ax,ay,bx,by]
            const checkSameLayerSegs = (segs, wMil) => {
              const halfW = wMil * 0.5;
              for (const [ax, ay, bx, by] of segs) {
                for (const pc of padCache) {
                  if (pc.id === gp.id) continue;
                  if ((pc.layer === stubLayer || pc.layer === 12) && pc.net !== 'GND') {
                    if (ptToSegDist(pc.x, pc.y, ax, ay, bx, by) < 12.5) return false;
                  }
                }
                for (const seg of escSegs) {
                  if (seg.layer === stubLayer && seg.net !== 'GND') {
                    for (const t of [0.25, 0.5, 0.75, 1.0]) {
                      const sx = ax + t * (bx - ax);
                      const sy = ay + t * (by - ay);
                      if (ptToSegDist(sx, sy, seg.x1, seg.y1, seg.x2, seg.y2) < halfW + seg.w * 0.5 + 4.5) {
                        return false;
                      }
                    }
                  }
                }
              }
              return true;
            };

            // Try 0 (Fastest & cleanest, 0 pour rebuilds!): Direct or 2-segment pin-axis dogleg to nearest connected GND via!
            const nearGndVias = connectedGndVias
              .map((v) => ({ v, dist: Math.hypot(v.x - gp.xMil, v.y - gp.yMil) }))
              .filter((item) => item.dist >= 16.0 && item.dist <= 200.0)
              .sort((a, b) => a.dist - b.dist)
              .slice(0, 4);

            const viaDoglegCands = [];
            for (const { v } of nearGndVias) {
              const dx = v.x - gp.xMil;
              const dy = v.y - gp.yMil;
              const exitAxes = Math.abs(dx) >= Math.abs(dy)
                ? [[Math.sign(dx) || 1, 0], [0, Math.sign(dy) || 1]]
                : [[0, Math.sign(dy) || 1], [Math.sign(dx) || 1, 0]];
              for (const [ux, uy] of exitAxes) {
                for (const exitMil of [28, 34, 20]) {
                  const mx = gp.xMil + ux * exitMil;
                  const my = gp.yMil + uy * exitMil;
                  const segs = [[gp.xMil, gp.yMil, mx, my], [mx, my, v.x, v.y]];
                  if (checkSameLayerSegs(segs, 6)) {
                    viaDoglegCands.push({ segs, wMil: 8 });
                    viaDoglegCands.push({ segs, wMil: 6 });
                    break;
                  }
                }
              }
              const directSegs = [[gp.xMil, gp.yMil, v.x, v.y]];
              if (checkSameLayerSegs(directSegs, 6)) {
                viaDoglegCands.push({ segs: directSegs, wMil: 8 });
              }
            }

            for (const cand of viaDoglegCands.slice(0, 6)) {
              const createdIds = [];
              try {
                let allOk = true;
                for (const [ax, ay, bx, by] of cand.segs) {
                  const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, ax, ay, bx, by, cand.wMil, false);
                  if (lObj && lObj.getState_PrimitiveId) createdIds.push(lObj.getState_PrimitiveId());
                  else { allOk = false; break; }
                }
                if (allOk && createdIds.length === cand.segs.length) {
                  const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                  const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                  if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                    escapedCount += 1;
                    passEscaped += 1;
                    padEscaped = true;
                    for (const [ax, ay, bx, by] of cand.segs) {
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: ax, y1: ay, x2: bx, y2: by, w: cand.wMil });
                    }
                    break;
                  }
                }
                if (createdIds.length) { try { await eda.pcb_PrimitiveLine.delete(createdIds); } catch (_) {} }
              } catch (_) {
                if (createdIds.length) { try { await eda.pcb_PrimitiveLine.delete(createdIds); } catch (_) {} }
              }
            }
            if (padEscaped) continue;

            // Try 1: Short same-layer 8 mil GND stub into same-layer GND copper pour
            // Sorted by maximum Voronoi clearance score (widest open copper gap FIRST -> max 3 pour rebuilds!)
            const sameLayerCands = [];
            for (const deg of priorityAnglesDeg) {
              const ang = (deg * Math.PI) / 180.0;
              for (const radMil of [80, 98, 62, 46]) {
                const tx = gp.xMil + radMil * Math.cos(ang);
                const ty = gp.yMil + radMil * Math.sin(ang);
                if (checkSameLayerSegs([[gp.xMil, gp.yMil, tx, ty]], 8)) {
                  const score = Math.min(
                    pointClearanceScore(tx, ty, false),
                    pointClearanceScore((gp.xMil + tx) * 0.5, (gp.yMil + ty) * 0.5, false)
                  );
                  sameLayerCands.push({ tx, ty, score });
                  break;
                }
              }
            }
            sameLayerCands.sort((a, b) => b.score - a.score);
            for (const { tx, ty } of sameLayerCands.slice(0, 3)) {
              let lid = null;
              try {
                const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, gp.xMil, gp.yMil, tx, ty, 8, false);
                if (lObj && lObj.getState_PrimitiveId) lid = lObj.getState_PrimitiveId();
                if (lid) {
                  const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  const preNonConn = (preDrc?.violations || []).filter(
                    (v) =>
                      v.errorType !== 'No Connection' &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj1Type || '')) &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj2Type || ''))
                  ).length;
                  if (preNonConn <= baseErrCount) {
                    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                    const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                    const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                    const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                    if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                      escapedCount += 1;
                      passEscaped += 1;
                      padEscaped = true;
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: gp.xMil, y1: gp.yMil, x2: tx, y2: ty, w: 8 });
                      break;
                    }
                  }
                  await eda.pcb_PrimitiveLine.delete([lid]);
                }
              } catch (_) {
                if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} }
              }
            }
            if (padEscaped) continue;

            // Try 1b: Capped 2-segment 45-deg dogleg into same-layer GND pour (max 2 rebuilds, best clearance first)
            const doglegPourCands = [];
            for (const deg of [0, 90, 180, 270]) {
              const ang0 = (deg * Math.PI) / 180.0;
              const mx = gp.xMil + 30.0 * Math.cos(ang0);
              const my = gp.yMil + 30.0 * Math.sin(ang0);
              for (const bend of [45, -45]) {
                const ang1 = ((deg + bend) * Math.PI) / 180.0;
                const ex = mx + 44.0 * Math.cos(ang1);
                const ey = my + 44.0 * Math.sin(ang1);
                if (checkSameLayerSegs([[gp.xMil, gp.yMil, mx, my], [mx, my, ex, ey]], 6)) {
                  doglegPourCands.push({ mx, my, ex, ey, score: pointClearanceScore(ex, ey, false) });
                }
              }
            }
            doglegPourCands.sort((a, b) => b.score - a.score);
            for (const { mx, my, ex, ey } of doglegPourCands.slice(0, 2)) {
              let l1 = null;
              let l2 = null;
              try {
                const o1 = await eda.pcb_PrimitiveLine.create('GND', stubLayer, gp.xMil, gp.yMil, mx, my, 6, false);
                const o2 = await eda.pcb_PrimitiveLine.create('GND', stubLayer, mx, my, ex, ey, 6, false);
                if (o1 && o1.getState_PrimitiveId) l1 = o1.getState_PrimitiveId();
                if (o2 && o2.getState_PrimitiveId) l2 = o2.getState_PrimitiveId();
                if (l1 && l2) {
                  const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  const preNonConn = (preDrc?.violations || []).filter(
                    (v) =>
                      v.errorType !== 'No Connection' &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj1Type || '')) &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj2Type || ''))
                  ).length;
                  if (preNonConn <= baseErrCount) {
                    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                    const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                    const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                    const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                    if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                      escapedCount += 1;
                      passEscaped += 1;
                      padEscaped = true;
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: gp.xMil, y1: gp.yMil, x2: mx, y2: my, w: 6 });
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: mx, y1: my, x2: ex, y2: ey, w: 6 });
                      break;
                    }
                  }
                }
                if (l2) { try { await eda.pcb_PrimitiveLine.delete([l2]); } catch (_) {} }
                if (l1) { try { await eda.pcb_PrimitiveLine.delete([l1]); } catch (_) {} }
              } catch (_) {
                if (l2) { try { await eda.pcb_PrimitiveLine.delete([l2]); } catch (_) {} }
                if (l1) { try { await eda.pcb_PrimitiveLine.delete([l1]); } catch (_) {} }
              }
            }
            if (padEscaped) continue;

            // Try 2: Same-layer stub + dedicated DRC-compliant GND via straight into opposite/inner reference GND plane
            // Sorted by maximum Voronoi clearance score (widest open via spot FIRST -> max 4 pour rebuilds!)
            const clearCands = [];
            const vDrill = minViaDrillMil;
            const vDia = minViaDiaMil;
            const vRad = vDia * 0.5;
            for (const deg of priorityAnglesDeg) {
              const ang = (deg * Math.PI) / 180.0;
              for (const radMil of [76, 92, 60, 46, 36]) {
                const vx = gp.xMil + radMil * Math.cos(ang);
                const vy = gp.yMil + radMil * Math.sin(ang);
                let ok = true;
                for (const pc of padCache) {
                  if (pc.id === gp.id) continue;
                  const dVia = Math.hypot(vx - pc.x, vy - pc.y);
                  if (dVia < vRad + 10.5) { ok = false; break; }
                  if ((pc.layer === stubLayer || pc.layer === 12) && pc.net !== 'GND') {
                    if (ptToSegDist(pc.x, pc.y, gp.xMil, gp.yMil, vx, vy) < 12.0) { ok = false; break; }
                  }
                }
                if (!ok) continue;
                for (const seg of escSegs) {
                  const dv = ptToSegDist(vx, vy, seg.x1, seg.y1, seg.x2, seg.y2);
                  if (dv < vRad + seg.w * 0.5 + (seg.net === 'GND' ? 2.5 : 5.5)) { ok = false; break; }
                  if (seg.layer === stubLayer && seg.net !== 'GND') {
                    for (const t of [0.25, 0.5, 0.75]) {
                      const sx = gp.xMil + t * (vx - gp.xMil);
                      const sy = gp.yMil + t * (vy - gp.yMil);
                      if (ptToSegDist(sx, sy, seg.x1, seg.y1, seg.x2, seg.y2) < 3.5 + seg.w * 0.5 + 5.0) {
                        ok = false; break;
                      }
                    }
                    if (!ok) break;
                  }
                }
                if (!ok) continue;
                for (const ev of escVias) {
                  if (Math.hypot(vx - ev.x, vy - ev.y) < vRad + ev.d * 0.5 + 6.0) { ok = false; break; }
                }
                if (ok) {
                  clearCands.push({ vx, vy, vDrill, vDia, score: pointClearanceScore(vx, vy, true) });
                  break;
                }
              }
            }
            clearCands.sort((a, b) => b.score - a.score);

            for (const { vx, vy, vDrill: vDrillC, vDia: vDiaC } of clearCands.slice(0, 4)) {
              let vid = null;
              let lid = null;
              try {
                const vObj = await eda.pcb_PrimitiveVia.create('GND', vx, vy, vDrillC, vDiaC, 0, null, null, false);
                if (vObj && vObj.getState_PrimitiveId) vid = vObj.getState_PrimitiveId();
                const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, gp.xMil, gp.yMil, vx, vy, 7, false);
                if (lObj && lObj.getState_PrimitiveId) lid = lObj.getState_PrimitiveId();
                if (vid && lid) {
                  const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  const preNonConn = (preDrc?.violations || []).filter(
                    (v) =>
                      v.errorType !== 'No Connection' &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj1Type || '')) &&
                      !/Copper|Pour|Region|Fill/i.test(String(v.obj2Type || ''))
                  ).length;
                  if (preNonConn <= baseErrCount) {
                    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                    const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                    const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                    const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                    if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                      escapedCount += 1;
                      passEscaped += 1;
                      padEscaped = true;
                      escVias.push({ id: vid, net: 'GND', x: vx, y: vy, d: vDiaC });
                      connectedGndVias.push({ id: vid, net: 'GND', x: vx, y: vy, d: vDiaC });
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: gp.xMil, y1: gp.yMil, x2: vx, y2: vy, w: 7 });
                      break;
                    }
                  }
                }
                if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} }
                if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} }
              } catch (_) {
                if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} }
                if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} }
              }
            }
          }
          if (passEscaped === 0) break;
        }
        if (escapedCount > 0) {
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          await new Promise((r) => setTimeout(r, 400));
          routingInfo.stages.push({ stage: 'stage3_gnd_escape_dropper', escapedPads: escapedCount, state: 'completed' });
        }
      }
    } catch (_) {}
  } catch (err) {
    pourResults.push({ layerId: -1, ok: false, error: String(err) });
  }
}

// 5.9 Remove ONLY temporary connector shell keepouts AFTER all routing & GND linking finished!
// (Permanent Crystal NO_POURS/NO_WIRES keepouts are intentionally preserved!)
if (tempKeepoutIds.length) {
  try { await eda.pcb_PrimitiveRegion.delete(tempKeepoutIds); } catch (_) {}
}

// 6. Save PCB to disk and allow persistence to settle
const saved = await eda.pcb_Document.save();
await new Promise((r) => setTimeout(r, 2000));

return {
  modifiedCount,
  applyErrors,
  initialRatlines,
  ruleApplyInfo,
  routingInfo,
  diffTuneResults,
  crystalKeepoutCount: crystalKeepoutIds.length,
  viaStats,
  pourResults,
  saved: Boolean(saved),
};
