// Independent fresh-session verification probe for Module 5 Evaluator.
// Reads native DRC, ratlines, net trace lengths, vias, component/pad poses, and PNG screenshot.

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const targetBoardName = args.boardName || null;
const captureScreenshot = args.captureScreenshot !== false;

let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (!project || !project.uuid) throw new Error('No active project loaded in evaluate_board.js');
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!pcbs.length) throw new Error('No PCB document found in project');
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

let openedValidPcb = false;
let pcbTab = null;
for (const candPcb of orderedPcbs) {
  const candTab = await eda.dmt_EditorControl.openDocument(candPcb.uuid);
  if (!candTab) {
    if (orderedPcbs.length === 1) throw new Error(`Failed to open PCB document tab (${candPcb.uuid}).`);
    continue;
  }
  let tabReady = await eda.dmt_EditorControl.waitForDocumentReady(candTab, 30000);
  if (!tabReady) {
    await new Promise((r) => setTimeout(r, 800));
    tabReady = await eda.dmt_EditorControl.waitForDocumentReady(candTab, 15000);
  }
  if (!tabReady) {
    if (orderedPcbs.length === 1) {
      throw new Error(
        `PCB document tab did not become ready (${candTab}). In ONLINE mode, ensure no other JLCEDA window holds the edit lock on this cloud project.`
      );
    }
    continue;
  }
  await eda.dmt_EditorControl.activateDocument(candTab);
  const probeComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (probeComps.length > 0 || orderedPcbs.length === 1) {
    pcbTab = candTab;
    openedValidPcb = true;
    break;
  }
}
if (!openedValidPcb) {
  throw new Error('Failed to open a populated PCB document tab in evaluate_board.js');
}

// 1. Copper layer count
let copperLayerCount = 2;
try {
  const cnt = await eda.pcb_Layer.getTheNumberOfCopperLayers();
  if (typeof cnt === 'number' && cnt >= 1) copperLayerCount = cnt;
} catch (_) {}

// 2. Native Ratline calculation (paginated read of all unrouted ratlines)
const ratlines = [];
let ratlineTotal = 0;
try {
  await eda.pcb_Document.startCalculatingRatline();
  for (let i = 0; i < 20; i++) {
    const st = await eda.pcb_Document.getCalculatingRatlineStatus();
    if (!st || st === 'idle' || st === 0 || (typeof st === 'object' && !st.active)) break;
    await new Promise((r) => setTimeout(r, 300));
  }
  let cursor = undefined;
  for (let page = 0; page < 10; page++) {
    const res = await eda.pcb_Document.getRatlines(cursor ? { cursor, limit: 200 } : { limit: 200 });
    if (!res) break;
    if (typeof res.total === 'number') ratlineTotal = res.total;
    if (Array.isArray(res.items)) {
      for (const it of res.items) {
        const sx = typeof it.startX === 'number' ? it.startX : (it.from && typeof it.from.x === 'number' ? it.from.x : undefined);
        const sy = typeof it.startY === 'number' ? it.startY : (it.from && typeof it.from.y === 'number' ? it.from.y : undefined);
        const ex = typeof it.endX === 'number' ? it.endX : (it.to && typeof it.to.x === 'number' ? it.to.x : undefined);
        const ey = typeof it.endY === 'number' ? it.endY : (it.to && typeof it.to.y === 'number' ? it.to.y : undefined);
        const itemObj = { net: it.net || '', lengthMil: it.length || 0 };
        if (sx !== undefined && sy !== undefined && ex !== undefined && ey !== undefined) {
          itemObj.startX = sx;
          itemObj.startY = sy;
          itemObj.endX = ex;
          itemObj.endY = ey;
        }
        ratlines.push(itemObj);
      }
    }
    if (!res.hasMore || !res.nextCursor) break;
    cursor = res.nextCursor;
  }
  if (ratlineTotal === 0 && ratlines.length > 0) ratlineTotal = ratlines.length;
} catch (_) {}

// 3. Native DRC checkDetailed
let drc = { state: 'notChecked', totalCount: 0, failedItems: 0, violations: [], groups: [] };
try {
  const res = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
  if (res) drc = res;
} catch (err) {
  drc = { state: 'incomplete', totalCount: 1, failedItems: 1, violations: [{ ruleName: 'DRC_RUNTIME', errorType: 'INCOMPLETE_RESULT', layerIds: [], position: { x: 0, y: 0 }, obj1: '', obj2: '', explanation: String(err) }], groups: [] };
}

// 4. Vias, lines, pours, keepouts & net trace lengths (for 100% physical geometric audit!)
const safeNum = (v, fallback) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : fallback;
};

const rawVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
const viaCount = rawVias.length;
const vias = rawVias.map((v) => ({
  id: v.getState_PrimitiveId ? v.getState_PrimitiveId() : '',
  net: v.getState_Net ? (v.getState_Net() || '') : '',
  x: safeNum(v.getState_X ? v.getState_X() : 0, 0),
  y: safeNum(v.getState_Y ? v.getState_Y() : 0, 0),
  drill: safeNum(v.getState_HoleDiameter ? v.getState_HoleDiameter() : 12, 12),
  diameter: safeNum(v.getState_Diameter ? v.getState_Diameter() : 24, 24),
  viaType: safeNum(v.getState_ViaType ? v.getState_ViaType() : 0, 0),
}));

