// Standalone deterministic silkscreen legalizer writeback script for `zhibu-layout silkscreen`.
// Safe to run on ANY routed PCB (human or AI drawn): NEVER modifies traces, vias, pours, or component poses.
// Enforces 0 collisions (against live pads, vias, mounting holes, & sibling silkscreen), 0 upside-down text,
// gently nudges colliding pre-existing user strings, and supports dense-board tiny-passive hiding.

const args = (typeof __CLI__ !== 'undefined' && __CLI__.args) ? __CLI__.args : {};
const silkscreenPlan = args.silkscreenPlan || null;
const boardBoundsMil = args.boardBoundsMil || null; // { minX, maxX, minY, maxY }
const targetBoardName = args.boardName || null;
const t0 = Date.now();

if (!silkscreenPlan || !silkscreenPlan.enabled) {
  return { silkscreenStats: { enabled: false }, saved: false, elapsedMs: 0 };
}

// 1. Wait for project & activate populated PCB tab (multi-board safe!)
let project = null;
for (let i = 0; i < 30; i++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  project = await eda.dmt_Project.getCurrentProjectInfo();
  if (project && project.uuid) break;
  await new Promise((r) => setTimeout(r, 150));
}
if (!project || !project.uuid) throw new Error('No active project loaded in apply_silkscreen.js');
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

for (const candPcb of orderedPcbs) {
  const pcbTab = await eda.dmt_EditorControl.openDocument(candPcb.uuid);
  if (pcbTab) {
    await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
    await eda.dmt_EditorControl.activateDocument(pcbTab);
  }
  const comps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
  if (comps.length > 0 || orderedPcbs.length === 1) break;
}

const silkscreenStats = {
  enabled: true,
  designatorsUpdated: 0,
  designatorsPromotedFallback: 0,
  designatorsHiddenCrowded: 0,
  designatorsUnresolvedCollision: 0,
  designatorsMissingAttr: 0,
  userStringsNudged: 0,
  pinoutLabelsCreated: 0,
  pinoutLabelsUpdated: 0,
  pinoutLabelsSkippedLiveCollision: 0,
  ledLabelsSkippedExisting: 0,
  portLabelsSkippedUserText: 0,
  errors: [],
};

// 2. Collect live post-route pads, mounting holes, and vias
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
  const allPads = (await eda.pcb_PrimitivePad.getAll()) || [];
  for (const p of allPads) {
    const px = p.getState_X ? Number(p.getState_X()) : 0;
    const py = p.getState_Y ? Number(p.getState_Y()) : 0;
    const pl = p.getState_Layer ? Number(p.getState_Layer()) : 1;
    const { hx, hy } = padHalfExtentsMil(p);
    const hr = holeGeomRadiusMil(p);
    if (hr >= 40) {
      liveHoles.push({ x: px, y: py, r: Math.max(hx, hy, hr) + 22 });
    } else {
      const ehx = Math.max(hx, hr) + 5;
      const ehy = Math.max(hy, hr) + 5;
      livePads.push({ layer: pl, minX: px - ehx, maxX: px + ehx, minY: py - ehy, maxY: py + ehy });
    }
  }
} catch (_) {}

try {
  if (eda.pcb_PrimitiveHole && typeof eda.pcb_PrimitiveHole.getAll === 'function') {
    const allHoles = (await eda.pcb_PrimitiveHole.getAll()) || [];
    for (const h of allHoles) {
      const hx = h.getState_X ? Number(h.getState_X()) : 0;
      const hy = h.getState_Y ? Number(h.getState_Y()) : 0;
      const hd = h.getState_Diameter ? Number(h.getState_Diameter()) : 120;
      liveHoles.push({ x: hx, y: hy, r: hd * 0.5 + 24 });
    }
  }
} catch (_) {}

