// Import Freerouting .ses back into PCB, rebuild GND copper pours, and save.
const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const sesBase64 = args.sesBase64 || '';
const pourLayers = args.pourLayers || [1, 2];
const pourPolygonMil = args.pourPolygonMil || null;
const targetBoardName = args.boardName || null;

let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (!project || !project.uuid) throw new Error('No active project loaded in import_ses_and_pour.js');
await eda.dmt_Project.waitForReady(project.uuid, 30000);

const pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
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

// Convert base64 SES back to a browser File object
const binStr = atob(sesBase64);
const bytes = new Uint8Array(binStr.length);
for (let i = 0; i < binStr.length; i++) bytes[i] = binStr.charCodeAt(i);
const sesFile = new File([bytes], 'zhibu_board.ses', { type: 'text/plain' });

const imported = await eda.pcb_Document.importAutoRouteSesFile(sesFile);
await new Promise((r) => setTimeout(r, 1500));

const pourResults = [];
if (pourPolygonMil && Array.isArray(pourPolygonMil) && pourPolygonMil.length >= 4) {
  const polyObj = eda.pcb_MathPolygon.createPolygon(pourPolygonMil);
  for (const lid of pourLayers) {
    try {
      const created = await eda.pcb_PrimitivePour.create('GND', lid, polyObj, 'solid', false, `ZHIBU_GND_L${lid}`, 0, 10, false);
      pourResults.push({ layerId: lid, ok: Boolean(created) });
    } catch (e) {
      pourResults.push({ layerId: lid, ok: false, error: String(e) });
    }
  }
  await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
}

const saved = await eda.pcb_Document.save();
await new Promise((r) => setTimeout(r, 2000));
return { imported: Boolean(imported), pourResults, saved: Boolean(saved) };
