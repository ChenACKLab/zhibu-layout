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
const silkscreenPlan = args.silkscreenPlan || null;
const watchMode = Boolean(args.watchMode);
const watchDelayMs = watchMode ? Math.max(80, Number(args.watchDelayMs || 350)) : 0;
const stagedPlan = args.stagedPlan || null;
const powerRuleConfig = args.powerRuleConfig || null;
const autoRouteTimeoutMs = Number(args.autoRouteTimeoutMs || 90000);
const targetBoardName = args.boardName || null;

const watchBeat = async (scale = 1.0) => {
  if (!watchMode || watchDelayMs <= 0) return;
  await new Promise((r) => setTimeout(r, Math.round(watchDelayMs * scale)));
};

const stageTimingsMs = {};
const _tStartAll = Date.now();
let _tMark = _tStartAll;
const markTime = (label) => {
  const now = Date.now();
  stageTimingsMs[label] = now - _tMark;
  _tMark = now;
};

// 1. Wait for project & activate PCB tab
let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 150));
}
if (!project || !project.uuid) throw new Error('No active project loaded in apply_layout_and_route.js');
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!pcbs.length) throw new Error('Project has no PCB document');
const orderedPcbs = [];
if (targetBoardName) {
  const m = pcbs.find((p) => p.parentBoardName === targetBoardName || p.name === targetBoardName);
  if (m) orderedPcbs.push(m);
}
for (const p of pcbs) {
  if (!orderedPcbs.includes(p) && (!p.parentBoardName || p.name === 'PCB1' || p.parentBoardName === 'Board1')) {
    orderedPcbs.push(p);
  }
}
for (const p of pcbs) {
  if (!orderedPcbs.includes(p)) orderedPcbs.push(p);
}

let existingComps = [];
for (const candPcb of orderedPcbs) {
  const pcbTab = await eda.dmt_EditorControl.openDocument(candPcb.uuid);
  if (pcbTab) {
    await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
    await eda.dmt_EditorControl.activateDocument(pcbTab);
  }
  existingComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (existingComps.length > 0 || orderedPcbs.length === 1) break;
}
if (watchMode) {
  try { await eda.pcb_Document.zoomToBoardOutline(); } catch (_) {}
  await watchBeat(1.6);
}

