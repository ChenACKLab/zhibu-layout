// JLCEDA Pro editor probe script: extract complete PCB & Schematic context (raw mil units).
// Executed via: lceda-pro invoke --session <id> --code-file src/bridge/scripts/parse_board.js

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const targetBoardName = args.boardName || null;
const skipSchematic = Boolean(args.skipSchematic);

let project = null;
for (let attempt = 0; attempt < 30; attempt++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (!project || !project.uuid) {
  throw new Error('No active project loaded in session after waiting 15s.');
}
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const boards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
const schematics = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];

if (pcbs.length === 0) {
  throw new Error(`Project '${project.friendlyName || project.name}' contains no PCB documents.`);
}

const orderedPcbs = [];
if (targetBoardName) {
  const matched = pcbs.find((p) => p.parentBoardName === targetBoardName || p.name === targetBoardName);
  if (matched) orderedPcbs.push(matched);
}
// In JLCEDA Cloud multi-board projects, root PCB1 may omit parentBoardName transiently — prefer populated PCB over blank siblings!
for (const p of pcbs) {
  if (!orderedPcbs.includes(p) && (!p.parentBoardName || p.name === 'PCB1' || p.parentBoardName === 'Board1')) {
    orderedPcbs.push(p);
  }
}
for (const p of pcbs) {
  if (!orderedPcbs.includes(p)) orderedPcbs.push(p);
}

let targetPcb = orderedPcbs[0];
let pcbTabId = null;
let rawComponents = [];
for (const candPcb of orderedPcbs) {
  const tabId = await eda.dmt_EditorControl.openDocument(candPcb.uuid);
  if (tabId) {
    await eda.dmt_EditorControl.waitForDocumentReady(tabId, 30000);
    await eda.dmt_EditorControl.activateDocument(tabId);
  }
  const probeComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  targetPcb = candPcb;
  pcbTabId = tabId;
  rawComponents = probeComps;
  if (probeComps.length > 0 || orderedPcbs.length === 1) break;
}

// 1. Origin, layers, stackup
let canvasOrigin = { offsetX: 0, offsetY: 0 };
try {
  const o = await eda.pcb_Document.getCanvasOrigin();
  if (o && typeof o.offsetX === 'number') canvasOrigin = o;
} catch (_) {}

let copperLayerCount = 2;
try {
  const cnt = await eda.pcb_Layer.getTheNumberOfCopperLayers();
  if (typeof cnt === 'number' && cnt >= 1) copperLayerCount = cnt;
} catch (_) {}

let allLayers = [];
try {
  allLayers = (await eda.pcb_Layer.getAllLayers()) || [];
} catch (_) {}

let stackup = null;
try {
  stackup = await eda.pcb_Layer.getStackup();
} catch (_) {}

// 2. Design rules, net classes, diff pairs, equal-length groups
let ruleConfigName = 'Default';
let ruleConfig = null;
let netClasses = [];
let diffPairs = [];
let eqGroups = [];
try { ruleConfigName = (await eda.pcb_Drc.getCurrentRuleConfigurationName()) || 'Default'; } catch (_) {}
try { ruleConfig = await eda.pcb_Drc.getCurrentRuleConfiguration(); } catch (_) {}
try { netClasses = (await eda.pcb_Drc.getAllNetClasses()) || []; } catch (_) {}
try { diffPairs = (await eda.pcb_Drc.getAllDifferentialPairs()) || []; } catch (_) {}
try { eqGroups = (await eda.pcb_Drc.getAllEqualLengthNetGroups()) || []; } catch (_) {}

// 3. Board outline (EPCB_LayerId.BOARD_OUTLINE = 11)
const BOARD_OUTLINE_LAYER = 11;
const outlinePolylines = [];
try {
  const pls = (await eda.pcb_PrimitivePolyline.getAll(undefined, BOARD_OUTLINE_LAYER)) || [];
  for (const pl of pls) {
    const poly = pl.getState_Polygon ? pl.getState_Polygon() : null;
    outlinePolylines.push({
      id: pl.getState_PrimitiveId ? pl.getState_PrimitiveId() : '',
      polygon: poly && typeof poly.getSource === 'function' ? poly.getSource() : poly,
    });
  }
} catch (_) {}

