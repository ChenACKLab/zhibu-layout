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

// 4. Vias & Net trace lengths
const vias = (await eda.pcb_PrimitiveVia.getAll()) || [];
const viaCount = vias.length;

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
  netLengthsMil,
  diffPairs,
  components,
  screenshotBase64,
};