const lines = [];
try {
  const rawLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  for (const ln of rawLines) {
    lines.push({
      net: ln.getState_Net ? (ln.getState_Net() || '') : '',
      layer: safeNum(ln.getState_Layer ? ln.getState_Layer() : 1, 1),
      x1: safeNum(ln.getState_StartX ? ln.getState_StartX() : 0, 0),
      y1: safeNum(ln.getState_StartY ? ln.getState_StartY() : 0, 0),
      x2: safeNum(ln.getState_EndX ? ln.getState_EndX() : 0, 0),
      y2: safeNum(ln.getState_EndY ? ln.getState_EndY() : 0, 0),
      width: safeNum(ln.getState_LineWidth ? ln.getState_LineWidth() : 8, 8),
    });
  }
} catch (_) {}

const pours = [];
try {
  const rawPours = (await eda.pcb_PrimitivePour.getAll()) || [];
  for (const pr of rawPours) {
    let hasPolygon = true;
    try {
      const polyObj = pr.getState_Polygon ? pr.getState_Polygon() : null;
      if (polyObj && typeof polyObj.getSource === 'function') {
        const src = polyObj.getSource();
        hasPolygon = Array.isArray(src) ? src.length >= 3 : Boolean(src);
      }
    } catch (_) {}
    pours.push({
      name: pr.getState_PourName ? (pr.getState_PourName() || '') : '',
      net: pr.getState_Net ? (pr.getState_Net() || '') : '',
      layer: safeNum(pr.getState_Layer ? pr.getState_Layer() : 1, 1),
      priority: safeNum(pr.getState_PourPriority ? pr.getState_PourPriority() : 10, 10),
      hasPolygon,
    });
  }
} catch (_) {}

const keepouts = [];
try {
  const rawRegions = (await eda.pcb_PrimitiveRegion.getAll()) || [];
  for (const rg of rawRegions) {
    keepouts.push({
      name: rg.getState_RegionName ? (rg.getState_RegionName() || '') : '',
      layer: safeNum(rg.getState_Layer ? rg.getState_Layer() : 0, 0),
      ruleType: rg.getState_RuleType ? rg.getState_RuleType() : null,
    });
  }
} catch (_) {}

const silkscreens = [];
try {
  const rawAttrs = (await eda.pcb_PrimitiveAttribute.getAll()) || [];
  for (const a of rawAttrs) {
    const layer = safeNum(a.getState_Layer ? a.getState_Layer() : 0, 0);
    if (layer !== 3 && layer !== 4) continue;
    const key = a.getState_Key ? String(a.getState_Key() || '') : '';
    const val = a.getState_Value ? String(a.getState_Value() || '') : '';
    const valVis = a.getState_ValueVisible ? Boolean(a.getState_ValueVisible()) : false;
    if (!valVis) {
      if (key === 'Designator' && val.trim()) {
        silkscreens.push({
          kind: 'attribute',
          parentPrimitiveId: a.getState_ParentPrimitiveId ? (a.getState_ParentPrimitiveId() || '') : '',
          key,
          text: val,
          layer,
          x: safeNum(a.getState_X ? a.getState_X() : 0, 0),
          y: safeNum(a.getState_Y ? a.getState_Y() : 0, 0),
          fontSize: safeNum(a.getState_FontSize ? a.getState_FontSize() : 35.43, 35.43),
          lineWidth: safeNum(a.getState_LineWidth ? a.getState_LineWidth() : 5.91, 5.91),
          alignMode: safeNum(a.getState_AlignMode ? a.getState_AlignMode() : 5, 5),
          rotation: safeNum(a.getState_Rotation ? a.getState_Rotation() : 0, 0),
          mirror: a.getState_Mirror ? Boolean(a.getState_Mirror()) : false,
          visible: false,
        });
      }
      continue;
    }
    if (!val.trim()) continue;
    silkscreens.push({
      kind: 'attribute',
      parentPrimitiveId: a.getState_ParentPrimitiveId ? (a.getState_ParentPrimitiveId() || '') : '',
      key,
      text: val,
      layer,
      x: safeNum(a.getState_X ? a.getState_X() : 0, 0),
      y: safeNum(a.getState_Y ? a.getState_Y() : 0, 0),
      fontSize: safeNum(a.getState_FontSize ? a.getState_FontSize() : 35.43, 35.43),
      lineWidth: safeNum(a.getState_LineWidth ? a.getState_LineWidth() : 5.91, 5.91),
      alignMode: safeNum(a.getState_AlignMode ? a.getState_AlignMode() : 5, 5),
      rotation: safeNum(a.getState_Rotation ? a.getState_Rotation() : 0, 0),
      mirror: a.getState_Mirror ? Boolean(a.getState_Mirror()) : false,
      visible: true,
    });
  }
} catch (_) {}
try {
  const rawStrs = (await eda.pcb_PrimitiveString.getAll()) || [];
  for (const s of rawStrs) {
    const layer = safeNum(s.getState_Layer ? s.getState_Layer() : 0, 0);
    if (layer !== 3 && layer !== 4) continue;
    const txt = s.getState_Text ? String(s.getState_Text() || '') : '';
    if (!txt.trim()) continue;
    silkscreens.push({
      kind: 'string',
      parentPrimitiveId: '',
      key: 'String',
      text: txt,
      layer,
      x: safeNum(s.getState_X ? s.getState_X() : 0, 0),
      y: safeNum(s.getState_Y ? s.getState_Y() : 0, 0),
      fontSize: safeNum(s.getState_FontSize ? s.getState_FontSize() : 30.0, 30.0),
      lineWidth: safeNum(s.getState_LineWidth ? s.getState_LineWidth() : 5.5, 5.5),
      alignMode: safeNum(s.getState_AlignMode ? s.getState_AlignMode() : 5, 5),
      rotation: safeNum(s.getState_Rotation ? s.getState_Rotation() : 0, 0),
      mirror: s.getState_Mirror ? Boolean(s.getState_Mirror()) : false,
      visible: true,
    });
  }
} catch (_) {}

