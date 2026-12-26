---
name: zhibu-layout
description: Use when laying out, routing, fixing DRC or unrouted ratline errors, or iterating on a JLCEDA Pro or EasyEDA Pro (.eprj3) PCB project with an AI agent, or when tempted to write raw component millimeter coordinates or custom EDA placement scripts.
---

# zhibu-layout (ZonePilot) — Universal PCB Layout Workflow

## Overview

**Core principle:** Decouple high-level hardware engineering judgment from deterministic geometry and EDA execution. You decide topology, zones, edge orientation, decoupling pairings, power intent, and crystal protection; the deterministic `zhibu-layout` engine computes every exact coordinate, IPC-2152 trace width, locked high-speed route, copper pour, and independent fresh-session DRC verification.

Use `zhibu-layout <subcommand>` from any workspace (or `python run_agent.py <subcommand>` inside the `zhibu-layout` repository). On Windows PowerShell 5.1, separate commands with `;` rather than `&&`.

## Non-Negotiable Rules

1. **Zero coordinates in plans or custom scripts:** Never write `x_mm`/`y_mm` into `layout_plan.json` and never bypass `zhibu-layout` with ad-hoc `lceda-pro invoke` placement scripts. Translate user coordinate hints (e.g. "U1 at center, Y1 above it, J1 on left") into topological `zones`, `edge_locks`, `proximity_groups`, `ordered_chains`, and `crystal_protections`.
2. **Respect engineer process preferences:** Copper weight, ΔT, thermal relief vs. direct connect, regular signal-vs-power routing order, and crystal/via rules live in `engineering_profile.yaml`. Omit `power_routing_order` in `layout_plan.json` unless deliberately overriding on a congestion retry (iter ≥ 2).
3. **Zero fabricated datasheet citations:** Report every `L3_FALLBACK` notice from `prepare_summary.md` explicitly to the engineer and mark it `DEFERRED_TO_HUMAN`. Never invent datasheet page numbers or unverified component rules.
4. **Always run `validate-plan` before `build`:** Offline guardrail validation takes `< 0.2s` and catches forbidden coordinates, hallucinated designators/nets, and missed P0/P1 constraints before spending EDA time.
5. **Fresh-session verification is mandatory:** Never treat in-session DRC as PASS. Only `zhibu-layout build` (`reopened_in_fresh_session: true`, `drc_state: "passed"`, `drc_error_count: 0`, `unrouted_ratlines: 0`) proves the saved `.eprj3` passes.
6. **Never touch `origin: "user"` GUI windows:** Let `zhibu-layout` manage isolated headless sessions and cleanup automatically.

## The Six-Step Workflow

### Step 0 — Environment Self-Check
```bash
zhibu-layout doctor
```
Confirm exit code `0` (`ready: true`). Cold-start (`bridge_connected: false`) and `OFFLINE` mode return `0` with warnings and are safe to proceed. On exit `1`, stop and report the exact `errors` to the engineer.

### Step 1 — Confirm Engineering Profile
```bash
zhibu-layout profile --show
```
Read [references/engineering-profile-guide.md](references/engineering-profile-guide.md) and confirm the 5 key process settings (copper oz, ΔT, power pad connection, signal/power order, crystal & via rules) with the engineer. To customize in an external project folder, run `zhibu-layout profile --init ./engineering_profile.yaml` and pass `--profile ./engineering_profile.yaml` to `prepare` and `build`.
- **Exception (explicit opt-out):** If the engineer explicitly asks to use defaults without Q&A, do not stall — run `zhibu-layout profile --show`, apply defaults, and echo the exact active parameters in your summary.

### Step 2 — Discover Project & Parse + Traceable Knowledge Funnel
In **JLCEDA Cloud (`ONLINE`) mode** (recommended — keeps projects directly in JLCEDA Cloud for instant review & 1-click JLCPCB ordering), never pass a local `.eprj3` path (which downgrades JLCEDA Pro v4.1.x from `ONLINE` to `HALF_OFFLINE` until restart). Instead use `cloud:<uuid>`, `active`, or a `.epro2` archive:
```bash
# Discover cloud projects or inspect the active project open in JLCEDA Pro (read-only)
zhibu-layout cloud list
zhibu-layout cloud active

# Parse cloud:<uuid>, active, .epro2 (ONLINE mode) or .eprj3 (HALF_OFFLINE/OFFLINE mode)
zhibu-layout prepare --project "<cloud:<uuid>|active|board.epro2|board.eprj3>" [--profile "<profile.yaml>"] --out-dir "<run_dir>"
```
Read `<run_dir>/prepare_summary.md` first (do not dump full `board_context.json` into context unless inspecting specific pin numbers). Immediately surface all **`L3_FALLBACK`** items to the engineer.

### Step 3 — Author Zero-Coordinate Plan & Validate
Consult [references/plan-schema-guide.md](references/plan-schema-guide.md), write `<run_dir>/layout_plan_iter1.json` covering every non-mounting component and every P0/P1 constraint ID, then run:
```bash
zhibu-layout validate-plan --context "<run_dir>/board_context.json" --constraints "<run_dir>/layout_constraints.json" --plan "<run_dir>/layout_plan_iter1.json"
```
Fix every reported `[Schema]` or `[Semantic]` error until exit code is `0`.

