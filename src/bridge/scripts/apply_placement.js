// Lightweight placement-only writeback script for `zhibu-layout place`.
// Strictly moves components to collision-free, overhang-aware coordinates and saves —
// NEVER runs autorouting, pours, or locks components so the AI retains full editability via `easyeda-cli`.

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const placements = args.placements || [];
const clearRouting = Boolean(args.clearRouting);
const targetBoardName = args.boardName || null;
const t0 = Date.now();

// 1. Wait for project & activate populated PCB tab (multi-board safe!)
let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 150));
}
if (!project || !project.uuid) throw new Error('No active project loaded in apply_placement.js');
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
let activePcbTab = null;
for (const candPcb of orderedPcbs) {
  const pcbTab = await eda.dmt_EditorControl.openDocument(candPcb.uuid);
  if (pcbTab) {
    await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
    await eda.dmt_EditorControl.activateDocument(pcbTab);
  }
  const probeComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (probeComps.length > existingComps.length) {
    existingComps = probeComps;
    activePcbTab = pcbTab;
  }
  if (probeComps.length >= Math.max(1, Math.floor(placements.length * 0.8)) || orderedPcbs.length === 1) break;
}

// 1.5 Integrity guard: NEVER clear routes or save onto an incomplete / wrong PCB document!
if (placements.length >= 3 && existingComps.length < Math.floor(placements.length * 0.8)) {
  throw new Error(
    `INCOMPLETE_PCB_GUARD: Opened PCB only has ${existingComps.length} components, expected ~${placements.length}. ` +
    'Refusing to clear routing or save to protect board integrity.'
  );
}

// 2. Safety guard: refuse to silently wipe existing routed traces unless --clear-routing was explicitly passed
const isCopperLayer = (lid) => lid === 1 || lid === 2 || (lid >= 15 && lid <= 22);
const allLinesInit = (await eda.pcb_PrimitiveLine.getAll()) || [];
const existingLines = allLinesInit.filter((ln) => isCopperLayer(Number(ln.getState_Layer ? ln.getState_Layer() : 0)));
if (existingLines.length > 0 && !clearRouting) {
  throw new Error(
    `ROUTED_BOARD_GUARD: PCB already contains ${existingLines.length} routed tracks. ` +
    'Pass --clear-routing to confirm clearing existing routes before full placement, ' +
    'or adjust individual parts incrementally via official easyeda-cli.'
  );
}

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
let clearedExistingTracks = 0;
let groupId = null;

try {
  const cg = await eda.pcb_Document.beginCommandGroup('zhibu-place-only');
  groupId = cg && cg.groupId ? cg.groupId : null;

  if (clearRouting) {
    try {
      const lockedLineIds = existingLines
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
      clearedExistingTracks = existingLines.length;
      try { await eda.pcb_Document.clearRouting('all'); } catch (_) {}
      // Reliable fallback when beta clearRouting('all') leaves residual copper tracks:
      const remLines = ((await eda.pcb_PrimitiveLine.getAll()) || []).filter((ln) =>
        isCopperLayer(Number(ln.getState_Layer ? ln.getState_Layer() : 0))
      );
      if (remLines.length) {
        const remIds = remLines.map((ln) => ln.getState_PrimitiveId()).filter(Boolean);
        for (let i = 0; i < remIds.length; i += 200) {
          const chunk = remIds.slice(i, i + 200);
          try { await eda.pcb_PrimitiveLine.delete(chunk); } catch (_) {
            for (const id of chunk) {
              try { await eda.pcb_PrimitiveLine.modify(id, { primitiveLock: false }); } catch (_) {}
              try { await eda.pcb_PrimitiveLine.delete([id]); } catch (_) {}
            }
          }
        }
      }
      const remArcs = ((await eda.pcb_PrimitiveArc.getAll()) || []).filter((a) =>
        isCopperLayer(Number(a.getState_Layer ? a.getState_Layer() : 0))
      );
      if (remArcs.length) {
        try { await eda.pcb_PrimitiveArc.delete(remArcs.map((a) => a.getState_PrimitiveId()).filter(Boolean)); } catch (_) {}
      }
      const remVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
      if (remVias.length) {
        await eda.pcb_PrimitiveVia.delete(remVias.map((v) => v.getState_PrimitiveId()).filter(Boolean));
      }
      const oldPours = (await eda.pcb_PrimitivePour.getAll()) || [];
      if (oldPours.length) {
        await eda.pcb_PrimitivePour.delete(oldPours.map((p) => p.getState_PrimitiveId()).filter(Boolean));
      }
      const oldRegs = (await eda.pcb_PrimitiveRegion.getAll()) || [];
      const zpRegIds = oldRegs
        .filter((r) => {
          const nm = String(r.getState_RegionName ? r.getState_RegionName() : '');
          return nm.startsWith('_ZP_') || nm.startsWith('_ZHIBU_');
        })
        .map((r) => r.getState_PrimitiveId())
        .filter(Boolean);
      if (zpRegIds.length) {
        await eda.pcb_PrimitiveRegion.delete(zpRegIds);
      }
    } catch (_) {}
  }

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

// Recompute ratlines for quick placement feedback
let initialRatlines = 0;
try {
  await eda.pcb_Document.startCalculatingRatline();
  for (let i = 0; i < 15; i++) {
    const st = await eda.pcb_Document.getCalculatingRatlineStatus();
    if (!st || st === 'idle' || st === 0 || (typeof st === 'object' && !st.active)) break;
    await new Promise((r) => setTimeout(r, 150));
  }
  const rl = await eda.pcb_Document.getRatlines({ limit: 1 });
  if (rl && typeof rl.total === 'number') initialRatlines = rl.total;
} catch (_) {}

const saved = await eda.pcb_Document.save();
const isOnline = Boolean(
  eda.sys_Environment &&
  typeof eda.sys_Environment.isOnlineMode === 'function' &&
  eda.sys_Environment.isOnlineMode()
);
await new Promise((r) => setTimeout(r, isOnline ? 1200 : 250));

return {
  modifiedCount,
  applyErrors,
  clearedExistingTracks,
  initialRatlines,
  saved: Boolean(saved),
  elapsedMs: Date.now() - t0,
};
