---
name: zhibu-layout
description: Use when laying out, routing, tuning differential pairs, cleaning silkscreen, auditing DFM/electrical rules, or fixing DRC/ratline errors on a JLCEDA Pro or EasyEDA Pro (.eprj3, .epro2, or Cloud ONLINE) PCB project alongside official easyeda-cli.
---

# zhibu-layout (智布 Layout) — Lightweight Hardware Exoskeleton for EasyEDA / JLCEDA Pro

## Positioning & Core Philosophy

**Official `easyeda-cli` (`lceda-pro` / `easyeda-pro`) is your primary hand; `zhibu-layout` is your deterministic hardware exoskeleton.**

Do NOT treat PCB design as a monolithic black-box rerun loop. Instead, combine:
1. **`zhibu-layout` atomic exoskeleton commands** for everything LLMs and native DRC cannot guess reliably or compute accurately (`rules`, `place`, `route-pair`, `route-native`, `pour-stitch`, `silkscreen`, `audit`);
2. **Official `easyeda-cli`** for direct, in-place incremental canvas editing (moving 1–2 blocking components, routing/re-routing stubborn corridors, adding meandering/length-tuning segments, widening a power trunk, dropping local GND vias, and rebuilding pours) on the **SAME working project**.

Use `zhibu-layout <subcommand>` from any workspace (or `.\.venv\Scripts\python.exe run_agent.py <subcommand>` inside this repository). On Windows PowerShell 5.1, chain commands with `;` rather than `&&`.

## Non-Negotiable Rules

1. **Zero junk cloud clones:** Never clone a new cloud project just to fix local routing or DRC issues. Create at most **one** named working copy at kickoff (`--clone-name <name>`), then perform ALL incremental edits (`easyeda-cli`, `silkscreen --in-place`, `audit`) on that single working project! `rules` and `audit` are strictly read-only.
2. **Zero fabricated datasheet citations:** Immediately surface every **`L3_FALLBACK`** notice from `engineering_rules.md` to the user and mark it for human verification. Never invent datasheet page numbers or unverified IC pin rules.
3. **Fresh-session `audit` + `preview.png` is the only objective gate:** Never rely solely on in-session DRC. Only `zhibu-layout audit` (`reopened_in_fresh_session: true`, `drc_error_count == 0`, `unrouted_ratlines == 0`, surgical `actionable_fixes == []`) plus visual inspection of `preview.png` certifies a board ready for manufacturing.
4. **Never touch `origin: "user"` desktop windows** and **never open local `.eprj3` paths via CLI while JLCEDA Pro is in `ONLINE` mode** (it silently downgrades the bridge to `HALF_OFFLINE` until restart; use `cloud:<uuid>`, `active`, or `.epro2` instead).
5. **Respect engineer process preferences:** Read [references/engineering-profile-guide.md](references/engineering-profile-guide.md) and check `zhibu-layout profile --show` (copper oz, ΔT, pad connection, silkscreen rules) before setting widths/clearances.

## The Five-Step Exoskeleton Workflow

### Step 0 — Environment & Profile Check
```bash
zhibu-layout doctor
zhibu-layout profile --show
```
Confirm exit code `0` (`ready: true`). Use `zhibu-layout cloud list` or `zhibu-layout cloud active` in `ONLINE` mode to get the exact `cloud:<uuid>` target.

### Step 1 — Generate Zero-Hallucination Engineering Parameter Book (`rules`)
```bash
zhibu-layout rules --project "<cloud:<uuid>|active|board.epro2|board.eprj3>" [--profile "<profile.yaml>"] --out-dir "<run_dir>"
# Re-run offline in < 0.5s after tweaking profile using cached context:
zhibu-layout rules --context "<run_dir>/board_context.json" --profile "<profile.yaml>" --out-dir "<run_dir>"
```
Read `<run_dir>/engineering_rules.md` first. It gives you exact, stackup-matched numbers so you never guess:
- **Stackup impedance geometry** (`90Ω` USB3/USB2, `100Ω` HDMI/PCIe/ETH, `120Ω` CAN/RS485 width/gap/guard & max skew)
- **Per-rail IPC-2152 min width & pad-escape neck cap** (plus 4L dense-board guidance: 4-layer GND pour + wide power trunks instead of fragile split `+5V` inner planes on `INNER_2`)
- **Decoupling capacitor order** (`<= 1uF` HF ceramic closest to IC pin, `>= 4.7uF` bulk outside), **diff-pair series AC coupling cap pairs**, **crystal isolation list**, **USB/Type-C mechanical overhang rules**, and **`L3_FALLBACK` notices**.