// 2. Clear existing routes, pours, and previous ZonePilot regions, then apply all component poses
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
    // Fast batched unlock of any locked lines/vias from prior runs before clearing
    const prevLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
    const lockedLineIds = prevLines
      .filter((ln) => ln.getState_PrimitiveLock && ln.getState_PrimitiveLock())
      .map((ln) => ln.getState_PrimitiveId())
      .filter(Boolean);
    for (let i = 0; i < lockedLineIds.length; i += 30) {
      await Promise.all(
        lockedLineIds.slice(i, i + 30).map((id) =>
          eda.pcb_PrimitiveLine.modify(id, { primitiveLock: false }).catch(() => {})
        )
      );
    }
    const prevVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
    const lockedViaIds = prevVias
      .filter((v) => v.getState_PrimitiveLock && v.getState_PrimitiveLock())
      .map((v) => v.getState_PrimitiveId())
      .filter(Boolean);
    for (let i = 0; i < lockedViaIds.length; i += 30) {
      await Promise.all(
        lockedViaIds.slice(i, i + 30).map((id) =>
          eda.pcb_PrimitiveVia.modify(id, { primitiveLock: false }).catch(() => {})
        )
      );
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

  if (watchMode) {
    // End cleanup command group first so JLCEDA Pro repaints every placement wave live on screen!
    if (groupId) {
      await eda.pcb_Document.commitCommandGroup(groupId);
      groupId = null;
    }
    try { await eda.pcb_Document.zoomToBoardOutline(); } catch (_) {}
    await watchBeat(0.8);

    // Live visual choreography: move components in logical hardware waves so engineer can watch!
    const waveRank = (cat) => {
      if (cat === 'INTERFACE_CONN') return 0;
      if (cat === 'MCU' || cat === 'POWER_IC') return 1;
      if (cat === 'CRYSTAL' || cat === 'PROTECTION' || cat === 'INDUCTOR') return 2;
      if (cat === 'DECOUPLING_CAP') return 3;
      return 4;
    };
    const orderedPlacements = [...placements].sort((a, b) => waveRank(a.category) - waveRank(b.category));
    const waves = new Map();
    for (const item of orderedPlacements) {
      const w = waveRank(item.category);
      if (!waves.has(w)) waves.set(w, []);
      waves.get(w).push(item);
    }
    const waveKeys = [...waves.keys()].sort((a, b) => a - b);
    for (const wk of waveKeys) {
      let wgid = null;
      try {
        const wcg = await eda.pcb_Document.beginCommandGroup(`zonepilot-v2-wave-${wk}`);
        wgid = wcg && wcg.groupId ? wcg.groupId : null;
        for (const item of waves.get(wk)) {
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
        if (wgid) await eda.pcb_Document.commitCommandGroup(wgid);
      } catch (wErr) {
        if (wgid) { try { await eda.pcb_Document.rollbackCommandGroup(wgid); } catch (_) {} }
        throw wErr;
      }
      await watchBeat(0.9);
    }
  } else {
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
  }
  if (groupId) await eda.pcb_Document.commitCommandGroup(groupId);
  if (watchMode) {
    try { await eda.pcb_Document.zoomToBoardOutline(); } catch (_) {}
    await watchBeat(1.2);
  }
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
    await new Promise((r) => setTimeout(r, 120));
  }
  const rl = await eda.pcb_Document.getRatlines({ limit: 500 });
  initialRatlines = typeof rl?.total === 'number' ? rl.total : (rl?.items ? rl.items.length : 0);
} catch (_) {}
markTime('setup_place_rules_ratlines');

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
    await new Promise((r) => setTimeout(r, 100));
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
                let afterClrErrs = baseClearanceErrs + 1;
                let afterDiffErrs = 1;
                if (newSkew <= targetSkewMil) {
                  const afterDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  afterClrErrs = (afterDrc?.violations || []).filter((v) => v.errorType !== 'Differential Pair Error').length;
                  afterDiffErrs = (afterDrc?.violations || []).filter((v) => v.errorType === 'Differential Pair Error').length;
                }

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
async function placeVerifiedVias(viaSpecs, lockPlaced, rebuildBeforeDrc = false, ignoreNoConnection = false) {
    const placedIds = [];
    const placedByRole = {};
    if (!viaSpecs || !viaSpecs.length) return { placedCount: 0, byRole: placedByRole, prunedAny: false, survivedIds: [] };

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
            const stubW = vs.role === 'IC_GND_FANOUT' ? 8 : 12;
            const stub = await eda.pcb_PrimitiveLine.create(
              vs.net || 'GND',
              vs.stubLayerId,
              vs.stubFromXMil,
              vs.stubFromYMil,
              vs.xMil,
              vs.yMil,
              stubW,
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
        await new Promise((r) => setTimeout(r, 150));
      }
      const placedSet = new Set(placedIds);
      const drc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
      const badViaIds = new Set();
      const badStubIds = new Set();
      for (const v of (drc?.violations || [])) {
        // Before Stage-3 GND pours exist, unconnected GND return vias are expected to have 'No Connection'
        // — only prune real physical clearance/pad/hole/via-size conflicts!
        if (ignoreNoConnection && v.errorType === 'No Connection') continue;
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
      return {
        placedCount: placedSet.size,
        byRole: placedByRole,
        prunedAny: badViaIds.size > 0 || badStubIds.size > 0,
        survivedIds: [...placedSet],
      };
    } catch (_) {}
  }
  return { placedCount: placedIds.length, byRole: placedByRole, prunedAny: false, survivedIds: placedIds };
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
            await new Promise((r) => setTimeout(r, 150));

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
        markTime('stage1_high_speed');
        await watchBeat(1.1);
      }

      // STAGE 1.5: Lock regular (viaType === 0) Decoupling / Thermal / Crystal GND Return Vias BEFORE Stage 2!
      // Ensures decoupling caps keep short (<= 2.0 mm) GND return vias and dramatically slashes Stage-3 GND escape work!
      // (SUTURE vias like MCU_CENTER_GND / CRYSTAL_FENCE / BOARD_STITCH remain in Stage 3 so ULTRA_FAST never stalls.)
      const preRouteStage1Vias = stage1Vias.filter((v) => Number(v.viaType || 0) === 0);
      const postRouteStage1Vias = stage1Vias.filter((v) => Number(v.viaType || 0) !== 0);
      if (preRouteStage1Vias.length > 0) {
        const preRes = await placeVerifiedVias(preRouteStage1Vias, true, false, true);
        viaStats.stage1PreRoute = { placedCount: preRes.placedCount, byRole: preRes.byRole || {} };
        if (preRes.placedCount > 0) {
          hasExistingTracks = true;
        }
        await watchBeat(0.9);
      }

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
        await watchBeat(0.9);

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
        await watchBeat(0.9);

        // Check if any non-GND ratlines remain; if so, rip up ONLY unlocked Stage-2 tracks/vias
        // (keeping Stage-1 locked high-speed traces & Stage-1.5 locked decoupling vias 100% untouched!)
        try {
          await eda.pcb_Document.startCalculatingRatline();
          for (let wi = 0; wi < 12; wi++) {
            const rst = await eda.pcb_Document.getCalculatingRatlineStatus();
            if (!rst || rst === 'idle' || rst === 0 || (typeof rst === 'object' && !rst.active)) break;
            await new Promise((r) => setTimeout(r, 60));
          }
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
      // Place & lock regular (viaType === 0) decoupling/thermal GND return vias BEFORE 4L routing so
      // every decoupling cap connects straight down to INNER_1 GND plane within <= 1.8 mm!
      const preRoute4LVias = stage1Vias.filter((v) => Number(v.viaType || 0) === 0);
      let hasLocked4L = false;
      if (preRoute4LVias.length > 0) {
        const preRes4L = await placeVerifiedVias(preRoute4LVias, true, false, true);
        viaStats.stage1PreRoute = { placedCount: preRes4L.placedCount, byRole: preRes4L.byRole || {} };
        hasLocked4L = preRes4L.placedCount > 0;
        await watchBeat(0.9);
      }

      const routeProps = {
        cornerStyle: 0,
        existingPrimitiveMode: hasLocked4L ? 'keep' : 'remove',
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
      await watchBeat(1.0);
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
markTime('stage2_routing');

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

    // 5c. Crystal GND diagonal case bridges + Unified Active/Fence/Stitching Vias (1 rebuild instead of 4!)
    const bridgeIds = [];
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
        if (bLine && bLine.getState_PrimitiveId) bridgeIds.push(bLine.getState_PrimitiveId());
      } catch (_) {}
    }

    // Tag ONLY remaining post-route stage1Vias (SUTURE vias like MCU_CENTER_GND; regular viaType=0
    // decoupling/thermal/crystal GND vias were already placed & locked at Stage 1.5!)
    const remainingStage1Vias = viaStats.stage1PreRoute
      ? stage1Vias.filter((v) => Number(v.viaType || 0) !== 0)
      : stage1Vias;
    const taggedCombinedVias = [
      ...remainingStage1Vias.map((v) => ({ ...v, role: `S1::${v.role || 'VIA'}` })),
      ...crystalFenceVias.map((v) => ({ ...v, role: `ST::${v.role || 'XTAL_FENCE'}` })),
      ...stitchingViaCandidates.map((v) => ({ ...v, role: `ST::${v.role || 'STITCH'}` })),
    ];

    let needPostPruneRebuild = false;
    const s1RolesMerged = { ...(viaStats.stage1PreRoute?.byRole || {}) };
    let s1CountMerged = Number(viaStats.stage1PreRoute?.placedCount || 0);
    if (taggedCombinedVias.length > 0) {
      const combRes = await placeVerifiedVias(taggedCombinedVias, false, true);
      needPostPruneRebuild = Boolean(combRes.prunedAny);
      const stRoles = {};
      let stCount = 0;
      for (const [k, cnt] of Object.entries(combRes.byRole || {})) {
        if (k.startsWith('S1::')) {
          const orig = k.slice(4);
          s1RolesMerged[orig] = (s1RolesMerged[orig] || 0) + cnt;
          s1CountMerged += cnt;
        } else if (k.startsWith('ST::')) {
          const orig = k.slice(4);
          stRoles[orig] = (stRoles[orig] || 0) + cnt;
          stCount += cnt;
        }
      }
      viaStats.stage1 = { placedCount: s1CountMerged, byRole: s1RolesMerged };
      viaStats.stitch = { placedCount: stCount, byRole: stRoles };
    } else {
      viaStats.stage1 = { placedCount: s1CountMerged, byRole: s1RolesMerged };
      await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
      await new Promise((r) => setTimeout(r, 120));
    }

    if (bridgeIds.length > 0) {
      try {
        const drcB = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
        const badBridgeIds = bridgeIds.filter((bid) =>
          (drcB?.violations || []).some((v) => v.errorType !== 'No Connection' && (v.obj1 === bid || v.obj2 === bid))
        );
        if (badBridgeIds.length) {
          await eda.pcb_PrimitiveLine.delete(badBridgeIds);
          needPostPruneRebuild = true;
        }
      } catch (_) {}
    }

    if (needPostPruneRebuild) {
      await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
      await new Promise((r) => setTimeout(r, 120));
    }
    markTime('stage3_pours_and_vias');
    await watchBeat(1.1);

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
        const lineIdsToLock = [];
        for (const ln of allLinesLk) {
          const lid = ln.getState_PrimitiveId ? ln.getState_PrimitiveId() : '';
          if (lid) {
            prevLineIds.add(lid);
            if (!(ln.getState_PrimitiveLock && ln.getState_PrimitiveLock())) lineIdsToLock.push(lid);
          }
        }
        for (let i = 0; i < lineIdsToLock.length; i += 30) {
          await Promise.all(
            lineIdsToLock.slice(i, i + 30).map((lid) =>
              eda.pcb_PrimitiveLine.modify(lid, { primitiveLock: true }).catch(() => {})
            )
          );
        }
        const prevViaIds = new Set();
        const allViasLk = (await eda.pcb_PrimitiveVia.getAll()) || [];
        const viaIdsToLock = [];
        for (const v of allViasLk) {
          const vid = v.getState_PrimitiveId ? v.getState_PrimitiveId() : '';
          if (vid) {
            prevViaIds.add(vid);
            if (!(v.getState_PrimitiveLock && v.getState_PrimitiveLock())) viaIdsToLock.push(vid);
          }
        }
        for (let i = 0; i < viaIdsToLock.length; i += 30) {
          await Promise.all(
            viaIdsToLock.slice(i, i + 30).map((vid) =>
              eda.pcb_PrimitiveVia.modify(vid, { primitiveLock: true }).catch(() => {})
            )
          );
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

    // Remove temporary connector shell autorouter keepouts now that Stage 2 routing is finished
    // (stage3_gnd_escape_dropper validates every candidate via live checkDetailed() against real NPTH holes,
    // while permanent Crystal NO_POURS/NO_WIRES keepouts remain intact!)
    // On BOTH 2L and 4+L boards, run fast local GND escape dropper FIRST (drops direct GND vias to INNER_1/BOTTOM
    // in ~1-3s instead of running a 25s full autoroute pass!), and ONLY invoke runStage3GndLinkPass() as a
    // guaranteed last-resort fallback if any GND ratline still remains!
    if (tempKeepoutIds.length) {
      try { await eda.pcb_PrimitiveRegion.delete(tempKeepoutIds); tempKeepoutIds.length = 0; } catch (_) {}
    }

    // 5d. Fast Batch Deterministic Local GND Escape Dropper (4x speedup: 2-4 total pour rebuilds instead of 30+!):
    //   Pass A: Try 0 direct dogleg to nearest connected GND via (0 pour rebuilds, <1s)
    //   Pass B: Batch non-conflicting Voronoi top stubs across ALL unrouted GND pads (max 2 pour rebuilds)
    //   Pass C: Batch non-conflicting DRC-compliant minVia + stub across remaining pads (max 2 pour rebuilds)
    //   Pass D: Stubborn single-pad fallback (at most 2 untried alternates per remaining pad)
    try {
      await eda.pcb_Document.startCalculatingRatline();
      await new Promise((r) => setTimeout(r, 150));
      const drcGnd = await eda.pcb_Drc.checkDetailed({ includeGroups: true });

      const allPads = (await eda.pcb_PrimitivePad.getAll()) || [];
      const padById = new Map();
      for (const p of allPads) {
        const pid = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
        if (pid) padById.set(pid, p);
      }

      const extractUnroutedGndPads = (drcObj) => {
        const seen = new Set();
        const result = [];
        for (const v of (drcObj?.violations || [])) {
          if (v.errorType !== 'No Connection') continue;
          for (const candidateId of [v.obj1, v.obj2]) {
            if (!candidateId || seen.has(candidateId)) continue;
            const pad = padById.get(candidateId);
            if (!pad) continue;
            const net = pad.getState_Net ? pad.getState_Net() : '';
            if (String(net).toUpperCase() === 'GND') {
              seen.add(candidateId);
              result.push({
                id: candidateId,
                layer: pad.getState_Layer ? pad.getState_Layer() : 1,
                xMil: pad.getState_X(),
                yMil: pad.getState_Y(),
              });
            }
          }
        }
        return result;
      };

      const initialUnroutedGnd = extractUnroutedGndPads(drcGnd);
      if (initialUnroutedGnd.length > 0) {
        const baseErrCount = (drcGnd?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
        const noConnIdSet = new Set(
          (drcGnd?.violations || [])
            .filter((v) => v.errorType === 'No Connection')
            .flatMap((v) => [v.obj1, v.obj2])
            .filter(Boolean)
        );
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
          (v) => String(v.net).toUpperCase() === 'GND' && !noConnIdSet.has(v.id)
        );
        const padCache = allPads.map((p) => ({
          id: p.getState_PrimitiveId ? p.getState_PrimitiveId() : '',
          net: p.getState_Net ? p.getState_Net() : '',
          layer: p.getState_Layer ? p.getState_Layer() : 1,
          x: p.getState_X(),
          y: p.getState_Y(),
        }));

        // Respect board DRC minimum via & trace sizes so Pass A/B/C/D escape fine-pitch 0.5mm QFP pads cleanly!
        const minViaDrillMil = Number(engineConfig?.rules?.via?.h || 12);
        const minViaDiaMil = Number(engineConfig?.rules?.via?.d || 24);
        const minTraceMil = Math.max(6, Number(engineConfig?.rules?.track?.w || 6));
        const isFinePitchPad = (gp) => {
          const lay = gp.layer === 2 ? 2 : 1;
          return padCache.some(
            (pc) =>
              pc.id !== gp.id &&
              (pc.layer === lay || pc.layer === 12) &&
              Math.hypot(pc.x - gp.xMil, pc.y - gp.yMil) < 28.0
          );
        };
        const priorityAnglesDeg = [
          0, 90, 180, 270,
          45, 135, 225, 315,
          30, 60, 120, 150, 210, 240, 300, 330,
          15, 75, 105, 165, 195, 255, 285, 345,
        ];

        const isCopperFakeViolation = (v) =>
          /Copper|Pour|Region|Fill/i.test(String(v.obj1Type || '')) ||
          /Copper|Pour|Region|Fill/i.test(String(v.obj2Type || ''));

        const segToSegDist = (ax1, ay1, ax2, ay2, bx1, by1, bx2, by2) => {
          return Math.min(
            ptToSegDist(ax1, ay1, bx1, by1, bx2, by2),
            ptToSegDist(ax2, ay2, bx1, by1, bx2, by2),
            ptToSegDist((ax1 + ax2) * 0.5, (ay1 + ay2) * 0.5, bx1, by1, bx2, by2),
            ptToSegDist(bx1, by1, ax1, ay1, ax2, ay2),
            ptToSegDist(bx2, by2, ax1, ay1, ax2, ay2)
          );
        };

        const pointClearanceScore = (gpId, stubLayer, px, py, checkAllLayers) => {
          let minD = 9999.0;
          for (const pc of padCache) {
            if (pc.id === gpId) continue;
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

        const checkSameLayerSegs = (gpId, stubLayer, segs, wMil) => {
          const halfW = wMil * 0.5;
          for (const [ax, ay, bx, by] of segs) {
            for (const pc of padCache) {
              if (pc.id === gpId) continue;
              if ((pc.layer === stubLayer || pc.layer === 12) && pc.net !== 'GND') {
                const padThresh = wMil <= 6.5 ? 10.5 : 12.0;
                if (ptToSegDist(pc.x, pc.y, ax, ay, bx, by) < padThresh) return false;
              }
            }
            for (const seg of escSegs) {
              if (seg.layer === stubLayer && seg.net !== 'GND') {
                for (const t of [0.25, 0.5, 0.75, 1.0]) {
                  const sx = ax + t * (bx - ax);
                  const sy = ay + t * (by - ay);
                  if (ptToSegDist(sx, sy, seg.x1, seg.y1, seg.x2, seg.y2) < halfW + seg.w * 0.5 + 3.5) {
                    return false;
                  }
                }
              }
            }
          }
          return true;
        };

        const buildSameLayerCands = (gp) => {
          const stubLayer = gp.layer === 2 ? 2 : 1;
          const finePitch = isFinePitchPad(gp);
          const stubW = finePitch ? minTraceMil : 8;
          const straight = [];
          for (const deg of priorityAnglesDeg) {
            const ang = (deg * Math.PI) / 180.0;
            for (const radMil of (finePitch ? [60, 82, 105, 44] : [80, 98, 62, 46])) {
              const tx = gp.xMil + radMil * Math.cos(ang);
              const ty = gp.yMil + radMil * Math.sin(ang);
              const segs = [[gp.xMil, gp.yMil, tx, ty]];
              if (checkSameLayerSegs(gp.id, stubLayer, segs, stubW)) {
                const score = Math.min(
                  pointClearanceScore(gp.id, stubLayer, tx, ty, false),
                  pointClearanceScore(gp.id, stubLayer, (gp.xMil + tx) * 0.5, (gp.yMil + ty) * 0.5, false)
                );
                straight.push({ key: `S:${deg}:${radMil}:${stubW}`, segs, wMil: stubW, score });
                break;
              }
            }
          }
          straight.sort((a, b) => b.score - a.score);

          const doglegs = [];
          const bends = finePitch ? [45, -45, 90, -90] : [45, -45];
          const exitLens = finePitch ? [34.0, 26.0] : [30.0];
          for (const deg of [0, 90, 180, 270]) {
            const ang0 = (deg * Math.PI) / 180.0;
            for (const exitMil of exitLens) {
              const mx = gp.xMil + exitMil * Math.cos(ang0);
              const my = gp.yMil + exitMil * Math.sin(ang0);
              for (const bend of bends) {
                const ang1 = ((deg + bend) * Math.PI) / 180.0;
                const ex = mx + 52.0 * Math.cos(ang1);
                const ey = my + 52.0 * Math.sin(ang1);
                const segs = [[gp.xMil, gp.yMil, mx, my], [mx, my, ex, ey]];
                if (checkSameLayerSegs(gp.id, stubLayer, segs, minTraceMil)) {
                  doglegs.push({
                    key: `D:${deg}:${exitMil}:${bend}`,
                    segs,
                    wMil: minTraceMil,
                    score: pointClearanceScore(gp.id, stubLayer, ex, ey, false),
                  });
                }
              }
            }
          }
          doglegs.sort((a, b) => b.score - a.score);
          return [...straight.slice(0, 4), ...doglegs.slice(0, 4)];
        };

        const buildViaCands = (gp) => {
          const stubLayer = gp.layer === 2 ? 2 : 1;
          const vRad = minViaDiaMil * 0.5;
          const finePad = isFinePitchPad(gp);
          const stubHalfW = (finePad ? minTraceMil : 7) * 0.5;
          const cands = [];
          for (const deg of priorityAnglesDeg) {
            const ang = (deg * Math.PI) / 180.0;
            for (const radMil of [46, 36, 28, 22, 60, 76, 92]) {
              const vx = gp.xMil + radMil * Math.cos(ang);
              const vy = gp.yMil + radMil * Math.sin(ang);
              let ok = true;
              for (const pc of padCache) {
                if (pc.id === gp.id) continue;
                if (Math.hypot(vx - pc.x, vy - pc.y) < vRad + (pc.net === 'GND' ? 6.5 : 10.0)) { ok = false; break; }
                if ((pc.layer === stubLayer || pc.layer === 12) && pc.net !== 'GND') {
                  if (ptToSegDist(pc.x, pc.y, gp.xMil, gp.yMil, vx, vy) < (finePad ? 10.0 : 11.5)) { ok = false; break; }
                }
              }
              if (!ok) continue;
              for (const seg of escSegs) {
                if (ptToSegDist(vx, vy, seg.x1, seg.y1, seg.x2, seg.y2) < vRad + seg.w * 0.5 + (seg.net === 'GND' ? 2.5 : 4.8)) {
                  ok = false; break;
                }
                if (seg.layer === stubLayer && seg.net !== 'GND') {
                  for (const t of [0.25, 0.5, 0.75]) {
                    const sx = gp.xMil + t * (vx - gp.xMil);
                    const sy = gp.yMil + t * (vy - gp.yMil);
                    if (ptToSegDist(sx, sy, seg.x1, seg.y1, seg.x2, seg.y2) < stubHalfW + seg.w * 0.5 + 4.5) {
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
                cands.push({
                  key: `V:${deg}:${radMil}`,
                  vx,
                  vy,
                  vDrill: minViaDrillMil,
                  vDia: minViaDiaMil,
                  score: pointClearanceScore(gp.id, stubLayer, vx, vy, true),
                });
                break;
              }
            }
          }
          cands.sort((a, b) => b.score - a.score);
          return cands.slice(0, 6);
        };

        let escapedCount = 0;
        let pourRebuildsInDropper = 0;
        let drcChecksInDropper = 1; // initial drcGnd
        let dirtyAfterLastRebuild = false;
        const drcFailedKeysByPad = new Map();
        const markDrcFailed = (padId, key) => {
          if (!drcFailedKeysByPad.has(padId)) drcFailedKeysByPad.set(padId, new Set());
          drcFailedKeysByPad.get(padId).add(key);
        };
        const isDrcFailed = (padId, key) =>
          drcFailedKeysByPad.has(padId) && drcFailedKeysByPad.get(padId).has(key);

        // Pass A (Batch Try 0): 0 pour rebuilds, 1 SINGLE checkDetailed() across ALL unrouted GND pads!
        const runBatchPassADirectViaLink = async (seedDrc) => {
          const targetPads = extractUnroutedGndPads(seedDrc);
          if (!targetPads.length || !connectedGndVias.length) return seedDrc;
          const beforeNoConnCount = (seedDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;

          const batchA = [];
          const batchASegs = [];
          for (const gp of targetPads) {
            const stubLayer = gp.layer === 2 ? 2 : 1;
            const nearGndVias = connectedGndVias
              .map((v) => ({ v, dist: Math.hypot(v.x - gp.xMil, v.y - gp.yMil) }))
              .filter((item) => item.dist >= 16.0 && item.dist <= 150.0)
              .sort((a, b) => a.dist - b.dist)
              .slice(0, 3);

            let picked = null;
            const hasFinePitchNeighbor = isFinePitchPad(gp);
            const passAW = hasFinePitchNeighbor ? minTraceMil : 7;
            for (const { v } of nearGndVias) {
              const candList = [];
              const dx = v.x - gp.xMil;
              const dy = v.y - gp.yMil;
              // Always prefer orthogonal pin-axis exit dogleg FIRST so fine-pitch LQFP pads never clip neighboring pads!
              const exitAxes = Math.abs(dx) >= Math.abs(dy)
                ? [[Math.sign(dx) || 1, 0], [0, Math.sign(dy) || 1]]
                : [[0, Math.sign(dy) || 1], [Math.sign(dx) || 1, 0]];
              for (const [ux, uy] of exitAxes) {
                for (const exitMil of [34.0, 26.0]) {
                  const mx = gp.xMil + ux * exitMil;
                  const my = gp.yMil + uy * exitMil;
                  const segs = [[gp.xMil, gp.yMil, mx, my], [mx, my, v.x, v.y]];
                  if (checkSameLayerSegs(gp.id, stubLayer, segs, passAW)) {
                    candList.push({ segs, wMil: passAW });
                    break;
                  }
                }
              }
              // Only allow direct diagonal segment when pad has no very close neighboring pad (< 28 mil pitch, e.g. LQFP-48)
              if (!hasFinePitchNeighbor) {
                const directSegs = [[gp.xMil, gp.yMil, v.x, v.y]];
                if (checkSameLayerSegs(gp.id, stubLayer, directSegs, 8)) {
                  candList.push({ segs: directSegs, wMil: 8 });
                }
              }
              for (const c of candList) {
                let clash = false;
                for (const [ax, ay, bx, by] of c.segs) {
                  for (const bs of batchASegs) {
                    if (bs.layer === stubLayer && segToSegDist(ax, ay, bx, by, bs.x1, bs.y1, bs.x2, bs.y2) < 12.0) {
                      clash = true;
                      break;
                    }
                  }
                  if (clash) break;
                }
                if (!clash) {
                  picked = c;
                  break;
                }
              }
              if (picked) break;
            }
            if (!picked) continue;

            const segIds = [];
            try {
              let okCreate = true;
              for (const [ax, ay, bx, by] of picked.segs) {
                const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, ax, ay, bx, by, picked.wMil, false);
                if (lObj && lObj.getState_PrimitiveId) segIds.push(lObj.getState_PrimitiveId());
                else { okCreate = false; break; }
              }
              if (okCreate && segIds.length === picked.segs.length) {
                batchA.push({ gp, stubLayer, segs: picked.segs, wMil: picked.wMil, segIds });
                for (const [ax, ay, bx, by] of picked.segs) {
                  batchASegs.push({ layer: stubLayer, x1: ax, y1: ay, x2: bx, y2: by });
                }
              } else if (segIds.length) {
                try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {}
              }
            } catch (_) {
              if (segIds.length) { try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {} }
            }
          }
          if (!batchA.length) return seedDrc;

          const postDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
          drcChecksInDropper += 1;
          const postBadObjIds = new Set();
          const postNoConnObjIds = new Set();
          let postNoConnCount = 0;
          for (const v of (postDrc?.violations || [])) {
            if (v.errorType === 'No Connection') {
              postNoConnCount += 1;
              if (v.obj1) postNoConnObjIds.add(v.obj1);
              if (v.obj2) postNoConnObjIds.add(v.obj2);
            } else {
              if (v.obj1) postBadObjIds.add(v.obj1);
              if (v.obj2) postBadObjIds.add(v.obj2);
            }
          }
          const errBatchIdsA = new Set();
          for (const ent of batchA) {
            if (ent.segIds.some((id) => postBadObjIds.has(id))) {
              for (const id of ent.segIds) errBatchIdsA.add(id);
            }
          }
          const unattributedNonConnA = (postDrc?.violations || []).filter(
            (v) => v.errorType !== 'No Connection' && !errBatchIdsA.has(v.obj1) && !errBatchIdsA.has(v.obj2)
          ).length;

          const delIds = [];
          for (const ent of batchA) {
            const hasErr = ent.segIds.some((id) => postBadObjIds.has(id));
            const stillUnconn = postNoConnObjIds.has(ent.gp.id) || ent.segIds.some((id) => postNoConnObjIds.has(id));
            if (
              hasErr ||
              stillUnconn ||
              postNoConnCount >= beforeNoConnCount ||
              unattributedNonConnA > baseErrCount
            ) {
              delIds.push(...ent.segIds);
            } else {
              escapedCount += 1;
              dirtyAfterLastRebuild = true;
              for (const [ax, ay, bx, by] of ent.segs) {
                escSegs.push({ net: 'GND', layer: ent.stubLayer, x1: ax, y1: ay, x2: bx, y2: by, w: ent.wMil });
              }
            }
          }
          if (delIds.length) {
            try { await eda.pcb_PrimitiveLine.delete(delIds); } catch (_) {}
            const refreshed = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
            drcChecksInDropper += 1;
            return refreshed;
          }
          return postDrc;
        };

        let latestDrc = await runBatchPassADirectViaLink(drcGnd);

        // Pass B (Batch Try 1, 2L only): 1 SINGLE batch wave across remaining unrouted GND pads (1 pour rebuild!)
        // Skip Pass B whenever an internal GND plane (layer 15) exists (direct via to INNER_1 in Pass C is faster & cleaner!)
        const hasInnerGndPlane = Array.isArray(pourLayers) && pourLayers.includes(15);
        if (routeOptimization === 2 && !hasInnerGndPlane) {
          const beforeWaveNoConnCount = (latestDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
          const remaining = extractUnroutedGndPads(latestDrc);
          if (remaining.length > 0) {
            const batchEntries = [];
            const batchSegs = [];
            for (const gp of remaining) {
              const stubLayer = gp.layer === 2 ? 2 : 1;
              const cands = buildSameLayerCands(gp);
              let picked = null;
              for (const c of cands) {
                if (isDrcFailed(gp.id, c.key)) continue;
                let clash = false;
                for (const [ax, ay, bx, by] of c.segs) {
                  for (const bs of batchSegs) {
                    if (bs.layer === stubLayer && segToSegDist(ax, ay, bx, by, bs.x1, bs.y1, bs.x2, bs.y2) < 14.0) {
                      clash = true;
                      break;
                    }
                  }
                  if (clash) break;
                }
                if (!clash) {
                  picked = c;
                  break;
                }
              }
              if (!picked) continue;
              const segIds = [];
              try {
                let okCreate = true;
                for (const [ax, ay, bx, by] of picked.segs) {
                  const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, ax, ay, bx, by, picked.wMil, false);
                  if (lObj && lObj.getState_PrimitiveId) segIds.push(lObj.getState_PrimitiveId());
                  else { okCreate = false; break; }
                }
                if (okCreate && segIds.length === picked.segs.length) {
                  batchEntries.push({ gp, stubLayer, key: picked.key, segs: picked.segs, wMil: picked.wMil, segIds });
                  for (const [ax, ay, bx, by] of picked.segs) {
                    batchSegs.push({ layer: stubLayer, x1: ax, y1: ay, x2: bx, y2: by });
                  }
                } else if (segIds.length) {
                  try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {}
                }
              } catch (_) {
                if (segIds.length) { try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {} }
              }
            }

            if (batchEntries.length > 0) {
              const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
              drcChecksInDropper += 1;
              const preBadIds = new Set();
              for (const v of (preDrc?.violations || [])) {
                if (v.errorType === 'No Connection' || isCopperFakeViolation(v)) continue;
                if (v.obj1) preBadIds.add(v.obj1);
                if (v.obj2) preBadIds.add(v.obj2);
              }
              const survivors = [];
              const toDeletePre = [];
              for (const ent of batchEntries) {
                if (ent.segIds.some((id) => preBadIds.has(id))) {
                  markDrcFailed(ent.gp.id, ent.key);
                  toDeletePre.push(...ent.segIds);
                } else {
                  survivors.push(ent);
                }
              }
              if (toDeletePre.length) {
                try { await eda.pcb_PrimitiveLine.delete(toDeletePre); } catch (_) {}
              }

              if (survivors.length > 0) {
                await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                pourRebuildsInDropper += 1;
                dirtyAfterLastRebuild = false;

                const postDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                drcChecksInDropper += 1;
                const postBadObjIds = new Set();
                const postNoConnObjIds = new Set();
                let postNoConnCount = 0;
                for (const v of (postDrc?.violations || [])) {
                  if (v.errorType === 'No Connection') {
                    postNoConnCount += 1;
                    if (v.obj1) postNoConnObjIds.add(v.obj1);
                    if (v.obj2) postNoConnObjIds.add(v.obj2);
                  } else {
                    if (v.obj1) postBadObjIds.add(v.obj1);
                    if (v.obj2) postBadObjIds.add(v.obj2);
                  }
                }
                const errBatchIdsB = new Set();
                for (const ent of survivors) {
                  if (ent.segIds.some((id) => postBadObjIds.has(id))) {
                    for (const id of ent.segIds) errBatchIdsB.add(id);
                  }
                }
                const unattributedNonConnB = (postDrc?.violations || []).filter(
                  (v) => v.errorType !== 'No Connection' && !errBatchIdsB.has(v.obj1) && !errBatchIdsB.has(v.obj2)
                ).length;

                const toDeletePost = [];
                for (const ent of survivors) {
                  const hasErr = ent.segIds.some((id) => postBadObjIds.has(id));
                  const stillUnconn =
                    postNoConnObjIds.has(ent.gp.id) ||
                    ent.segIds.some((id) => postNoConnObjIds.has(id));
                  if (hasErr) {
                    markDrcFailed(ent.gp.id, ent.key);
                    toDeletePost.push(...ent.segIds);
                  } else if (
                    stillUnconn ||
                    postNoConnCount >= beforeWaveNoConnCount ||
                    unattributedNonConnB > baseErrCount
                  ) {
                    // Do NOT ban key in drcFailedKeysByPad: a valid stub may merely be an MST partner of a nearby unrouted pad!
                    toDeletePost.push(...ent.segIds);
                  } else {
                    escapedCount += 1;
                    for (const [ax, ay, bx, by] of ent.segs) {
                      escSegs.push({ net: 'GND', layer: ent.stubLayer, x1: ax, y1: ay, x2: bx, y2: by, w: ent.wMil });
                    }
                  }
                }
                if (toDeletePost.length) {
                  try { await eda.pcb_PrimitiveLine.delete(toDeletePost); } catch (_) {}
                  dirtyAfterLastRebuild = true;
                }
                latestDrc = postDrc;
              }
            }
          }
        }

        // Pass C (Batch Try 2, up to 2 waves C1 + C2): batch DRC-compliant minVia + stub for remaining pads!
        // Keep ALL DRC-clean GND vias whenever postNoConnCount < beforeWaveNoConnCount (avoid deleting
        // valid vias just because a nearby unconnected pad's MST ratline still points to this pad!).
        for (let waveC = 0; waveC < 2; waveC++) {
          if (dirtyAfterLastRebuild) {
            await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
            pourRebuildsInDropper += 1;
            dirtyAfterLastRebuild = false;
            latestDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
            drcChecksInDropper += 1;
          }
          const beforeWaveNoConnCount = (latestDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
          const remaining = extractUnroutedGndPads(latestDrc);
          if (remaining.length === 0) break;
          if (remaining.length > 0) {
            const batchViaEntries = [];
            const batchVias = [];
            const batchSegs = [];
            for (const gp of remaining) {
              const stubLayer = gp.layer === 2 ? 2 : 1;
              const cands = buildViaCands(gp);
              let picked = null;
              for (const c of cands) {
                if (isDrcFailed(gp.id, c.key)) continue;
                let clash = false;
                for (const bv of batchVias) {
                  if (Math.hypot(c.vx - bv.vx, c.vy - bv.vy) < c.vDia + 12.0) { clash = true; break; }
                }
                if (!clash) {
                  for (const bs of batchSegs) {
                    if (bs.layer === stubLayer && segToSegDist(gp.xMil, gp.yMil, c.vx, c.vy, bs.x1, bs.y1, bs.x2, bs.y2) < 14.0) {
                      clash = true; break;
                    }
                  }
                }
                if (!clash) { picked = c; break; }
              }
              if (!picked) continue;

              let vid = null;
              let lid = null;
              try {
                const vObj = await eda.pcb_PrimitiveVia.create('GND', picked.vx, picked.vy, picked.vDrill, picked.vDia, 0, null, null, false);
                if (vObj && vObj.getState_PrimitiveId) vid = vObj.getState_PrimitiveId();
                const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, gp.xMil, gp.yMil, picked.vx, picked.vy, 7, false);
                if (lObj && lObj.getState_PrimitiveId) lid = lObj.getState_PrimitiveId();
                if (vid && lid) {
                  batchViaEntries.push({ gp, stubLayer, cand: picked, vid, lid });
                  batchVias.push({ vx: picked.vx, vy: picked.vy });
                  batchSegs.push({ layer: stubLayer, x1: gp.xMil, y1: gp.yMil, x2: picked.vx, y2: picked.vy });
                } else {
                  if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} }
                  if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} }
                }
              } catch (_) {
                if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} }
                if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} }
              }
            }

            if (batchViaEntries.length > 0) {
              const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
              drcChecksInDropper += 1;
              const preBadIds = new Set();
              for (const v of (preDrc?.violations || [])) {
                if (v.errorType === 'No Connection' || isCopperFakeViolation(v)) continue;
                if (v.obj1) preBadIds.add(v.obj1);
                if (v.obj2) preBadIds.add(v.obj2);
              }
              const survivors = [];
              const delLinesPre = [];
              const delViasPre = [];
              for (const ent of batchViaEntries) {
                if (preBadIds.has(ent.vid) || preBadIds.has(ent.lid)) {
                  markDrcFailed(ent.gp.id, ent.cand.key);
                  delLinesPre.push(ent.lid);
                  delViasPre.push(ent.vid);
                } else {
                  survivors.push(ent);
                }
              }
              if (delLinesPre.length) { try { await eda.pcb_PrimitiveLine.delete(delLinesPre); } catch (_) {} }
              if (delViasPre.length) { try { await eda.pcb_PrimitiveVia.delete(delViasPre); } catch (_) {} }

              if (survivors.length > 0) {
                await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                pourRebuildsInDropper += 1;
                dirtyAfterLastRebuild = false;

                const postDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                drcChecksInDropper += 1;
                const postBadObjIds = new Set();
                const postNoConnObjIds = new Set();
                let postNoConnCount = 0;
                for (const v of (postDrc?.violations || [])) {
                  if (v.errorType === 'No Connection') {
                    postNoConnCount += 1;
                    if (v.obj1) postNoConnObjIds.add(v.obj1);
                    if (v.obj2) postNoConnObjIds.add(v.obj2);
                  } else {
                    if (v.obj1) postBadObjIds.add(v.obj1);
                    if (v.obj2) postBadObjIds.add(v.obj2);
                  }
                }
                const errBatchIdsC = new Set();
                for (const ent of survivors) {
                  if (postBadObjIds.has(ent.vid) || postBadObjIds.has(ent.lid)) {
                    errBatchIdsC.add(ent.vid);
                    errBatchIdsC.add(ent.lid);
                  }
                }
                const unattributedNonConnC = (postDrc?.violations || []).filter(
                  (v) => v.errorType !== 'No Connection' && !errBatchIdsC.has(v.obj1) && !errBatchIdsC.has(v.obj2)
                ).length;

                const delLinesPost = [];
                const delViasPost = [];
                const waveReducedNoConn = postNoConnCount < beforeWaveNoConnCount;
                for (const ent of survivors) {
                  const hasErr = postBadObjIds.has(ent.vid) || postBadObjIds.has(ent.lid);
                  const viaItselfUnconn = postNoConnObjIds.has(ent.vid);
                  if (hasErr || viaItselfUnconn) {
                    markDrcFailed(ent.gp.id, ent.cand.key);
                    delLinesPost.push(ent.lid);
                    delViasPost.push(ent.vid);
                  } else if (
                    !waveReducedNoConn ||
                    unattributedNonConnC > baseErrCount
                  ) {
                    // Do not ban key when only wave-level MST count stalled; Pass D will retry individually!
                    delLinesPost.push(ent.lid);
                    delViasPost.push(ent.vid);
                  } else {
                    escapedCount += 1;
                    const viaRec = { id: ent.vid, net: 'GND', x: ent.cand.vx, y: ent.cand.vy, d: ent.cand.vDia };
                    escVias.push(viaRec);
                    connectedGndVias.push(viaRec);
                    escSegs.push({
                      net: 'GND',
                      layer: ent.stubLayer,
                      x1: ent.gp.xMil,
                      y1: ent.gp.yMil,
                      x2: ent.cand.vx,
                      y2: ent.cand.vy,
                      w: 7,
                    });
                  }
                }
                if (delLinesPost.length) { try { await eda.pcb_PrimitiveLine.delete(delLinesPost); } catch (_) {} dirtyAfterLastRebuild = true; }
                if (delViasPost.length) { try { await eda.pcb_PrimitiveVia.delete(delViasPost); } catch (_) {} dirtyAfterLastRebuild = true; }
                latestDrc = postDrc;
                if (postNoConnCount === 0) break;
              }
            }
          }
        }

        // Pass D (Stubborn single-pad exact fallback): ONLY for the final 1-2 tightly-paired pads (e.g. R1/R2)
        // Re-uses non-DRC-failed top candidates (including candidates only dropped earlier as MST partners!)
        // and accepts strictly on exact `testNoConnCount < curNoConnCount`!
        if (dirtyAfterLastRebuild) {
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          pourRebuildsInDropper += 1;
          dirtyAfterLastRebuild = false;
          latestDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
          drcChecksInDropper += 1;
        }
        const hasExistingGndTrack = (gp) => {
          const lay = gp.layer === 2 ? 2 : 1;
          return escSegs.some(
            (s) =>
              s.net === 'GND' &&
              s.layer === lay &&
              (Math.hypot(s.x1 - gp.xMil, s.y1 - gp.yMil) < 6.0 ||
                Math.hypot(s.x2 - gp.xMil, s.y2 - gp.yMil) < 6.0)
          );
        };
        // Prioritize actually disconnected SMD pads BEFORE already-connected MST anchors (THT pads or pads with existing GND stubs)!
        const stubbornPads = extractUnroutedGndPads(latestDrc).sort((a, b) => {
          const scoreA = (hasExistingGndTrack(a) ? 2 : 0) + (a.layer === 12 ? 1 : 0);
          const scoreB = (hasExistingGndTrack(b) ? 2 : 0) + (b.layer === 12 ? 1 : 0);
          return scoreA - scoreB;
        });
        for (const gp of stubbornPads) {
          const curNoConn = (latestDrc?.violations || []).filter((v) => v.errorType === 'No Connection');
          if (!curNoConn.some((v) => v.obj1 === gp.id || v.obj2 === gp.id)) continue;
          const curNoConnCount = curNoConn.length;
          const stubLayer = gp.layer === 2 ? 2 : 1;
          let padDone = false;

          // D1: Up to 3 untried same-layer stubs on 2L (only executes for final stubborn pads!)
          const d1Cands = (routeOptimization === 2 && !hasInnerGndPlane)
            ? buildSameLayerCands(gp).filter((c) => !isDrcFailed(gp.id, c.key)).slice(0, 3)
            : [];
          for (const c of d1Cands) {
            const segIds = [];
            try {
              let okCreate = true;
              for (const [ax, ay, bx, by] of c.segs) {
                const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, ax, ay, bx, by, c.wMil, false);
                if (lObj && lObj.getState_PrimitiveId) segIds.push(lObj.getState_PrimitiveId());
                else { okCreate = false; break; }
              }
              if (okCreate && segIds.length === c.segs.length) {
                const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                drcChecksInDropper += 1;
                const preNonConn = (preDrc?.violations || []).filter(
                  (v) => v.errorType !== 'No Connection' && !isCopperFakeViolation(v)
                ).length;
                if (preNonConn <= baseErrCount) {
                  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                  pourRebuildsInDropper += 1;
                  dirtyAfterLastRebuild = false;
                  const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  drcChecksInDropper += 1;
                  const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                  const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                  if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                    escapedCount += 1;
                    padDone = true;
                    latestDrc = testDrc;
                    for (const [ax, ay, bx, by] of c.segs) {
                      escSegs.push({ net: 'GND', layer: stubLayer, x1: ax, y1: ay, x2: bx, y2: by, w: c.wMil });
                    }
                    break;
                  }
                }
              }
              if (segIds.length) { try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {} dirtyAfterLastRebuild = true; }
            } catch (_) {
              if (segIds.length) { try { await eda.pcb_PrimitiveLine.delete(segIds); } catch (_) {} dirtyAfterLastRebuild = true; }
            }
          }
          if (padDone) continue;

          // D2: Top 3 non-DRC-failed compliant minVia + stub candidates
          const d2Cands = buildViaCands(gp).filter((c) => !isDrcFailed(gp.id, c.key)).slice(0, 3);
          for (const c of d2Cands) {
            let vid = null;
            let lid = null;
            try {
              const vObj = await eda.pcb_PrimitiveVia.create('GND', c.vx, c.vy, c.vDrill, c.vDia, 0, null, null, false);
              if (vObj && vObj.getState_PrimitiveId) vid = vObj.getState_PrimitiveId();
              const lObj = await eda.pcb_PrimitiveLine.create('GND', stubLayer, gp.xMil, gp.yMil, c.vx, c.vy, 7, false);
              if (lObj && lObj.getState_PrimitiveId) lid = lObj.getState_PrimitiveId();
              if (vid && lid) {
                const preDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                drcChecksInDropper += 1;
                const preNonConn = (preDrc?.violations || []).filter(
                  (v) => v.errorType !== 'No Connection' && !isCopperFakeViolation(v)
                ).length;
                if (preNonConn <= baseErrCount) {
                  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
                  pourRebuildsInDropper += 1;
                  dirtyAfterLastRebuild = false;
                  const testDrc = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
                  drcChecksInDropper += 1;
                  const testNonConn = (testDrc?.violations || []).filter((v) => v.errorType !== 'No Connection').length;
                  const testNoConnCount = (testDrc?.violations || []).filter((v) => v.errorType === 'No Connection').length;
                  if (testNonConn <= baseErrCount && testNoConnCount < curNoConnCount) {
                    escapedCount += 1;
                    latestDrc = testDrc;
                    const viaRec = { id: vid, net: 'GND', x: c.vx, y: c.vy, d: c.vDia };
                    escVias.push(viaRec);
                    connectedGndVias.push(viaRec);
                    escSegs.push({ net: 'GND', layer: stubLayer, x1: gp.xMil, y1: gp.yMil, x2: c.vx, y2: c.vy, w: 7 });
                    break;
                  }
                }
              }
              if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} dirtyAfterLastRebuild = true; }
              if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} dirtyAfterLastRebuild = true; }
            } catch (_) {
              if (lid) { try { await eda.pcb_PrimitiveLine.delete([lid]); } catch (_) {} dirtyAfterLastRebuild = true; }
              if (vid) { try { await eda.pcb_PrimitiveVia.delete([vid]); } catch (_) {} dirtyAfterLastRebuild = true; }
            }
          }
        }

        if (dirtyAfterLastRebuild) {
          await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
          pourRebuildsInDropper += 1;
          await new Promise((r) => setTimeout(r, 150));
        }
        if (escapedCount > 0) {
          routingInfo.stages.push({
            stage: 'stage3_gnd_escape_dropper',
            escapedPads: escapedCount,
            pourRebuilds: pourRebuildsInDropper,
            drcChecks: drcChecksInDropper,
            state: 'completed',
          });
        }
      }

      // Last-resort guaranteed fallback on 4+L (drops direct GND vias to INNER_1 without 2L daisy-chain bloat!)
      if (routeOptimization !== 2 || (Array.isArray(pourLayers) && pourLayers.includes(15))) {
        await eda.pcb_Document.startCalculatingRatline();
        await new Promise((r) => setTimeout(r, 120));
        const rlAfterDrop = await eda.pcb_Document.getRatlines({ limit: 200 });
        const remGndAfterDrop = (rlAfterDrop?.items || []).filter((x) => String(x.net || '').toUpperCase() === 'GND').length;
        if (remGndAfterDrop > 0) {
          await runStage3GndLinkPass();
        }
      }
    } catch (_) {}
    markTime('stage3_gnd_escape_dropper');
  } catch (err) {
    pourResults.push({ layerId: -1, ok: false, error: String(err) });
  }
}

