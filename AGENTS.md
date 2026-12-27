# AGENTS.md — 智布 Layout (`zhibu-layout` / ZonePilot)

This repository delivers **智布 Layout (`zhibu-layout`)**, a deterministic-plus-LLM closed-loop PCB layout and routing workflow for **JLCEDA Pro / EasyEDA Pro (`.eprj3`, `.epro2`, and native Cloud `ONLINE` projects)**.

## Mandatory Workflow for All AI Agents (Codex, Antigravity, Gemini CLI, Cursor, WorkBuddy, Cline, OpenCode)

Whenever asked to lay out, route, fix DRC/ratlines, or iterate on a JLCEDA Pro / EasyEDA Pro PCB project:

1. **Load and follow the canonical skill:** [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md) (plus its `references/plan-schema-guide.md` and `references/engineering-profile-guide.md`). Follow **all 6 steps** strictly without shortcuts — do not skip profile confirmation (Step 1), `L3_FALLBACK` reporting (Step 2), fresh zero-coordinate plan authoring (Step 3), `validate-plan` + fresh-session `build` (Step 4), or `preview.png` visual review & plan-level iteration (Step 5).
2. **Use the atomic CLI** (`zhibu-layout doctor | cloud | profile | prepare | validate-plan | build`, or inside this repo `.\.venv\Scripts\python.exe run_agent.py <subcommand>`):
   - Never guess or emit `x_mm`/`y_mm` component coordinates in `layout_plan.json`.
   - Never fabricate datasheet citations — report every `L3_FALLBACK` notice explicitly before building.
   - Never skip `validate-plan`, independent fresh-session DRC verification (`build`), or `preview.png` visual inspection.
   - Never close or disturb `origin: "user"` EDA desktop windows.
   - Never call `lceda-pro open --path <.eprj3>` while JLCEDA Pro is in `ONLINE` mode (it silently downgrades the bridge to `HALF_OFFLINE`); use `cloud:<uuid>`, `active`, or `.epro2` instead.
3. **Environment & Open-Source Hygiene:**
   - Windows PowerShell 5.1: chain commands with `;` (not `&&`) and check `$LASTEXITCODE`.
   - This is a **Public MIT open-source repository** (`https://github.com/ChenACKLab/zhibu-layout`). Never commit `.env`, API keys, personal JLCEDA Cloud UUIDs, customer codes, or local absolute user paths into tracked files; keep local session artifacts under gitignored `out/` or `runs/`.
   - Run `pytest -v` before committing any code or skill changes (including `.agents/skills/zhibu-layout/` ↔ `.claude/skills/zhibu-layout/` sync checks).
