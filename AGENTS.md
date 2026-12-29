# AGENTS.md — 智布 Layout (`zhibu-layout` / ZonePilot)

This repository delivers **智布 Layout (`zhibu-layout`)**, a lightweight deterministic **Hardware Exoskeleton** (`rules` / `place` / `silkscreen` / `audit`) designed to work alongside official **`easyeda-cli`** (`lceda-pro` / `easyeda-pro`) on JLCEDA Pro / EasyEDA Pro (`.eprj3`, `.epro2`, and native Cloud `ONLINE` projects).

## Mandatory Workflow for All AI Agents (Codex, Antigravity, Gemini CLI, Cursor, WorkBuddy, Cline, OpenCode)

Whenever asked to lay out, route, audit, clean silkscreen, or fix DRC/ratlines on a JLCEDA Pro / EasyEDA Pro PCB project:

1. **Load and follow the canonical skill:** [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md) (plus its `references/engineering-profile-guide.md` and `references/plan-schema-guide.md`).
2. **Use the 4-command exoskeleton + official `easyeda-cli` paradigm** (`zhibu-layout doctor | cloud | profile | rules | place | silkscreen | audit | export`, or inside this repo `.\.venv\Scripts\python.exe run_agent.py <subcommand>`):
   - Start with `rules` to compute zero-hallucination stackup impedance, IPC-2152 power widths, decoupling order, overhang allowances, and explicit `L3_FALLBACK` notices (never fabricate datasheet citations).
   - Use `place` only for initial 0-collision placement (never inside a routing-fix loop); perform incremental moves, **pure JLCEDA-native coupled-first routing** (FreeRouting / Java `.dsn/.ses` is retired — never use external uncoupled routers on high-speed differential pairs), length tuning, and copper edits directly in-place on the **same working project** via official `easyeda-cli`. Pass `--visible` when the user wants to watch live canvas updates.
   - Use `silkscreen --in-place` for deterministic 0-collision / 0-upside-down silkscreen cleanup, and read-only `audit` + `preview.png` visual review for surgical coordinate-precise remediation until all checks pass.
   - Never silently clone junk cloud projects on every iteration (`place` and `silkscreen` enforce explicit `--in-place` or `--clone-name <name>`).
   - Never close or disturb `origin: "user"` EDA desktop windows.
   - Never call `lceda-pro open --path <.eprj3>` while JLCEDA Pro is in `ONLINE` mode (it silently downgrades the bridge to `HALF_OFFLINE`); use `cloud:<uuid>`, `active`, or `.epro2` instead.
   - Legacy `prepare` / `validate-plan` / `build` remains frozen for simple 2-layer 1-click compatibility only; do not add 4-layer routing patches to `apply_layout_and_route.js`.
3. **Environment & Open-Source Hygiene:**
   - Windows PowerShell 5.1: chain commands with `;` (not `&&`) and check `$LASTEXITCODE`.
   - This is a **Public MIT open-source repository** (`https://github.com/ChenACKLab/zhibu-layout`). Never commit `.env`, API keys, personal JLCEDA Cloud UUIDs, customer codes, or local absolute user paths into tracked files; keep local session artifacts under gitignored `out/` or `runs/`.
   - Run `pytest -v` before committing any code or skill changes (including `.agents/skills/zhibu-layout/` ↔ `.claude/skills/zhibu-layout/` byte-for-byte sync checks).