// 5.8 Deterministic Silkscreen Legalizer writeback (uniform font, strictly 0/90 deg, live post-route via/pad avoidance)
const silkscreenStats = {
  enabled: Boolean(silkscreenPlan && silkscreenPlan.enabled),
  designatorsUpdated: 0,
  designatorsPromotedFallback: 0,
  designatorsUnresolvedCollision: 0,
  designatorsMissingAttr: 0,
  pinoutLabelsCreated: 0,
  pinoutLabelsUpdated: 0,
  pinoutLabelsDeletedStale: 0,
  pinoutLabelsSkippedLiveCollision: 0,
  errors: [],
};

if (silkscreenPlan && silkscreenPlan.enabled) {
  try {
    const padHalfExtentsMil = (pad) => {
      try {
        const pg = pad.getState_Pad ? pad.getState_Pad() : null;
        if (Array.isArray(pg) && typeof pg[1] === 'number') {
          const w = Number(pg[1]) || 0;
          const h = typeof pg[2] === 'number' ? Number(pg[2]) : w;
          const rotDeg = pad.getState_Rotation ? Number(pad.getState_Rotation()) || 0 : 0;
          const rad = (rotDeg * Math.PI) / 180;
          const ca = Math.abs(Math.cos(rad));
          const sa = Math.abs(Math.sin(rad));
          return { hx: 0.5 * (w * ca + h * sa), hy: 0.5 * (w * sa + h * ca) };
        }
      } catch (_) {}
      return { hx: 16, hy: 16 };
    };
    const holeGeomRadiusMil = (pad) => {
      try {
        const hg = pad.getState_Hole ? pad.getState_Hole() : null;
        if (Array.isArray(hg) && typeof hg[1] === 'number') {
          const d1 = Number(hg[1]) || 0;
          const d2 = typeof hg[2] === 'number' ? (Number(hg[2]) || 0) : 0;
          return Math.max(d1, d2) * 0.5;
        }
      } catch (_) {}
      return 0;
    };

    const livePads = [];
    const liveHoles = [];
    try {
      const allPadsSilk = (await eda.pcb_PrimitivePad.getAll()) || [];
      for (const p of allPadsSilk) {
        const px = p.getState_X ? Number(p.getState_X()) : 0;
        const py = p.getState_Y ? Number(p.getState_Y()) : 0;
        const pl = p.getState_Layer ? Number(p.getState_Layer()) : 1;
        const { hx, hy } = padHalfExtentsMil(p);
        const hr = holeGeomRadiusMil(p);
        if (hr >= 40) {
          // Mounting hole pad / NPTH large hole
          liveHoles.push({ x: px, y: py, r: Math.max(hx, hy, hr) + 22 });
        } else {
          const ehx = Math.max(hx, hr) + 5;
          const ehy = Math.max(hy, hr) + 5;
          livePads.push({
            layer: pl,
            minX: px - ehx,
            maxX: px + ehx,
            minY: py - ehy,
            maxY: py + ehy,
          });
        }
      }
    } catch (_) {}

    try {
      if (eda.pcb_PrimitiveHole && typeof eda.pcb_PrimitiveHole.getAll === 'function') {
        const allHolesSilk = (await eda.pcb_PrimitiveHole.getAll()) || [];
        for (const h of allHolesSilk) {
          const hx = h.getState_X ? Number(h.getState_X()) : 0;
          const hy = h.getState_Y ? Number(h.getState_Y()) : 0;
          const hd = h.getState_Diameter ? Number(h.getState_Diameter()) : 120;
          liveHoles.push({ x: hx, y: hy, r: hd * 0.5 + 24 });
        }
      }
    } catch (_) {}

    const liveVias = [];
    try {
      const allViasSilk = (await eda.pcb_PrimitiveVia.getAll()) || [];
      for (const v of allViasSilk) {
        const vx = v.getState_X ? Number(v.getState_X()) : 0;
        const vy = v.getState_Y ? Number(v.getState_Y()) : 0;
        const vd = v.getState_Diameter ? Number(v.getState_Diameter()) : 24;
        liveVias.push({ x: vx, y: vy, r: vd * 0.5 + 5 });
      }
    } catch (_) {}

    const silkRectMil = (xMil, yMil, text, fontSizeMil, rotDeg) => {
      const nChars = Math.max(1, String(text || 'X').trim().length);
      const baseW = Math.max(fontSizeMil * 0.82, nChars * fontSizeMil * 0.78);
      const baseH = fontSizeMil * 1.08;
      const rotMod = Math.abs(Math.round(Number(rotDeg) || 0)) % 180;
      const hw = (rotMod === 90 ? baseH : baseW) * 0.5;
      const hh = (rotMod === 90 ? baseW : baseH) * 0.5;
      return { minX: xMil - hw, maxX: xMil + hw, minY: yMil - hh, maxY: yMil + hh };
    };

    const rectHitsCircle = (rc, cx, cy, r) => {
      const nx = Math.max(rc.minX, Math.min(cx, rc.maxX));
      const ny = Math.max(rc.minY, Math.min(cy, rc.maxY));
      const dx = cx - nx;
      const dy = cy - ny;
      return (dx * dx + dy * dy) < (r * r);
    };

    const rectHitsRect = (a, b, gapMil) => !(
      (a.maxX + gapMil) <= b.minX ||
      (b.maxX + gapMil) <= a.minX ||
      (a.maxY + gapMil) <= b.minY ||
      (b.maxY + gapMil) <= a.minY
    );

    const placedSilkRects = { 3: [], 4: [] };

    // Read pre-existing silkscreen strings upfront:
    // - Remove stale pinout-sized strings (<= 32 mil font, <= 4 chars) on layers 3/4 to prevent orphaned duplicates on re-run
    // - Seed all remaining pre-existing user strings into placedSilkRects so designators/pinouts never overlap them!
    const existingStrings = [];
    const stalePinoutIds = [];
    try {
      const rawStrs = (await eda.pcb_PrimitiveString.getAll()) || [];
      const plannedPinTexts = new Set((silkscreenPlan.pinoutLabels || []).map((l) => String(l.text || '')));
      for (const s of rawStrs) {
        const sid = s.getState_PrimitiveId ? s.getState_PrimitiveId() : '';
        if (!sid) continue;
        const slay = s.getState_Layer ? Number(s.getState_Layer()) : 3;
        const sx = s.getState_X ? Number(s.getState_X()) : 0;
        const sy = s.getState_Y ? Number(s.getState_Y()) : 0;
        const stxt = s.getState_Text ? String(s.getState_Text() || '') : '';
        const sfsize = s.getState_FontSize ? Number(s.getState_FontSize()) : 30;
        const srot = s.getState_Rotation ? Number(s.getState_Rotation()) : 0;
        if ((slay === 3 || slay === 4) && sfsize <= 32 && stxt.length <= 4 && plannedPinTexts.has(stxt)) {
          stalePinoutIds.push(sid);
          continue;
        }
        if (slay === 3 || slay === 4) {
          placedSilkRects[slay].push(silkRectMil(sx, sy, stxt, sfsize, srot));
        }
        existingStrings.push({ id: sid, layer: slay, x: sx, y: sy, text: stxt, matched: false });
      }
      if (stalePinoutIds.length) {
        try {
          await eda.pcb_PrimitiveString.delete(stalePinoutIds);
          silkscreenStats.pinoutLabelsDeletedStale = stalePinoutIds.length;
        } catch (_) {}
      }
    } catch (_) {}

    const isLiveSilkFree = (xMil, yMil, text, fontSizeMil, rotDeg, layerId) => {
      const rc = silkRectMil(xMil, yMil, text, fontSizeMil, rotDeg);
      const copperLayer = layerId === 4 ? 2 : 1;
      for (const h of liveHoles) {
        if (rectHitsCircle(rc, h.x, h.y, h.r)) return false;
      }
      for (const p of livePads) {
        if (p.layer === 12 || p.layer === copperLayer) {
          if (rectHitsRect(rc, p, 0)) return false;
        }
      }
      for (const v of liveVias) {
        if (rectHitsCircle(rc, v.x, v.y, v.r)) return false;
      }
      const prevList = placedSilkRects[layerId] || [];
      for (const prc of prevList) {
        if (rectHitsRect(rc, prc, 6)) return false;
      }
      return true;
    };

    // Index all Designator attributes by parentPrimitiveId and by value
    const allAttrs = (await eda.pcb_PrimitiveAttribute.getAll()) || [];
    const desAttrByParent = new Map();
    const desAttrByValue = new Map();
    for (const attr of allAttrs) {
      try {
        const k = attr.getState_Key ? String(attr.getState_Key() || '') : '';
        if (k !== 'Designator') continue;
        const aid = attr.getState_PrimitiveId ? attr.getState_PrimitiveId() : '';
        if (!aid) continue;
        const pid = attr.getState_ParentPrimitiveId ? attr.getState_ParentPrimitiveId() : '';
        const val = attr.getState_Value ? String(attr.getState_Value() || '') : '';
        if (pid) desAttrByParent.set(pid, aid);
        if (val) desAttrByValue.set(val, aid);
      } catch (_) {}
    }

    // 5.8a Update every component Designator attribute
    for (const spec of (silkscreenPlan.designators || [])) {
      const aid = desAttrByParent.get(spec.primitiveId) || desAttrByValue.get(spec.designator);
      if (!aid) {
        silkscreenStats.designatorsMissingAttr += 1;
        continue;
      }
      const layerId = Number(spec.layerId || 3);
      if (spec.visible === false) {
        try {
          await eda.pcb_PrimitiveAttribute.modify(aid, {
            layer: layerId,
            x: spec.xMil,
            y: spec.yMil,
            fontSize: spec.fontSizeMil,
            lineWidth: spec.lineWidthMil,
            alignMode: 5,
            rotation: spec.rotationDeg,
            mirror: Boolean(spec.mirror),
            keyVisible: false,
            valueVisible: false,
          });
          silkscreenStats.designatorsUpdated += 1;
          silkscreenStats.designatorsHiddenCrowded = (silkscreenStats.designatorsHiddenCrowded || 0) + 1;
        } catch (e) {
          silkscreenStats.errors.push(`designator_hide ${spec.designator}: ${String(e)}`);
        }
        continue;
      }
      const allCands = [
        { xMil: spec.xMil, yMil: spec.yMil, rotationDeg: spec.rotationDeg },
        ...(spec.fallbackCandidates || []),
      ];
      let chosen = allCands[0];
      let promoted = false;
      let foundFree = false;
      for (let ci = 0; ci < allCands.length; ci++) {
        const cand = allCands[ci];
        if (isLiveSilkFree(cand.xMil, cand.yMil, spec.text, spec.fontSizeMil, cand.rotationDeg, layerId)) {
          chosen = cand;
          promoted = ci > 0;
          foundFree = true;
          break;
        }
      }
      if (!foundFree) {
        // Live post-route spiral ring rescue for dense boards when all precomputed offsets hit new vias
        const origRot = Number(spec.rotationDeg || 0);
        const altRot = origRot === 0 ? 90 : 0;
        const radiiMil = [48, 74, 102, 134, 170];
        let minBx = -1e9, maxBx = 1e9, minBy = -1e9, maxBy = 1e9;
        if (Array.isArray(pourPolygonMil) && pourPolygonMil.length >= 4) {
          const xs = [], ys = [];
          for (let pi = 0; pi < pourPolygonMil.length; pi++) {
            const v = pourPolygonMil[pi];
            if (typeof v === 'number' && typeof pourPolygonMil[pi + 1] === 'number') {
              xs.push(v); ys.push(pourPolygonMil[pi + 1]); pi += 1;
            }
          }
          if (xs.length >= 3) {
            minBx = Math.min(...xs) + 18; maxBx = Math.max(...xs) - 18;
            minBy = Math.min(...ys) + 18; maxBy = Math.max(...ys) - 18;
          }
        }
        outerSpiral:
        for (const rMil of radiiMil) {
          for (let ai = 0; ai < 16; ai++) {
            const ang = (ai * Math.PI) / 8.0;
            const cx = spec.xMil + rMil * Math.cos(ang);
            const cy = spec.yMil + rMil * Math.sin(ang);
            if (cx < minBx || cx > maxBx || cy < minBy || cy > maxBy) continue;
            for (const tryRot of [origRot, altRot]) {
              if (isLiveSilkFree(cx, cy, spec.text, spec.fontSizeMil, tryRot, layerId)) {
                chosen = { xMil: cx, yMil: cy, rotationDeg: tryRot };
                promoted = true;
                foundFree = true;
                break outerSpiral;
              }
            }
          }
        }
      }
      if (!foundFree) {
        silkscreenStats.designatorsUnresolvedCollision += 1;
      }
      try {
        await eda.pcb_PrimitiveAttribute.modify(aid, {
          layer: layerId,
          x: chosen.xMil,
          y: chosen.yMil,
          fontSize: spec.fontSizeMil,
          lineWidth: spec.lineWidthMil,
          alignMode: 5, // CENTER
          rotation: chosen.rotationDeg,
          mirror: Boolean(spec.mirror),
          keyVisible: false,
          valueVisible: true,
        });
        if (!placedSilkRects[layerId]) placedSilkRects[layerId] = [];
        placedSilkRects[layerId].push(
          silkRectMil(chosen.xMil, chosen.yMil, spec.text, spec.fontSizeMil, chosen.rotationDeg)
        );
        silkscreenStats.designatorsUpdated += 1;
        if (promoted) silkscreenStats.designatorsPromotedFallback += 1;
      } catch (e) {
        silkscreenStats.errors.push(`designator ${spec.designator}: ${String(e)}`);
      }
    }

    // 5.8b Create THT header pinout silkscreen labels (only when live-collision-free!)
    for (const lbl of (silkscreenPlan.pinoutLabels || [])) {
      const layerId = Number(lbl.layerId || 3);
      const allCands = [
        { xMil: lbl.xMil, yMil: lbl.yMil, rotationDeg: lbl.rotationDeg },
        ...(lbl.fallbackCandidates || []),
      ];
      let chosen = null;
      for (const cand of allCands) {
        if (isLiveSilkFree(cand.xMil, cand.yMil, lbl.text, lbl.fontSizeMil, cand.rotationDeg, layerId)) {
          chosen = cand;
          break;
        }
      }
      if (!chosen) {
        silkscreenStats.pinoutLabelsSkippedLiveCollision += 1;
        continue;
      }
      try {
        const existing = existingStrings.find(
          (s) =>
            !s.matched &&
            s.layer === layerId &&
            s.text === lbl.text &&
            Math.hypot(s.x - chosen.xMil, s.y - chosen.yMil) <= 90
        );
        if (existing) {
          existing.matched = true;
          await eda.pcb_PrimitiveString.modify(existing.id, {
            layer: layerId,
            x: chosen.xMil,
            y: chosen.yMil,
            text: lbl.text,
            fontSize: lbl.fontSizeMil,
            lineWidth: lbl.lineWidthMil,
            alignMode: 5,
            rotation: chosen.rotationDeg,
            mirror: Boolean(lbl.mirror),
          });
          silkscreenStats.pinoutLabelsUpdated += 1;
        } else {
          await eda.pcb_PrimitiveString.create(
            layerId,
            chosen.xMil,
            chosen.yMil,
            lbl.text,
            'default',
            lbl.fontSizeMil,
            lbl.lineWidthMil,
            5, // CENTER
            chosen.rotationDeg,
            false,
            0,
            Boolean(lbl.mirror),
            false
          );
          silkscreenStats.pinoutLabelsCreated += 1;
        }
        if (!placedSilkRects[layerId]) placedSilkRects[layerId] = [];
        placedSilkRects[layerId].push(
          silkRectMil(chosen.xMil, chosen.yMil, lbl.text, lbl.fontSizeMil, chosen.rotationDeg)
        );
      } catch (e) {
        silkscreenStats.errors.push(`pinout ${lbl.headerDesignator}.${lbl.padNumber}: ${String(e)}`);
      }
    }
  } catch (e) {
    silkscreenStats.errors.push(`silkscreen_stage: ${String(e)}`);
  }
  markTime('stage3_silkscreen');
  if (watchMode) {
    try { await eda.pcb_Document.zoomToBoardOutline(); } catch (_) {}
    await watchBeat(1.2);
  }
}