### Step 2 — Initial 0-Collision Placement Only (`place`) — Skip if Board Already Has Good Placement
Only run `place` once at kickoff on unplaced or messy boards (never inside a routing-fix loop!). Optionally provide a zero-coordinate plan (see [references/plan-schema-guide.md](references/plan-schema-guide.md)) or omit `--plan` for automatic baseline placement:
```bash
zhibu-layout place --project "<cloud:<uuid>>" --clone-name "<working-board-name>" [--plan "<plan.json>"] [--context "<run_dir>/board_context.json"] --out-dir "<run_dir>"
```
`place` writes ONLY collision-free, overhang-aware component poses (using true `.elib` Layer-48 footprints) and saves without touching routes or locking parts. If a board already has routed tracks, `place` refuses to overwrite them unless `--clear-routing` is explicitly passed.

### Step 3 — Incremental Pure JLCEDA-Native Routing, Tuning & Local Component Tweaks (`route-pair` / `route-native` / `pour-stitch` + `easyeda-cli`)
Work directly in-place on the **same working project**. Pass `--visible` whenever the user wants to watch live canvas updates.

**Keep engineering judgment with the model; delegate geometry plumbing to the atomic exoskeleton tools:**
1. **High-Speed & Sensitive Skeleton First (`zhibu-layout route-pair`):** Author a caller-ordered `edges.json` choosing exact flow-through order, preferred layers, and bridges, then run `zhibu-layout route-pair --project <ref> --in-place --edges-json <edges.json> [--tune-skew-mm 0.08]`. **Default `strict=true` forbids silent single-ended fallback** — if a corridor is blocked, it reports `{reason, blocker}` with exact net and `(x, y)` mm so you decide whether to nudge a passive, change layer preference, swap order, or consciously pass `--allow-fallback`. Supports `5.0→2.5 mil` fine-grid corridors, same-net `layer:12` TH pad protection, `POLYGON` pad parsing, and symmetric 2-via crossover swaps when P/N reverse polarity.
2. **Remaining Low-Speed Nets (`zhibu-layout route-native`):** Calls JLCEDA Pro's built-in `ULTRA_FAST` safely (`keepExisting: true`, masks `INNER_1 (15)` using **`{ id: 15, use: 'none' }`** — never `use: 'plane'` on `SIGNAL`-typed stackup layers!), raises `viaCost` (`38` signal / `26` power) to satisfy `C-009`, restricts power nets to `1oz` outer layers `[1, 2]` by default, and skips all diff pairs & GND. **Never enable `pairClasses` on dual-row Type-C / ESD flow-through boards** (v4.1.128 emits `PAIR FAIL ... same part` and degrades to uncoupled routing).
3. **Thermal Vias, Power Pours & 4L GND Stitch (`zhibu-layout pour-stitch`):** Places main IC EPAD `3×3` / `2×2` thermal GND vias, TVS center GND vias, decoupling GND return vias (`≤1.65mm`), perimeter stitching vias, priority-0 `1oz BOTTOM` local copper pours for any power rail failing IPC-2152 (or routed on `0.5oz INNER_2`), and priority-1 4-layer solid `GND` pours. Auto-rolls back any newly added via that hits an invisible embedded NPTH hole in Live DRC!

**Critical JLCEDA Pro v4.1.x API Pitfalls (Verified in Production):**
- **`ULTRA_FAST` `INNER_1` isolation:** Always `{ id: 15, use: 'none' }`, never `use: 'plane'`.
- **Footprint-embedded NPTH locating holes (`J1`/`J5` `HC-TYPE-C-24P-036B`):** B-row pads are `layer: 12` through-hole (never drop vias inside them), and embedded NPTH locating holes may be omitted from `getAllPinsByPrimitiveId` / `pcb_PrimitivePad.getAll()`. Pass `--npth-json` or rely on `pour-stitch` DRC rollback.
- **`pcb_PrimitiveLine.delete(ids)` silent-abort trap:** If the `ids` array contains even **one** stale/auto-merged/teardrop-split ID, JLCEDA silently deletes **0 lines** without throwing an error. Always intersect `ids` against live `pcb_PrimitiveLine.getAll()` IDs first, and fall back to individual deletes if needed.
- **4-layer dense boards (`TOP / INNER_1 / INNER_2 / BOTTOM`):** Keep `INNER_1` (Layer 15) 100% solid `GND` (**0 non-GND signal lines**). When `INNER_2` (Layer 16) borrows routing channels, pour `GND` on all 4 layers and route `+5V`/high-current rails as wide IPC-compliant trunks or local copper pours — never pour a full `+5V` inner plane on a signal-sliced `INNER_2` (causes disconnected copper islands).
- **Auto-teardrop copper rebuild:** On boards with teardrops enabled, wait ~300ms after finishing all track/via edits and run `await eda.pcb_PrimitivePour.rebuildAllCopperRegions()` before `save()`, otherwise fresh-session DRC emits false `Copper Region(Filled) vs TearDrop` spacing errors.
- **Multi-board cloud projects:** Never blindly pick `pcbs[0]` (root `PCB1` may omit `parentBoardName` while blank sibling boards exist); pick the PCB document containing actual components.