const outlineLines = [];
try {
  const lns = (await eda.pcb_PrimitiveLine.getAll(undefined, BOARD_OUTLINE_LAYER)) || [];
  for (const ln of lns) {
    outlineLines.push({
      id: ln.getState_PrimitiveId ? ln.getState_PrimitiveId() : '',
      x1: ln.getState_StartX(),
      y1: ln.getState_StartY(),
      x2: ln.getState_EndX(),
      y2: ln.getState_EndY(),
    });
  }
} catch (_) {}

// 4. Keepout / Rule regions
const keepoutRegions = [];
try {
  const regs = (await eda.pcb_PrimitiveRegion.getAll()) || [];
  for (const rg of regs) {
    const poly = rg.getState_ComplexPolygon ? rg.getState_ComplexPolygon() : null;
    keepoutRegions.push({
      id: rg.getState_PrimitiveId ? rg.getState_PrimitiveId() : '',
      layer: rg.getState_Layer ? rg.getState_Layer() : 0,
      ruleType: rg.getState_RuleType ? rg.getState_RuleType() : 'UNKNOWN',
      name: rg.getState_RegionName ? rg.getState_RegionName() : '',
      polygon: poly && typeof poly.getSource === 'function' ? poly.getSource() : poly,
    });
  }
} catch (_) {}

// 5. Components & their pads (reuse probeComps from populated-PCB selection)
if (!rawComponents || rawComponents.length === 0) {
  rawComponents = (await eda.pcb_PrimitiveComponent.getAll()) || [];
}
const componentPadIds = new Set();
const components = [];

for (const comp of rawComponents) {
  const pid = comp.getState_PrimitiveId();
  let pinsRaw = [];
  try {
    pinsRaw = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid)) || [];
  } catch (_) {}

  const pins = [];
  for (const pad of pinsRaw) {
    const padId = pad.getState_PrimitiveId ? pad.getState_PrimitiveId() : '';
    if (padId) componentPadIds.add(padId);
    const padGeom = pad.getState_Pad ? pad.getState_Pad() : null;
    const holeGeom = pad.getState_Hole ? pad.getState_Hole() : null;
    pins.push({
      padId,
      padNumber: String(pad.getState_PadNumber ? pad.getState_PadNumber() : ''),
      net: pad.getState_Net ? pad.getState_Net() : null,
      layer: pad.getState_Layer ? pad.getState_Layer() : 1,
      x: pad.getState_X ? pad.getState_X() : 0,
      y: pad.getState_Y ? pad.getState_Y() : 0,
      rotation: pad.getState_Rotation ? pad.getState_Rotation() : 0,
      pad: padGeom,
      hole: holeGeom,
    });
  }

  let footprintVal = '';
  let footprintUuid = null;
  let footprintLibUuid = null;
  try {
    const fp = comp.getState_Footprint ? comp.getState_Footprint() : null;
    if (typeof fp === 'string') {
      footprintVal = fp;
    } else if (fp) {
      footprintVal = String(fp.name || fp.uuid || '');
      footprintUuid = fp.uuid || fp.footprintUuid || null;
      footprintLibUuid = fp.libraryUuid || project.uuid || null;
    }
  } catch (_) {}

  let otherProps = {};
  try {
    otherProps = (comp.getState_OtherProperty ? comp.getState_OtherProperty() : {}) || {};
  } catch (_) {}

  components.push({
    primitiveId: pid,
    designator: comp.getState_Designator ? (comp.getState_Designator() || '') : '',
    name: comp.getState_Name ? (comp.getState_Name() || '') : '',
    supplier: comp.getState_Supplier ? (comp.getState_Supplier() || null) : null,
    supplierId: comp.getState_SupplierId ? (comp.getState_SupplierId() || null) : null,
    manufacturer: comp.getState_Manufacturer ? (comp.getState_Manufacturer() || null) : null,
    manufacturerId: comp.getState_ManufacturerId ? (comp.getState_ManufacturerId() || null) : null,
    footprint: footprintVal,
    footprintUuid,
    footprintLibUuid,
    layer: comp.getState_Layer ? comp.getState_Layer() : 1,
    x: comp.getState_X ? comp.getState_X() : 0,
    y: comp.getState_Y ? comp.getState_Y() : 0,
    rotation: comp.getState_Rotation ? comp.getState_Rotation() : 0,
    locked: Boolean(comp.getState_PrimitiveLock ? comp.getState_PrimitiveLock() : false),
    otherProperty: otherProps,
    pins,
  });
}