### Step 4 — Deterministic Build & Fresh-Session Verification
```bash
zhibu-layout build --project "<cloud:<uuid>|active|board.epro2|board.eprj3>" --context "<run_dir>/board_context.json" --constraints "<run_dir>/layout_constraints.json" --plan "<run_dir>/layout_plan_iter1.json" --iteration 1 [--profile "<profile.yaml>"] --client "<codex|claude-code|antigravity|cursor|workbuddy|cline>" --model "<your-model>" --out-dir "<run_dir>/iter_1" [--visible --keep-open --eda-project-name "<review-name>"]
```
In `ONLINE` mode, `build` automatically clones `cloud:<uuid>` (or imports `.epro2`) into a brand-new named JLCEDA Cloud project (pass `--in-place` only when explicitly editing the same cloud project), saves straight to JLCEDA Cloud, runs independent fresh-session cloud DRC verification, generates `eval_report.md` / `eval_report.html` / `preview.png`, and reopens the verified board visibly when `--visible --keep-open` is passed.

### Step 5 — Multimodal Visual Review & Self-Correction Loop (Max 3 Iterations)
1. Read `<run_dir>/iter_1/eval_report.json` (and `eval_report.md`).
2. **Inspect `<run_dir>/iter_1/preview.png`** whenever your client supports image viewing: check connector orientation, crystal isolation, decoupling proximity, and congested corridors that DRC alone cannot catch.
3. If `overall_pass` is `false` OR `preview.png` reveals clear engineering defects: revise `<run_dir>/layout_plan_iter2.json` (`iteration: 2`) using `feedback_for_next_iter`, `drc_violations`, `unrouted_nets`, and visual findings → `validate-plan` → `build` (up to 3 iterations).
4. Declare PASS only when `reopened_in_fresh_session == true`, `drc_error_count == 0`, `unrouted_ratlines == 0`, `overall_pass == true`, and visual review is clean. Report output `.eprj3` path, key metrics, active profile, and any `L3_FALLBACK` items needing human check.

## Quick Reference

| Command | Purpose | Exit Codes |
| :--- | :--- | :--- |
| `zhibu-layout doctor [--json]` | Verify Python, assets, `lceda-pro`/`easyeda-pro` ≥ 4.1.70, and `ONLINE` cloud readiness | `0` ready, `1` blocked |
| `zhibu-layout cloud list \| active \| import` | List JLCEDA Cloud `cloud:<uuid>` projects, read-only inspect the user's open window, or import `.epro2` into JLCEDA Cloud | `0` ok, `1` no active |
| `zhibu-layout profile [--show] [--init <path>]` | View default profile or create editable copy | `0` ok |
| `zhibu-layout prepare --project <p> --out-dir <d>` | Parse `cloud:<uuid>` / `active` / `.epro2` / `.eprj3` (including true asymmetric Layer-48 footprint courtyards) + L1/L2/L3 constraints | `0` ok |
| `zhibu-layout validate-plan --context <c> --constraints <k> --plan <p>` | `< 0.2s` zero-coordinate schema & semantic guardrails | `0` pass, `2` invalid |
| `zhibu-layout build --project <p> ... --out-dir <d> [--visible --keep-open --eda-project-name <name> --save-target auto\|cloud\|local]` | Multi-start legalize + writeback + route + pour + independent fresh-session DRC + `eval_report.html`; builds natively in JLCEDA Cloud when `ONLINE` or saves a named local project in `APP_PROJECT_DIR` when `HALF_OFFLINE`/`OFFLINE` | `0` ran, `2` bad plan, `3` failed (`--fail-on-eval-fail`) |
| `zhibu-layout export --project <p> --out-dir <d>` | Optional DRC=0-gated local Gerber/BOM/CPL/3D STEP/iBOM/PDF bundle export (in Cloud mode, JLCEDA Pro also supports direct 1-click ordering) | `0` ok, `3` DRC blocked |

## Rationalization Table & Red Flags — STOP

| Rationalization / Temptation | Reality |
| :--- | :--- |
| "The user gave me `(25, 18)` mm so I'll put `x_mm`/`y_mm` in the plan or call `lceda-pro` directly." | `LayoutPlan` rejects coordinates (`extra="forbid"`), and raw scripts bypass collision, screw-head keepout, decoupling snap, IPC power calc, and crystal protection. Translate intent into zones, `edge_locks`, and `proximity_groups`. |
| "Deadline is tight — skip `validate-plan` to save time." | `validate-plan` takes `< 0.2s` and prevents wasting a 40–60s EDA run. Never skip it. |
| "Just check DRC in the same open session and skip fresh reopen." | Same-session DRC can read stale memory/pour caches and misses persistence bugs. Only fresh-session `build` verification counts. |
| "Skip looking at `preview.png`, DRC is already 0." | `preview.png` is already rendered at zero extra EDA cost. DRC=0 still misses flipped connectors, cramped corridors, and awkward topology. |
| "Write a plausible datasheet page citation so the report looks complete." | Violates zero-hallucination rule. Unindexed ICs MUST stay `L3_FALLBACK` (`DEFERRED_TO_HUMAN`). |
| "Route power first on a 2-layer board." | Thick power trunks wall off 2-layer signal escape. Stage 1 locks high-speed diff/clock first; Stage 2 follows `engineering_profile.yaml` (`after_signals` default). |
