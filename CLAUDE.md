# CLAUDE.md — 智布 Layout (`zhibu-layout` / ZonePilot)

When working on JLCEDA Pro / EasyEDA Pro (`.eprj3`, `.epro2`, or Cloud `ONLINE`) PCB layout, routing, silkscreen cleanup, or DRC closure in Claude Code:

- Follow the canonical skill at [`.claude/skills/zhibu-layout/SKILL.md`](.claude/skills/zhibu-layout/SKILL.md) (kept byte-identical with [`.agents/skills/zhibu-layout/SKILL.md`](.agents/skills/zhibu-layout/SKILL.md)).
- Let the official **`easyeda-cli`** skill handle connecting, CLI detection, `doc api`/`doc format`, sessions, and live JS edits; drive PCB layout through the **7-command exoskeleton** (`zhibu-layout rules | place | route-pair | route-native | pour-stitch | silkscreen | audit`, plus `doctor | cloud | profile | export`, or `python run_agent.py <subcommand>`).
- Hard rules: zero fabricated datasheet citations (`L3_FALLBACK` must be surfaced explicitly), zero silent single-ended diff-pair fallback (`--tune-skew-mm` is disabled), zero silent junk cloud clones, fresh-session `audit` (`DRC=0`, `0` ratlines, `actionable_fixes == []`) + `preview.png` visual review, never disturb `origin: "user"` EDA windows, and never open `.eprj3` via CLI while JLCEDA Pro is in `ONLINE` mode.
- Legacy `prepare` / `validate-plan` / `build` is frozen for simple 2L compatibility only.
- Before committing code or skill edits, run `pytest -v` and keep `.agents/skills/zhibu-layout/` and `.claude/skills/zhibu-layout/` strictly synchronized.