const netLengthsMil = {};
try {
  const netNames = (await eda.pcb_Net.getAllNetsName()) || [];
  for (const n of netNames) {
    if (!n) continue;
    const len = await eda.pcb_Net.getNetLength(n);
    if (typeof len === 'number' && len > 0) {
      netLengthsMil[n] = len;
    }
  }
} catch (_) {}

// 5. Diff pairs in PCB rules
let diffPairs = [];
try {
  diffPairs = (await eda.pcb_Drc.getAllDifferentialPairs()) || [];
} catch (_) {}

// 6. Read back actual persisted component poses & pad coordinates (plus standalone mounting-hole pads)
const rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const componentPadIds = new Set();
const components = [];
for (const c of rawComps) {
  const pid = c.getState_PrimitiveId();
  let pinsRaw = [];
  try {
    pinsRaw = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid)) || [];
  } catch (_) {}
  const pins = pinsRaw.map((p) => {
    const padId = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
    if (padId) componentPadIds.add(padId);
    return {
      padNumber: String(p.getState_PadNumber ? p.getState_PadNumber() : ''),
      net: p.getState_Net ? p.getState_Net() : null,
      x: safeNum(p.getState_X ? p.getState_X() : 0, 0),
      y: safeNum(p.getState_Y ? p.getState_Y() : 0, 0),
      layer: safeNum(p.getState_Layer ? p.getState_Layer() : 1, 1),
      rotation: safeNum(p.getState_Rotation ? p.getState_Rotation() : 0, 0),
      pad: p.getState_Pad ? p.getState_Pad() : null,
      hole: p.getState_Hole ? p.getState_Hole() : null,
    };
  });
  components.push({
    primitiveId: pid,
    designator: c.getState_Designator ? (c.getState_Designator() || '') : '',
    layer: safeNum(c.getState_Layer ? c.getState_Layer() : 1, 1),
    x: safeNum(c.getState_X ? c.getState_X() : 0, 0),
    y: safeNum(c.getState_Y ? c.getState_Y() : 0, 0),
    rotation: safeNum(c.getState_Rotation ? c.getState_Rotation() : 0, 0),
    pins,
  });
}

const standalonePads = [];
try {
  const allPadsEval = (await eda.pcb_PrimitivePad.getAll()) || [];
  for (const p of allPadsEval) {
    const padId = p.getState_PrimitiveId ? p.getState_PrimitiveId() : '';
    if (componentPadIds.has(padId)) continue;
    standalonePads.push({
      id: padId,
      net: p.getState_Net ? p.getState_Net() : null,
      x: safeNum(p.getState_X ? p.getState_X() : 0, 0),
      y: safeNum(p.getState_Y ? p.getState_Y() : 0, 0),
      layer: safeNum(p.getState_Layer ? p.getState_Layer() : 12, 12),
      rotation: safeNum(p.getState_Rotation ? p.getState_Rotation() : 0, 0),
      pad: p.getState_Pad ? p.getState_Pad() : null,
      hole: p.getState_Hole ? p.getState_Hole() : null,
    });
  }
} catch (_) {}

// 7. Capture rendered PCB image for human verification & demo evidence
let screenshotBase64 = null;
if (captureScreenshot) {
  try {
    await eda.pcb_Document.zoomToBoardOutline();
    await new Promise((r) => setTimeout(r, 400));
    const blob = await eda.dmt_EditorControl.getCurrentRenderedAreaImage(pcbTab || undefined);
    if (blob) {
      screenshotBase64 = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
        reader.readAsDataURL(blob);
      });
    }
  } catch (_) {}
}

return {
  copperLayerCount,
  ratlineTotal,
  ratlines,
  drc,
  viaCount,
  vias,
  lines,
  pours,
  keepouts,
  silkscreens,
  standalonePads,
  netLengthsMil,
  diffPairs,
  components,
  screenshotBase64,
};
