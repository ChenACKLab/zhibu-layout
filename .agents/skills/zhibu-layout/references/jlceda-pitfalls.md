# JLCEDA Pro v4.1.128 Silent Traps (Not Covered by Official `easyeda-cli`)

Read this **only** when executing live JS edits via official `easyeda-cli`. For standard connection, CLI detection, `doc api`/`doc format`, sessions, and `format validate`, follow the official `easyeda-cli` skill directly.

| # | Trap | Symptom | Safe Pattern |
| :-: | :--- | :--- | :--- |
| 1 | `open --path <.eprj3>` while JLCEDA Pro is in `ONLINE` mode | Bridge silently downgrades to `HALF_OFFLINE` until desktop restart | In `ONLINE` mode use only `cloud:<uuid>`, `active`, or `.epro2` (or keep local `.eprj3` runs in offline mode). |
| 2 | `copyProject` on multi-board cloud projects & blind `pcbs[0]` | Cloned multi-board project loses sibling boards; `getAll()` returns `null`/empty if a blank sibling PCB tab is active | Activate the populated PCB tab before querying (`OPEN_POPULATED_PCB_JS` logic: prefer root PCB with components > 0). Query component pads via `pcb_PrimitiveComponent.getAllPinsByPrimitiveId(pid)`, not `pcb_PrimitivePad.getAll()`. |
| 3 | Stale `origin: "cli"` session lock | `eda.pcb_Document.save()` succeeds silently while dropping edits | Close/destroy CLI-owned sessions cleanly on exit (`--destroy` / context manager). Never touch `origin: "user"` desktop windows. |
| 4 | `pcb_PrimitiveLine.delete(ids)` silent abort | Passing even **one** stale, auto-merged, or teardrop-split ID makes JLCEDA silently delete **0 lines** without throwing | Intersect target `ids` against fresh `pcb_PrimitiveLine.getAll()` IDs first; fall back to single-ID deletes if a batch count mismatches. |
| 5 | Orphaned `TEARDROP` records after line deletion | Fresh-session DRC reports false `Copper Region(Filled) vs TearDrop` errors and fake ratlines pointing at dead 16-hex IDs | Strip `TEARDROP` records whose `refs` reference dead 16-hex `LINE`/`VIA`/`ARC`/`PAD` IDs (NOT pad IDs ending in `e\d+`) **in-session** via `sys_FileManager.getDocumentSource` / `setDocumentSource` — never pass full `.epcb2` via `--args` (`1 MB` limit). Then wait ~300 ms and run `rebuildAllCopperRegions()` ×2 in a fresh session before `save()`. |

### Two Quick Notes for Live Scripts
- `pcb_Drc.checkDetailed()` returns distance values in **`10 mil` units** (e.g., `0.8 = 8.0 mil`, `0.5 = 5.0 mil`, `0.45 = 4.5 mil`).
- `ULTRA_FAST` rejects `use: 'plane'` on inner layers typed `SIGNAL`; `zhibu-layout route-native` handles this automatically with `{ id: <layer>, use: 'none' }` and skips `pairClasses` on dual-row flow-through parts.