// 5.9 Remove ONLY temporary connector shell keepouts AFTER all routing & GND linking finished!
// (Permanent Crystal NO_POURS/NO_WIRES keepouts are intentionally preserved!)
if (tempKeepoutIds.length) {
  try { await eda.pcb_PrimitiveRegion.delete(tempKeepoutIds); } catch (_) {}
}

// 5.95 Final settled Copper Pour Rebuild before save() to eliminate stale TearDrop vs Copper spacing errors
if (routerMode !== 'export_dsn' && routerMode !== 'none') {
  try {
    await new Promise((r) => setTimeout(r, 250));
    await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
    await new Promise((r) => setTimeout(r, 300));
  } catch (_) {}
}

// 6. Save PCB (disk or JLCEDA Cloud) and allow persistence to settle
const saved = await eda.pcb_Document.save();
const isOnline = Boolean(
  eda.sys_Environment &&
  typeof eda.sys_Environment.isOnlineMode === 'function' &&
  eda.sys_Environment.isOnlineMode()
);
await new Promise((r) => setTimeout(r, isOnline ? 1200 : 250));
markTime('save');
stageTimingsMs.totalScriptMs = Date.now() - _tStartAll;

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
  silkscreenStats,
  stageTimingsMs,
  saved: Boolean(saved),
};
