// DRC-gated JLCPCB manufacturing package exporter for JLCEDA Pro V4.1.x.
// Runs fresh native DRC + ratline check first; only exports Gerber/BOM/CPL/3D STEP/iBOM/PDF
// when DRC==0 & unrouted==0 (unless args.allowDrcErrors is explicitly true).
// Large artifacts (> 250 KB base64, e.g. 3D STEP models) are transferred via chunked IPC reads
// (`action: "read_chunk"`) to stay safely below JLCEDA CLI's 8 MB per-invoke result cap.

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const action = String(args.action || 'run');
const CHUNK_CHARS = 2500000; // ~1.87 MB binary per chunk, well below 8 MB IPC limit
const INLINE_MAX_CHARS = 250000;

if (action === 'read_chunk') {
  const buf = (globalThis.__zhibuExportBuf && globalThis.__zhibuExportBuf[args.key]) || null;
  if (!buf) {
    throw new Error(`Export chunk buffer missing for key: ${args.key}`);
  }
  const idx = Number(args.chunkIndex || 0);
  const start = idx * CHUNK_CHARS;
  const chunk = buf.b64.slice(start, start + CHUNK_CHARS);
  if (idx + 1 >= buf.totalChunks) {
    delete globalThis.__zhibuExportBuf[args.key];
  }
  return { key: args.key, chunkIndex: idx, totalChunks: buf.totalChunks, chunk };
}

globalThis.__zhibuExportBuf = {};

const targetBoardName = args.boardName || null;
const filePrefix = String(args.filePrefix || 'zhibu_board').replace(/[^A-Za-z0-9_-]/g, '_');
const allowDrcErrors = Boolean(args.allowDrcErrors);
const include3d = args.include3d !== false;
const includeIbom = args.includeIbom !== false;
const includePdf = args.includePdf !== false;

let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 400));
}
if (!project || !project.uuid) {
  throw new Error('No active project loaded in export_manufacturing.js');
}
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!pcbs.length) throw new Error('No PCB document found in project');
let targetPcb = pcbs[0];
if (targetBoardName) {
  const m = pcbs.find((p) => p.parentBoardName === targetBoardName || p.name === targetBoardName);
  if (m) targetPcb = m;
}

const pcbTab = await eda.dmt_EditorControl.openDocument(targetPcb.uuid);
if (!pcbTab) throw new Error(`Failed to open PCB document tab (${targetPcb.uuid}).`);
let tabReady = await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
if (!tabReady) {
  await new Promise((r) => setTimeout(r, 800));
  tabReady = await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 15000);
}
if (!tabReady) {
  throw new Error(`PCB document tab did not become ready (${pcbTab}); another window may hold the edit lock.`);
}
await eda.dmt_EditorControl.activateDocument(pcbTab);

// 1. Fresh ratline check
let unroutedRatlines = 0;
try {
  await eda.pcb_Document.startCalculatingRatline();
  for (let i = 0; i < 20; i++) {
    const st = await eda.pcb_Document.getCalculatingRatlineStatus();
    if (!st || st === 'idle' || st === 0 || (typeof st === 'object' && !st.active)) break;
    await new Promise((r) => setTimeout(r, 250));
  }
  const rl = await eda.pcb_Document.getRatlines({ limit: 50 });
  if (rl && typeof rl.total === 'number') unroutedRatlines = rl.total;
  else if (rl && Array.isArray(rl.items)) unroutedRatlines = rl.items.length;
} catch (_) {}

// 2. Fresh strict DRC check
let drc = { state: 'notChecked', totalCount: 0, violations: [] };
try {
  const res = await eda.pcb_Drc.checkDetailed({ includeGroups: false });
  if (res) {
    drc = {
      state: res.state || 'failed',
      totalCount: res.state === 'passed' ? 0 : Number(res.totalCount || (res.violations ? res.violations.length : 0)),
    };
  }
} catch (err) {
  drc = { state: 'incomplete', totalCount: 1, error: String(err) };
}

const drcPassed = drc.state === 'passed' && drc.totalCount === 0 && unroutedRatlines === 0;
if (!drcPassed && !allowDrcErrors) {
  return {
    projectName: project.friendlyName || project.name || filePrefix,
    boardName: targetPcb.parentBoardName || targetPcb.name || 'Board1',
    drc,
    unroutedRatlines,
    files: {},
    orderUrls: {},
    errors: [],
  };
}

async function fileToPayload(key, fileObj, fallbackName) {
  if (!fileObj) return null;
  const b64 = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || '').split(',')[1] || '');
    reader.onerror = () => reject(new Error('FileReader failed'));
    reader.readAsDataURL(fileObj);
  });
  if (!b64) return null;
  const meta = {
    fileName: fileObj.name || fallbackName,
    size: typeof fileObj.size === 'number' ? fileObj.size : null,
  };
  if (b64.length <= INLINE_MAX_CHARS) {
    return { ...meta, chunked: false, b64 };
  }
  const totalChunks = Math.ceil(b64.length / CHUNK_CHARS);
  globalThis.__zhibuExportBuf[key] = { b64, totalChunks };
  return { ...meta, chunked: true, totalChunks };
}

const files = {};
const errors = [];

const tryExport = async (key, fallbackName, fn) => {
  try {
    const f = await fn();
    const payload = await fileToPayload(key, f, fallbackName);
    if (payload) files[key] = payload;
    else errors.push(`${key}: exporter returned empty file`);
  } catch (e) {
    errors.push(`${key}: ${String(e && e.message || e)}`);
  }
};

await tryExport('gerber', `Gerber_${filePrefix}.zip`, () =>
  eda.pcb_ManufactureData.getGerberFile(`Gerber_${filePrefix}`)
);
await tryExport('bom', `BOM_${filePrefix}.csv`, () =>
  eda.pcb_ManufactureData.getBomFile(`BOM_${filePrefix}`, 'csv')
);
await tryExport('cpl', `PickAndPlace_${filePrefix}.csv`, () =>
  eda.pcb_ManufactureData.getPickAndPlaceFile(`PickAndPlace_${filePrefix}`, 'csv', 'mm')
);
if (include3d) {
  await tryExport('step', `Model3D_${filePrefix}.step`, () =>
    eda.pcb_ManufactureData.get3DFile(`Model3D_${filePrefix}`, 'step', ['Component Model'], 'Outfit', true)
  );
}
if (includeIbom) {
  await tryExport('ibom', `iBOM_${filePrefix}.html`, () =>
    eda.pcb_ManufactureData.getInteractiveBomFile(`iBOM_${filePrefix}`)
  );
}
if (includePdf) {
  await tryExport('pdf', `Assembly_${filePrefix}.pdf`, () =>
    eda.pcb_ManufactureData.getPdfFile(`Assembly_${filePrefix}`)
  );
}

const orderUrls = {};
try {
  const u = await eda.pcb_ManufactureData.getPcbOrderUrl();
  if (u) orderUrls.pcbOrderUrl = String(u);
} catch (_) {}
try {
  const u = await eda.pcb_ManufactureData.getSmtComponentsOrderUrl();
  if (u) orderUrls.smtOrderUrl = String(u);
} catch (_) {}

return {
  projectName: project.friendlyName || project.name || filePrefix,
  boardName: targetPcb.parentBoardName || targetPcb.name || 'Board1',
  drc,
  unroutedRatlines,
  files,
  orderUrls,
  errors,
};
