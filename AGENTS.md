# AGENTS.md — 智布 Layout (`zhibu-layout` / ZonePilot)

This repository delivers **智布 Layout (`zhibu-layout`)**, a lightweight deterministic **7-command Hardware Exoskeleton** (`rules` / `place` / `route-pair` / `route-native` / `pour-stitch` / `silkscreen` / `audit`) designed to work alongside official **`easyeda-cli`** (`lceda-pro` / `easyeda-pro`) on JLCEDA Pro / EasyEDA Pro (`.eprj3`, `.epro2`, and native Cloud `ONLINE` projects).

## Mandatory Workflow for All AI Agents (Codex, Antigravity, Gemini CLI, Cursor, WorkBuddy, Cline, OpenCode)

Whenever asked to lay out, route, audit, clean silkscreen, or fix DRC/ratlines on a JLCEDA Pro / EasyEDA Pro PCB project:

1. **Load and follow the canonical skill:** [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md) (plus on-demand references under `.agents/skills/zhibu-layout/references/`: `jlceda-pitfalls.md`, `edges-schema.md`, `engineering-profile-guide.md`, and legacy `plan-schema-guide.md`).
2. **Respect the official `easyeda-cli` boundary & anti-black-box rules:**
   - Official **`easyeda-cli`** skill owns connecting, CLI detection, `doc api`/`doc format`, sessions, `invoke --code-file`, and `format validate`.
   - **`zhibu-layout`** owns **how to lay out a board well** (`zhibu-layout doctor | cloud | profile | rules | place | route-pair | route-native | pour-stitch | silkscreen | audit | export`, or inside this repo `.\.venv\Scripts\python.exe run_agent.py <subcommand>`). All 7 exoskeleton commands accept `cloud:<uuid>`, `active`, `.epro2`, and local `.eprj3`.
   - Start with `rules` to compute zero-hallucination stackup impedance, IPC-2152 power widths, decoupling order, overhang allowances, and explicit `L3_FALLBACK` notices (never fabricate datasheet citations).
   - Use `place` only for initial 0-collision placement (never inside a routing-fix loop); perform high-speed pairs via `route-pair` (`strict=true`, zero silent single-ended fallback; `--tune-skew-mm` is disabled pending live primitive deletion), low-speed/power nets via `route-native` (inner GND masked safely), thermal/return vias and pours via `pour-stitch`, and surgical local edits/skew tuning directly in-place via official `easyeda-cli`. Pass `--visible` when the user wants to watch live canvas updates.
   - Use `silkscreen --in-place` for deterministic 0-collision / 0-upside-down / deduplicated silkscreen cleanup, and read-only `audit` + `preview.png` visual review until `drc_error_count == 0`, `unrouted_ratlines == 0`, and `actionable_fixes == []`.
   - Never silently clone junk cloud projects on every iteration (`--in-place` vs `--clone-name <name>` is enforced).
   - Never close or disturb `origin: "user"` EDA desktop windows, and never call `lceda-pro open --path <.eprj3>` while JLCEDA Pro is in `ONLINE` mode (use `cloud:<uuid>`, `active`, or `.epro2` instead).
   - Do not promote single-board scripts into `src/` before validating on ≥ 2 distinct board topologies.
   - Legacy `prepare` / `validate-plan` / `build` remains frozen for simple 2-layer 1-click compatibility only; do not add 4-layer routing patches to `apply_layout_and_route.js`.
3. **Environment & Open-Source Hygiene:**
   - Windows PowerShell 5.1: chain commands with `;` (not `&&`) and check `$LASTEXITCODE`.
   - This is a **Public MIT open-source repository** (`https://github.com/ChenACKLab/zhibu-layout`). Never commit `.env`, API keys, personal JLCEDA Cloud UUIDs, customer codes, or local absolute user paths into tracked files; keep local session artifacts under gitignored `out/` or `runs/`.
   - Run `pytest -v` before committing any code or skill changes (including `.agents/skills/zhibu-layout/` ↔ `.claude/skills/zhibu-layout/` byte-for-byte sync checks).