### Step 4 — One-Shot Zero-Collision Silkscreen Cleanup (`silkscreen`)
Run on ANY routed PCB (whether drawn by AI or human) without disturbing a single trace, via, copper pour, or component coordinate:
```bash
zhibu-layout silkscreen --project "<working-cloud-ref>" --in-place --out-dir "<run_dir>"
```
Deterministically achieves **0 collisions** (live pads, vias, mounting holes, sibling silkscreen, component bodies), **0 upside-down text** (`0°`/`90°`), gently nudges colliding pre-existing user strings, and cleanly hides crowded tiny 0402/0603 passive designators on dense boards.

### Step 5 — Independent Read-Only Surgical Audit (`audit`) & Targeted Fix Loop
```bash
zhibu-layout audit --project "<working-cloud-ref>" --out-dir "<run_dir>/audit_1"
```
1. Inspect `<run_dir>/audit_1/audit_report.md` (and `actionable_fixes` in `audit_report.json`) + visually inspect **`preview.png`**.
2. Every item in `actionable_fixes` pinpoints **exact designators, nets, layers, `(x, y)` coordinates or `(x1,y1)->(x2,y2)` segments**, measured vs. limit values, and the exact remediation tool (`easyeda-cli` or `zhibu-layout silkscreen`).
3. Fix ONLY those exact items in-place on the same working project → re-run `zhibu-layout audit` (~15s) until `drc_error_count == 0`, `unrouted_ratlines == 0`, all P0/P1 electrical checks pass, and `preview.png` is clean.

> **Simple 2-Layer Quick-Build Compatibility:** For simple 2-layer boards where a 1-click end-to-end prototype is desired, legacy `prepare` → `validate-plan` → `build` remains available; for dense or 4-layer+ high-speed boards, always use the 4-command exoskeleton + `easyeda-cli` workflow above.

## Quick Reference

| Command | Mode | Purpose | Typical Time |
| :--- | :---: | :--- | :---: |
| `zhibu-layout doctor [--json]` | Read-only | Verify Python, assets, and `lceda-pro`/`easyeda-pro` ≥ 4.1.70 readiness | `< 1s` |
| `zhibu-layout cloud list \| active \| import` | Read-only / Import | Discover `cloud:<uuid>` projects or inspect active user window | `2–5s` |
| `zhibu-layout profile [--show] [--init <path>]` | Read-only / Local | Inspect or initialize editable `engineering_profile.yaml` | `< 0.5s` |
| `zhibu-layout rules (--project <p> \| --context <c>) --out-dir <d>` | **Read-only** | Zero-hallucination stackup impedance, IPC-2152 power, cap order, overhang & `L3_FALLBACK` book | `< 0.5s` cached / `~10s` cold |
| `zhibu-layout place --project <p> (--in-place \| --clone-name <n>)` | Write (guarded) | Initial 0-collision placement only (no routing/pours/locks) | `~10s` |
| `zhibu-layout route-pair --project <p> --in-place --edges-json <f>` | Write (guarded) | Strict coupled twin-rail diff-pair router + 45° skew tuner (explicit blocker report) | `~5–20s` |
| `zhibu-layout route-native --project <p> (--in-place \| --clone-name <n>)` | Write (guarded) | Safe JLCEDA `ULTRA_FAST` wrapper (`INNER_1` masked via `use:'none'`, outer `1oz` power, tunable `viaCost`) | `~20–40s` |
| `zhibu-layout pour-stitch --project <p> --in-place` | Write (guarded) | EPAD `3×3` + TVS GND vias, decoupling return vias, `1oz BOTTOM` power pours, 4L `GND` pours w/ DRC rollback | `~10–15s` |
| `zhibu-layout silkscreen --project <p> (--in-place \| --clone-name <n>)` | Write (guarded) | 0-collision / 0-upside-down / deduplicated silkscreen cleanup on any routed board | `~10s` |
| `zhibu-layout audit --project <p> --out-dir <d>` | **Read-only** | Single-session fresh DRC + split-rate USB3/USB2 tight coupling + tiered caps + `actionable_fixes` + `preview.png` | `~15–30s` |
| `zhibu-layout export --project <p> --out-dir <d>` | Read-only export | DRC=0-gated JLCPCB Gerber/BOM/CPL/STEP/iBOM/PDF package | `~15s` |