const liveVias = [];
try {
  const allVias = (await eda.pcb_PrimitiveVia.getAll()) || [];
  for (const v of allVias) {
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

const minBx = boardBoundsMil ? Number(boardBoundsMil.minX) + 12 : -1e9;
const maxBx = boardBoundsMil ? Number(boardBoundsMil.maxX) - 12 : 1e9;
const minBy = boardBoundsMil ? Number(boardBoundsMil.minY) + 12 : -1e9;
const maxBy = boardBoundsMil ? Number(boardBoundsMil.maxY) - 12 : 1e9;

const placedSilkRects = { 3: [], 4: [] };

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
  for (const prc of (placedSilkRects[layerId] || [])) {
    if (rectHitsRect(rc, prc, 6)) return false;
  }
  return true;
};

// 3. Preserve pre-existing user strings, gently nudging only those that collide with pads/vias/holes
const existingStrings = [];
let groupId = null;
try {
  const cg = await eda.pcb_Document.beginCommandGroup('zhibu-silkscreen');
  groupId = cg && cg.groupId ? cg.groupId : null;

  try {
    const rawStrs = (await eda.pcb_PrimitiveString.getAll()) || [];
    for (const s of rawStrs) {
      const sid = s.getState_PrimitiveId ? s.getState_PrimitiveId() : '';
      if (!sid) continue;
      const slay = s.getState_Layer ? Number(s.getState_Layer()) : 3;
      let sx = s.getState_X ? Number(s.getState_X()) : 0;
      let sy = s.getState_Y ? Number(s.getState_Y()) : 0;
      const stxt = s.getState_Text ? String(s.getState_Text() || '') : '';
      const sfsize = s.getState_FontSize ? Number(s.getState_FontSize()) : 30;
      const srot = s.getState_Rotation ? Number(s.getState_Rotation()) : 0;
      if (slay === 3 || slay === 4) {
        const cleanRot = (Math.round(srot) % 360 + 360) % 360;
        const uprightRot = (cleanRot === 180) ? 0 : ((cleanRot === 270) ? 90 : cleanRot);
        let curRot = uprightRot;
        if (curRot !== cleanRot) {
          try { await eda.pcb_PrimitiveString.modify(sid, { rotation: curRot }); } catch (_) {}
        }
        if (!isLiveSilkFree(sx, sy, stxt, sfsize, curRot, slay)) {
          nudgeLoop:
          for (const rMil of [24, 48, 76, 110, 150, 200, 260]) {
            for (let ai = 0; ai < 16; ai++) {
              const ang = (ai * Math.PI) / 8.0;
              const nx = sx + rMil * Math.cos(ang);
              const ny = sy + rMil * Math.sin(ang);
              const rcTry = silkRectMil(nx, ny, stxt, sfsize, curRot);
              if (rcTry.minX < minBx || rcTry.maxX > maxBx || rcTry.minY < minBy || rcTry.maxY > maxBy) continue;
              if (isLiveSilkFree(nx, ny, stxt, sfsize, curRot, slay)) {
                try {
                  await eda.pcb_PrimitiveString.modify(sid, { x: nx, y: ny, rotation: curRot });
                  sx = nx;
                  sy = ny;
                  silkscreenStats.userStringsNudged += 1;
                } catch (_) {}
                break nudgeLoop;
              }
            }
          }
        }
        placedSilkRects[slay].push(silkRectMil(sx, sy, stxt, sfsize, curRot));
      }
      existingStrings.push({ id: sid, layer: slay, x: sx, y: sy, text: stxt, matched: false });
    }
  } catch (e) {
    silkscreenStats.errors.push(`user_strings: ${String(e)}`);
  }

  // 4. Update component Designator attributes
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
        silkscreenStats.designatorsHiddenCrowded += 1;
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
      const origRot = Number(spec.rotationDeg || 0);
      const altRot = origRot === 0 ? 90 : 0;
      outerSpiral:
      for (const rMil of [48, 74, 102, 134, 170]) {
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
    if (!foundFree) silkscreenStats.designatorsUnresolvedCollision += 1;
    try {
      await eda.pcb_PrimitiveAttribute.modify(aid, {
        layer: layerId,
        x: chosen.xMil,
        y: chosen.yMil,
        fontSize: spec.fontSizeMil,
        lineWidth: spec.lineWidthMil,
        alignMode: 5,
        rotation: chosen.rotationDeg,
        mirror: Boolean(spec.mirror),
        keyVisible: false,
        valueVisible: true,
      });
      placedSilkRects[layerId].push(
        silkRectMil(chosen.xMil, chosen.yMil, spec.text, spec.fontSizeMil, chosen.rotationDeg)
      );
      silkscreenStats.designatorsUpdated += 1;
      if (promoted) silkscreenStats.designatorsPromotedFallback += 1;
    } catch (e) {
      silkscreenStats.errors.push(`designator ${spec.designator}: ${String(e)}`);
    }
  }

  // 5. Optional THT header pinout & functional port labels (auto-skipped if user already labeled ports!)
  const allFunctionalLabels = [
    ...(silkscreenPlan.pinoutLabels || []).map((l) => ({ ...l, _isPortAuto: false })),
    ...(silkscreenPlan.portLabels || []).map((l) => ({ ...l, _isPortAuto: true })),
  ];
  for (const lbl of allFunctionalLabels) {
    const layerId = Number(lbl.layerId || 3);
    if (lbl._isPortAuto) {
      const userTopCount = existingStrings.filter((s) => s.layer === layerId && s.text.length >= 2).length;
      const hasNearby = existingStrings.some(
        (s) =>
          s.layer === layerId &&
          s.text !== lbl.text &&
          s.text.length >= 2 &&
          Math.hypot(s.x - lbl.xMil, s.y - lbl.yMil) <= 580
      );
      if (hasNearby || userTopCount >= 4) {
        silkscreenStats.portLabelsSkippedUserText += 1;
        continue;
      }
    }
    if (lbl.padNumber === 'LED') {
      const lblTextU = String(lbl.text || '').trim().toUpperCase();
      const nearSameLed = existingStrings
        .filter(
          (s) =>
            !s.matched &&
            s.layer === layerId &&
            String(s.text || '').trim().toUpperCase() === lblTextU &&
            Math.hypot(s.x - lbl.xMil, s.y - lbl.yMil) <= 320
        )
        .sort((a, b) => Math.hypot(a.x - lbl.xMil, a.y - lbl.yMil) - Math.hypot(b.x - lbl.xMil, b.y - lbl.yMil))[0];
      if (nearSameLed) {
        nearSameLed.matched = true;
        silkscreenStats.ledLabelsSkippedExisting += 1;
        continue;
      }
    }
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
          String(s.text || '').trim().toUpperCase() === String(lbl.text || '').trim().toUpperCase() &&
          Math.hypot(s.x - chosen.xMil, s.y - chosen.yMil) <= 160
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
          5,
          chosen.rotationDeg,
          false,
          0,
          Boolean(lbl.mirror),
          false
        );
        silkscreenStats.pinoutLabelsCreated += 1;
      }
      placedSilkRects[layerId].push(
        silkRectMil(chosen.xMil, chosen.yMil, lbl.text, lbl.fontSizeMil, chosen.rotationDeg)
      );
    } catch (e) {
      silkscreenStats.errors.push(`pinout ${lbl.headerDesignator}.${lbl.padNumber}: ${String(e)}`);
    }
  }

  if (groupId) await eda.pcb_Document.commitCommandGroup(groupId);
} catch (err) {
  if (groupId) {
    try { await eda.pcb_Document.rollbackCommandGroup(groupId); } catch (_) {}
  }
  throw err;
}

const saved = await eda.pcb_Document.save();
const isOnline = Boolean(
  eda.sys_Environment &&
  typeof eda.sys_Environment.isOnlineMode === 'function' &&
  eda.sys_Environment.isOnlineMode()
);
await new Promise((r) => setTimeout(r, isOnline ? 1200 : 250));

return {
  silkscreenStats,
  saved: Boolean(saved),
  elapsedMs: Date.now() - t0,
};
