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
        ratlines.push({ net: it.net || '', lengthMil: it.length || 0 });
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
const rawVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
const viaCount = rawVias.length;
const vias = rawVias.map((v) => ({
  id: v.getState_PrimitiveId ? v.getState_PrimitiveId() : '',
  net: v.getState_Net ? (v.getState_Net() || '') : '',
  x: v.getState_X ? Number(v.getState_X()) : 0,
  y: v.getState_Y ? Number(v.getState_Y()) : 0,
  drill: v.getState_HoleDiameter ? Number(v.getState_HoleDiameter()) : 12,
  diameter: v.getState_Diameter ? Number(v.getState_Diameter()) : 24,
  viaType: v.getState_ViaType ? Number(v.getState_ViaType()) : 0,
}));

const lines = [];
try {
  const rawLines = (await eda.pcb_PrimitiveLine.getAll()) || [];
  for (const ln of rawLines) {
    lines.push({
      net: ln.getState_Net ? (ln.getState_Net() || '') : '',
      layer: ln.getState_Layer ? Number(ln.getState_Layer()) : 1,
      x1: ln.getState_StartX ? Number(ln.getState_StartX()) : 0,
      y1: ln.getState_StartY ? Number(ln.getState_StartY()) : 0,
      x2: ln.getState_EndX ? Number(ln.getState_EndX()) : 0,
      y2: ln.getState_EndY ? Number(ln.getState_EndY()) : 0,
      width: ln.getState_LineWidth ? Number(ln.getState_LineWidth()) : 8,
    });
  }
} catch (_) {}

const pours = [];
try {
  const rawPours = (await eda.pcb_PrimitivePour.getAll()) || [];
  for (const pr of rawPours) {
    pours.push({
      name: pr.getState_PourName ? (pr.getState_PourName() || '') : '',
      net: pr.getState_Net ? (pr.getState_Net() || '') : '',
      layer: pr.getState_Layer ? Number(pr.getState_Layer()) : 1,
      priority: pr.getState_PourPriority ? Number(pr.getState_PourPriority()) : 10,
    });
  }
} catch (_) {}

const keepouts = [];
try {
  const rawRegions = (await eda.pcb_PrimitiveRegion.getAll()) || [];
  for (const rg of rawRegions) {
    keepouts.push({
      name: rg.getState_RegionName ? (rg.getState_RegionName() || '') : '',
      layer: rg.getState_Layer ? Number(rg.getState_Layer()) : 0,
      ruleType: rg.getState_RuleType ? rg.getState_RuleType() : null,
    });
  }
} catch (_) {}

const silkscreens = [];
try {
  const rawAttrs = (await eda.pcb_PrimitiveAttribute.getAll()) || [];
  for (const a of rawAttrs) {
    const layer = a.getState_Layer ? Number(a.getState_Layer()) : 0;
    if (layer !== 3 && layer !== 4) continue;
    const valVis = a.getState_ValueVisible ? Boolean(a.getState_ValueVisible()) : false;
    if (!valVis) continue;
    const key = a.getState_Key ? String(a.getState_Key() || '') : '';
    const val = a.getState_Value ? String(a.getState_Value() || '') : '';
    if (!val.trim()) continue;
    silkscreens.push({
      kind: 'attribute',
      parentPrimitiveId: a.getState_ParentPrimitiveId ? (a.getState_ParentPrimitiveId() || '') : '',
      key,
      text: val,
      layer,
      x: a.getState_X ? Number(a.getState_X()) : 0,
      y: a.getState_Y ? Number(a.getState_Y()) : 0,
      fontSize: a.getState_FontSize ? Number(a.getState_FontSize()) : 35.43,
      lineWidth: a.getState_LineWidth ? Number(a.getState_LineWidth()) : 5.91,
      rotation: a.getState_Rotation ? Number(a.getState_Rotation()) : 0,
      mirror: a.getState_Mirror ? Boolean(a.getState_Mirror()) : false,
      visible: true,
    });
  }
} catch (_) {}
try {
  const rawStrs = (await eda.pcb_PrimitiveString.getAll()) || [];
  for (const s of rawStrs) {
    const layer = s.getState_Layer ? Number(s.getState_Layer()) : 0;
    if (layer !== 3 && layer !== 4) continue;
    const txt = s.getState_Text ? String(s.getState_Text() || '') : '';
    if (!txt.trim()) continue;
    silkscreens.push({
      kind: 'string',
      parentPrimitiveId: '',
      key: 'String',
      text: txt,
      layer,
      x: s.getState_X ? Number(s.getState_X()) : 0,
      y: s.getState_Y ? Number(s.getState_Y()) : 0,
      fontSize: s.getState_FontSize ? Number(s.getState_FontSize()) : 30.0,
      lineWidth: s.getState_LineWidth ? Number(s.getState_LineWidth()) : 5.5,
      rotation: s.getState_Rotation ? Number(s.getState_Rotation()) : 0,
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

// 6. Read back actual persisted component poses & pad coordinates
const rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const components = [];
for (const c of rawComps) {
  const pid = c.getState_PrimitiveId();
  let pinsRaw = [];
  try {
    pinsRaw = (await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid)) || [];
  } catch (_) {}
  const pins = pinsRaw.map((p) => ({
    padNumber: String(p.getState_PadNumber ? p.getState_PadNumber() : ''),
    net: p.getState_Net ? p.getState_Net() : null,
    x: p.getState_X ? p.getState_X() : 0,
    y: p.getState_Y ? p.getState_Y() : 0,
    layer: p.getState_Layer ? p.getState_Layer() : 1,
    rotation: p.getState_Rotation ? p.getState_Rotation() : 0,
    pad: p.getState_Pad ? p.getState_Pad() : null,
    hole: p.getState_Hole ? p.getState_Hole() : null,
  }));
  components.push({
    primitiveId: pid,
    designator: c.getState_Designator ? (c.getState_Designator() || '') : '',
    layer: c.getState_Layer ? c.getState_Layer() : 1,
    x: c.getState_X ? c.getState_X() : 0,
    y: c.getState_Y ? c.getState_Y() : 0,
    rotation: c.getState_Rotation ? c.getState_Rotation() : 0,
    pins,
  });
}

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
  netLengthsMil,
  diffPairs,
  components,
  screenshotBase64,
};