// 5.5 Fetch unique footprint `.elib` files to extract true asymmetric Layer-48/silkscreen courtyards
const footprintFiles = {};
try {
  if (eda.sys_FileManager && typeof eda.sys_FileManager.getFootprintFileByFootprintUuid === 'function') {
    const seenFp = new Map();
    for (const c of components) {
      if (c.footprintUuid && !seenFp.has(c.footprintUuid)) {
        seenFp.set(c.footprintUuid, c.footprintLibUuid || project.uuid);
      }
    }
    for (const [fpUuid, libUuid] of seenFp.entries()) {
      try {
        const f = await eda.sys_FileManager.getFootprintFileByFootprintUuid(fpUuid, libUuid);
        if (f) {
          const b64 = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
            reader.onerror = () => reject(new Error('FileReader failed'));
            reader.readAsDataURL(f);
          });
          if (b64) footprintFiles[fpUuid] = b64;
        }
      } catch (_) {}
    }
  }
} catch (_) {}

// 6. Standalone pads (detect mounting holes not owned by any component)
const standalonePads = [];
try {
  const allPads = (await eda.pcb_PrimitivePad.getAll()) || [];
  for (const pad of allPads) {
    const padId = pad.getState_PrimitiveId ? pad.getState_PrimitiveId() : '';
    if (componentPadIds.has(padId)) continue;
    standalonePads.push({
      id: padId,
      padNumber: String(pad.getState_PadNumber ? pad.getState_PadNumber() : ''),
      net: pad.getState_Net ? pad.getState_Net() : null,
      layer: pad.getState_Layer ? pad.getState_Layer() : 12,
      x: pad.getState_X ? pad.getState_X() : 0,
      y: pad.getState_Y ? pad.getState_Y() : 0,
      pad: pad.getState_Pad ? pad.getState_Pad() : null,
      hole: pad.getState_Hole ? pad.getState_Hole() : null,
    });
  }
} catch (_) {}

// 7. Schematic component coordinates for functional clustering (optional; skipped for fast audit/rules/silkscreen)
const schematicComponents = [];
if (!skipSchematic) {
try {
  const targetSch = schematics.find((s) => s.parentBoardName === targetPcb.parentBoardName) || schematics[0];
  if (targetSch && Array.isArray(targetSch.page)) {
    for (const page of targetSch.page) {
      const schTab = await eda.dmt_EditorControl.openDocument(page.uuid);
      if (schTab) {
        await eda.dmt_EditorControl.waitForDocumentReady(schTab, 20000);
        await eda.dmt_EditorControl.activateDocument(schTab);
      }
      const schComps = (await eda.sch_PrimitiveComponent.getAll()) || [];
      for (const sc of schComps) {
        const des = sc.getState_Designator ? sc.getState_Designator() : '';
        if (!des || des.startsWith('GND') || des.startsWith('VCC')) continue;
        schematicComponents.push({
          sheetName: page.name || 'P1',
          designator: String(des),
          name: sc.getState_Name ? String(sc.getState_Name() || '') : '',
          x: sc.getState_X ? sc.getState_X() : 0,
          y: sc.getState_Y ? sc.getState_Y() : 0,
        });
      }
    }
    // Re-activate PCB tab so editor stays clean
    if (pcbTabId) await eda.dmt_EditorControl.activateDocument(pcbTabId);
  }
} catch (_) {}
}

return {
  project: {
    name: project.friendlyName || project.name || 'UnnamedProject',
    uuid: project.uuid,
    boardName: targetPcb.parentBoardName || (boards[0] ? boards[0].name : 'Board1'),
    pcbUuid: targetPcb.uuid,
    pcbName: targetPcb.name || 'PCB1',
  },
  canvasOrigin,
  copperLayerCount,
  allLayers,
  stackup,
  rules: {
    configName: ruleConfigName,
    config: ruleConfig,
    netClasses,
    diffPairs,
    eqGroups,
  },
  outlinePolylines,
  outlineLines,
  keepoutRegions,
  components,
  footprintFiles,
  standalonePads,
  schematicComponents,
};
