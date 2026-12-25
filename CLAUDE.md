# CLAUDE.md — 智布 Layout (`zhibu-layout` / ZonePilot)

When working on JLCEDA Pro / EasyEDA Pro (`.eprj3`) PCB layout, routing, or DRC closure in Claude Code:

- Follow the canonical skill at [`.claude/skills/zhibu-layout/SKILL.md`](.claude/skills/zhibu-layout/SKILL.md) (kept byte-identical with [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md)).
- Drive all PCB work through the atomic CLI (`zhibu-layout doctor | profile | prepare | validate-plan | build`, or `python run_agent.py <subcommand>`).
- Hard rules: zero `x_mm`/`y_mm` coordinates in `layout_plan.json`, zero fabricated datasheet citations (`L3_FALLBACK` must be reported explicitly), mandatory `validate-plan` + fresh-session `build` DRC=0 + `preview.png` visual review, and never touch `origin: "user"` EDA windows.
- Before committing code or skill edits, run `pytest -v` and keep `.agents/skills/zhibu-layout/` and `.claude/skills/zhibu-layout/` strictly synchronized.
