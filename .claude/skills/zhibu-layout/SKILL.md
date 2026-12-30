---
name: zhibu-layout
description: Use when laying out, routing, cleaning silkscreen, auditing DFM/electrical rules, or fixing DRC/ratline errors on a JLCEDA Pro or EasyEDA Pro (.eprj3, .epro2, or Cloud ONLINE) PCB project alongside official easyeda-cli.
---

# zhibu-layout (智布 Layout) — Layout Exoskeleton for EasyEDA / JLCEDA Pro

**Boundary:** Official `easyeda-cli` skill owns connecting, CLI detection, `doc api`/`doc format`, sessions, `invoke --code-file`, and `format validate`. `zhibu-layout` owns **how to lay out a board well** with 7 deterministic exoskeleton commands (`rules`, `place`, `route-pair`, `route-native`, `pour-stitch`, `silkscreen`, `audit`).

Use `zhibu-layout <subcommand>` anywhere (or `.\.venv\Scripts\python.exe run_agent.py <subcommand>` inside this repo). All 7 commands accept `cloud:<uuid>`, `active`, `.epro2`, and local `.eprj3`. On PowerShell 5.1, chain commands with `;`.

## Three Anti-Black-Box Laws

1. **The model owns engineering decisions** — topology order, placement intent, layer strategy, and whether to nudge a passive or switch layers when blocked.
2. **The exoskeleton does policy-free geometry/checks and fails loudly** — zero silent single-ended fallback on diff pairs, zero silent junk cloud clones, explicit blockers with `(x, y)` mm.
3. **Never promote single-board scripts into `src/`** — any new strategy must be validated on ≥ 2 distinct board topologies first.

## Hard Rules

- **Zero fabricated citations:** Surface every `L3_FALLBACK` notice from `engineering_rules.md` to the user for human review.
- **One working copy:** Never clone on every fix iteration. Use `--clone-name <name>` once at kickoff (or `--in-place` on your working copy). `rules` and `audit` are strictly read-only.
- **Never disturb `origin: "user"` windows.** For the 5 verified v4.1.128 silent traps absent from official `easyeda-cli`, read [references/jlceda-pitfalls.md](references/jlceda-pitfalls.md) before writing live JS edits.
- **Objective gate:** Only fresh-session `zhibu-layout audit` (`reopened_in_fresh_session: true`, `drc_error_count == 0`, `unrouted_ratlines == 0`, `actionable_fixes == []`) plus visual inspection of `preview.png` certifies a board.

## 5-Step Layout Workflow

1. **Preflight & Profile:** Run `zhibu-layout doctor` and `zhibu-layout profile --show` (confirm copper oz, ΔT, pad connection, routing order, via spec — see [references/engineering-profile-guide.md](references/engineering-profile-guide.md)).
2. **Parameter Book (`rules`, read-only):** Run `zhibu-layout rules --project <ref> --out-dir <dir>` (or `--context <dir>/board_context.json` offline). Read `engineering_rules.md` for stackup-matched diff-pair impedance width/gap, per-rail IPC-2152 widths, decoupling order (HF ≤ 1 µF closest, bulk ≥ 10 µF outer), AC cap pairs, crystal keepouts, edge overhang rules, and `L3_FALLBACK` notices.
3. **Initial Placement (`place`, kickoff only):** On unplaced/messy boards, run `zhibu-layout place --project <ref> (--clone-name <n> | --in-place) --out-dir <dir>` once. Never run `place` inside a routing-fix loop.
4. **Pure Native Routing & Copper (in-place on the same working copy):**
   - High-speed/sensitive skeleton first: author caller-ordered `edges.json` ([references/edges-schema.md](references/edges-schema.md)) and run `zhibu-layout route-pair --project <ref> --in-place --edges-json <edges.json>` (`strict=true` by default; tune skew or fix blockers directly in-place via official `easyeda-cli` — `--tune-skew-mm` is disabled).
   - Remaining low-speed/power nets: `zhibu-layout route-native --project <ref> --in-place` (wraps JLCEDA `ULTRA_FAST`, masks inner GND plane safely, keeps power on outer layers unless overridden).
   - Thermal/return vias & pours: `zhibu-layout pour-stitch --project <ref> --in-place` (EPAD/TVS GND vias, decoupling return vias, outer-layer power pours for failing IPC rails, solid GND pours with DRC rollback).
   - Local nudges, skew tuning, widening, and teardown cleanup: execute directly in-place via official `easyeda-cli` (consult [references/jlceda-pitfalls.md](references/jlceda-pitfalls.md)). Pass `--visible` when the user wants to watch live edits.
5. **Silkscreen & Surgical Audit:** Run `zhibu-layout silkscreen --project <ref> --in-place`, then read-only `zhibu-layout audit --project <ref> --out-dir <dir>/audit_N`. Inspect `audit_report.md`, `actionable_fixes`, and `preview.png`; fix only flagged items in-place and re-run `audit` until clean.

> Legacy 2L quick-build (`prepare` → `validate-plan` → `build`, see [references/plan-schema-guide.md](references/plan-schema-guide.md)) remains frozen for simple 2-layer prototypes only; use the 7-command exoskeleton above for dense or 4-layer+ boards.

## Quick Reference

| Command | Mode | Role |
| :--- | :---: | :--- |
| `zhibu-layout doctor [--json]` | Read-only | Check Python, assets, and `lceda-pro`/`easyeda-pro` ≥ 4.1.70 |
| `zhibu-layout cloud list \| active \| import` | Read/Import | Discover `cloud:<uuid>` projects or inspect active window |
| `zhibu-layout profile [--show] [--init <path>]` | Read/Local | Inspect or copy editable `engineering_profile.yaml` |
| `zhibu-layout rules (--project <p> \| --context <c>) --out-dir <d>` | Read-only | Stackup impedance, IPC-2152 rails, cap tiers & `L3_FALLBACK` book |
| `zhibu-layout place --project <p> (--in-place \| --clone-name <n>)` | Write | 0-collision initial placement only (Layer-48 true footprints) |
| `zhibu-layout route-pair --project <p> --in-place --edges-json <f>` | Write | Strict coupled diff-pair router (explicit blocker report) |
| `zhibu-layout route-native --project <p> (--in-place \| --clone-name <n>)` | Write | Safe JLCEDA `ULTRA_FAST` wrapper (inner GND protected) |
| `zhibu-layout pour-stitch --project <p> --in-place` | Write | EPAD/TVS/decoupling GND vias, power pours & GND pours w/ rollback |
| `zhibu-layout silkscreen --project <p> (--in-place \| --clone-name <n>)` | Write | 0-collision / 0-upside-down / deduplicated silkscreen cleanup |
| `zhibu-layout audit --project <p> --out-dir <d>` | Read-only | Fresh-session DRC, split-rate coupling, `actionable_fixes` & `preview.png` |
| `zhibu-layout export --project <p> --out-dir <d>` | Read-only | DRC=0-gated JLCPCB Gerber/BOM/CPL/STEP/iBOM/PDF package |
