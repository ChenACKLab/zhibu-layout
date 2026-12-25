# AGENTS.md — 智布 Layout (`zhibu-layout` / ZonePilot)

This repository delivers **智布 Layout (`zhibu-layout`)**, a deterministic-plus-LLM closed-loop PCB layout and routing workflow for **JLCEDA Pro / EasyEDA Pro (`.eprj3`)**.

## Mandatory Workflow for All AI Agents (Codex, Antigravity, Gemini CLI, Cursor, WorkBuddy, Cline, OpenCode)

Whenever asked to lay out, route, fix DRC/ratlines, or iterate on a `.eprj3` PCB project:

1. **Load and follow the canonical skill:** [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md) (plus its `references/plan-schema-guide.md` and `references/engineering-profile-guide.md`).
2. **Use the atomic CLI** (`zhibu-layout doctor | profile | prepare | validate-plan | build`, or inside this repo `.\.venv\Scripts\python.exe run_agent.py <subcommand>`):
   - Never guess or emit `x_mm`/`y_mm` component coordinates in `layout_plan.json`.
   - Never fabricate datasheet citations — report every `L3_FALLBACK` notice explicitly.
   - Never skip `validate-plan`, independent fresh-session DRC verification (`build`), or `preview.png` visual inspection.
   - Never close or disturb `origin: "user"` EDA desktop windows.
3. **Environment notes:**
   - Windows PowerShell 5.1: chain commands with `;` (not `&&`) and check `$LASTEXITCODE`.
   - Keep this GitHub repository Private unless explicitly instructed otherwise by the maintainer.
   - Run `pytest -v` before committing any code or skill changes (including `.agents/skills/zhibu-layout/` ↔ `.claude/skills/zhibu-layout/` sync checks).
