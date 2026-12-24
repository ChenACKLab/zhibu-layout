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
  pourResults,
  saved: Boolean(saved),
};
