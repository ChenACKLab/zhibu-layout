# 智布 Layout（ZonePilot / `zhibu-layout`）通用多端 Agent Workflow 与 V2-M2a 提速实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` (inline execution with TDD and final whole-branch fresh review) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver V2-M2a — 4× batch copper-rebuild speedup (`< 60s` on Case 1 & Case 2 while maintaining 3/3 native `DRC=0`), portable CWD-independent atomic CLI (`doctor`, `profile`, `prepare`, `validate-plan`, `build`), and a TDD-verified cross-Agent universal workflow/Skill package (`.agents/skills/zhibu-layout/`, `.claude/skills/zhibu-layout/`, `AGENTS.md`, `CLAUDE.md`, `.cursor/rules/zhibu-layout.mdc`).

**Architecture:** Extract CWD-independent asset resolution (`src/paths.py`) and dual-edition EDA detection (`lceda-pro` / `easyeda-pro`), upgrade schemas (`ProviderName`, `RunTelemetry.client`, optional `LayoutPlan.power_routing_order`) & full V2 semantic guardrails, expose atomic subcommands in `src/cli.py` (with `zhibu-layout` console script and 100% backward-compatible `run_agent.py`), refactor `stage3_gnd_escape_dropper` in `src/bridge/scripts/apply_layout_and_route.js` to batch copper rebuilds, and author + TDD-test the canonical Agent Skill and multi-client adapters.

**Tech Stack:** Python 3.13 (`pydantic>=2.9`, `pyyaml`, `rich`, `shapely`, `pytest`), Node/Browser JS inside JLCEDA Pro CLI (`lceda-pro 4.1.128`), Open Agent Skills (`SKILL.md`).

**Spec:** `docs/superpowers/specs/2026-12-25-zhibu-universal-agent-workflow-design.md`

## Global Constraints

- Zero LLM absolute coordinates (`LayoutPlan` `extra="forbid"` rejects any `x_mm`/`y_mm`).
- Mandatory fresh-session reopen verification (`save → close --destroy → fresh open → PCB_Drc.checkDetailed() + getRatlines()`).
- Traceable L1/L2/L3 knowledge funnel; zero fabricated datasheet clauses.
- No hardcoded subjective process preferences (`engineering_profile.yaml` authoritative when `LayoutPlan.power_routing_order` is `None`).
- Never interfere with `origin: "user"` GUI windows; destroy all CLI sessions and remove `_zhibu_stage_*` dirs.
- Keep GitHub repo Private; never change visibility; preserve 100% backward compatibility with `python run_agent.py --project ...` and all 29 existing unit tests.
- Windows PowerShell 5.1 compatible commands; forward slashes for EDA paths.

## Review Focus

1. **Running `zhibu-layout` from an arbitrary external directory (outside repo root)**: `prepare`, `profile`, `validate-plan`, `build` must resolve `config/`, `rules/`, `knowledge_base/`, and `src/bridge/scripts/*.js` without relying on `Path.cwd()`. Covered by `test_paths_resolve_from_arbitrary_cwd` (Task 1) and `test_cli_profile_and_validate_from_external_cwd` (Task 3).
2. **Appending to an existing legacy `benchmark_summary.csv` lacking the `client` column**: `_append_benchmark_csv` must safely upgrade headers and backfill empty `client` values for historical rows without column shift or data loss. Covered by `test_benchmark_csv_upgrades_legacy_header_without_shifting_rows` (Task 2).
3. **`engineering_profile.yaml` `joint_with_class_rules` silently overridden by default `LayoutPlan`**: omitting `power_routing_order` in `LayoutPlan` must inherit `profile.routing_and_vias.power_routing_order` instead of forcing `AFTER_SIGNALS`, while legacy plans with explicit `"AFTER_SIGNALS"` keep working. Covered by `test_power_routing_order_inherits_profile_when_omitted_and_allows_override` (Task 2).
4. **Malformed or non-JSON `layout_plan.json` / invalid `ordered_chains` / duplicate `edge_locks` passed to `validate-plan` or `build`**: must return clean exit code `2` with actionable numbered errors (and valid JSON when `--json` is passed), never crash with raw traceback. Covered by `test_validate_plan_cli_reports_schema_and_semantic_errors_cleanly` (Task 3).
5. **Cold-start EDA (`connected: false`) vs bridge mismatch (`versionMatch: false`) vs old version (`< 4.1.70`) in `doctor`**: cold-start and `OFFLINE` return exit `0` with warnings; version `< 4.1.70` or `versionMatch: false` returns exit `1`. Covered by `test_doctor_exit_codes_for_cold_start_mismatch_and_old_version` (Task 3).

---

### Task 1: Portable Asset Paths, Dual-Edition EDA Detection & Packaging

**Files:**
- Create: `src/paths.py`
- Modify: `src/bridge/lceda_cli.py`, `src/schemas/engineering_profile.py`, `src/knowledge/retriever.py`, `src/llm/client.py`, `src/parser/board_parser.py`, `src/engine/executor.py`, `src/evaluator/board_evaluator.py`, `pyproject.toml`
- Test: `tests/unit/test_paths_and_eda_detection.py`

**Interfaces:**
- Produces `src/paths.py`: `get_zhibu_home() -> Path`, `get_default_profile_path() -> Path`, `get_models_config_path() -> Path`, `get_rules_path() -> Path`, `get_datasheet_dir() -> Path`, `get_oshw_index_path() -> Path`, `get_bridge_script_path(name: str) -> Path`
- Produces `src/bridge/lceda_cli.py`: `EdaDetectionResult` dataclass, `detect_eda_executable(explicit: str | None = None) -> EdaDetectionResult`, `parse_version_tuple(version_str: str) -> tuple[int, int, int] | None`, `discover_allowed_project_roots(edition: str | None = None) -> list[Path]`

- [ ] **Step 1:** Write failing unit tests in `tests/unit/test_paths_and_eda_detection.py` testing `src/paths.py` resolution from an arbitrary `tmp_path` CWD (and `ZHIBU_HOME` override), `detect_eda_executable` priority (`LCEDA_PRO_BIN` / `EASYEDA_PRO_BIN` → `PATH` `lceda-pro`/`easyeda-pro` → default install paths), and `parse_version_tuple`.
- [ ] **Step 2:** Run `.\.venv\Scripts\python.exe -m pytest tests/unit/test_paths_and_eda_detection.py -v` and confirm RED failure (`ModuleNotFoundError: src.paths`).
- [ ] **Step 3:** Implement `src/paths.py`, upgrade `src/bridge/lceda_cli.py` (auto-detect executable in `LcedaCli.__init__` when `executable is None`), wire asset paths across `src/schemas/engineering_profile.py`, `src/knowledge/retriever.py`, `src/llm/client.py`, `src/parser/board_parser.py`, `src/engine/executor.py`, `src/evaluator/board_evaluator.py`, and update `pyproject.toml` with `[project.scripts] zhibu-layout = "src.cli:main"` and `[tool.setuptools.package-data] "src.bridge" = ["scripts/*.js"]`.
- [ ] **Step 4:** Run full `pytest -v` and confirm all tests pass.
- [ ] **Step 5:** Commit Task 1.

---

### Task 2: Schema Upgrades, Full V2 Semantic Guardrails & Safe CSV Migration

**Files:**
- Create: `src/benchmark_csv.py`
- Modify: `src/schemas/eval_report.py`, `src/schemas/layout_plan.py`, `src/engine/executor.py`, `src/planner/layout_planner.py`, `run_agent.py`, `docs/schemas/eval_report.schema.json`, `docs/schemas/layout_plan.schema.json`
- Test: `tests/unit/test_v2_m2a_schemas_and_semantics.py`

**Interfaces:**
- Consumes: `src/paths.py`
- Produces:
  - `src/schemas/eval_report.py`: expanded `ProviderName`, `RunTelemetry.client: str = "cli"`
  - `src/schemas/layout_plan.py`: `LayoutPlan.power_routing_order: Literal["AFTER_SIGNALS", "JOINT_WITH_CLASS_RULES"] | None = None`
  - `src/planner/layout_planner.py`: `validate_plan_semantics(plan, context, constraints) -> list[str]` covering zones, edge_locks (including duplicate `(edge, order_along_edge)`), side_overrides, decoupling_pairings, proximity_groups, ordered_chains, power_delivery_plan, crystal_protections, ground_pour_layers, constraint_responses
  - `src/benchmark_csv.py`: `BENCHMARK_CSV_HEADERS`, `append_benchmark_csv(csv_path: Path, row: dict[str, object]) -> None` (safely migrating legacy CSVs lacking `client`)

- [ ] **Step 1:** Write failing unit tests in `tests/unit/test_v2_m2a_schemas_and_semantics.py` covering expanded `ProviderName` (`anthropic`/`qwen`/`other`) + `client`, `power_routing_order` inheritance/override in `_build_engine_and_staged_plan`, V2 semantic checks (`ordered_chains`, `power_delivery_plan`, `crystal_protections`, duplicate edge-lock order), and legacy CSV upgrade.
- [ ] **Step 2:** Run `pytest tests/unit/test_v2_m2a_schemas_and_semantics.py -v` and confirm RED failures.
- [ ] **Step 3:** Implement schema updates, re-export `docs/schemas/*.schema.json` via `python scripts/export_schemas.py`, fix `executor.py` precedence, extend `validate_plan_semantics`, extract `src/benchmark_csv.py` and re-export in `run_agent.py`.
- [ ] **Step 4:** Run full `pytest -v` (confirming `test_exported_docs_schemas_match_pydantic_models` and all prior tests stay green).
- [ ] **Step 5:** Commit Task 2.

---

### Task 3: Atomic Subcommand CLI (`src/cli.py`) & Unified `run_agent.py` Dispatcher

**Files:**
- Create: `src/cli.py`
- Modify: `run_agent.py`
- Test: `tests/unit/test_atomic_cli.py`

**Interfaces:**
- Consumes: `src/paths.py`, `src/bridge/lceda_cli.py`, `src/schemas/*`, `src/planner/layout_planner.py`, `src/parser`, `src/knowledge`, `src/engine`, `src/evaluator`, `src/benchmark_csv.py`
- Produces `src/cli.py`:
  - `run_doctor(cli: LcedaCli | None = None) -> dict[str, Any]` (with `ready: bool`, `warnings: list[str]`, `errors: list[str]`, `exit_code: int`)
  - `render_prepare_summary(context, constraints, profile, out_dir) -> tuple[str, dict[str, Any]]`
  - `run_prepare(project, out_dir, profile_path=None, headless=True, cli=None) -> dict[str, Any]`
  - `run_validate_plan(context_path, constraints_path, plan_path) -> dict[str, Any]`
  - `run_build(...) -> dict[str, Any]`
  - `main(argv: list[str] | None = None) -> int`

- [ ] **Step 1:** Write failing unit tests in `tests/unit/test_atomic_cli.py` covering `doctor` exit codes (`0` for cold-start/`OFFLINE`, `1` for `<4.1.70`/`versionMatch:false`/missing CLI), `profile --show` and `profile --init` from external CWD, `render_prepare_summary` compactness & L3/P0-P1 listing, `validate-plan` exit `0` vs exit `2` on invalid JSON / coordinates / semantic errors, `build` validation gate & `--fail-on-eval-fail` exit code `3`, and `run_agent.py` subcommand vs legacy dispatch.
- [ ] **Step 2:** Run `pytest tests/unit/test_atomic_cli.py -v` and confirm RED failure.
- [ ] **Step 3:** Implement `src/cli.py`, wire `run_agent.py` dispatcher, and run `.\.venv\Scripts\pip.exe install -e ".[dev]" --no-deps --no-build-isolation` so `zhibu-layout.exe` console script is live.
- [ ] **Step 4:** Run full `pytest -v` and `.\.venv\Scripts\zhibu-layout.exe doctor --json` to verify live CLI.
- [ ] **Step 5:** Commit Task 3.

---

### Task 4: 4× Batch Copper-Rebuild Speedup (`apply_layout_and_route.js`) & Live 3-Case Verification

**Files:**
- Modify: `src/bridge/scripts/apply_layout_and_route.js`

**Interfaces:**
- Preserves exact input/output JSON contract of `apply_layout_and_route.js` consumed by `src/engine/executor.py`.

- [ ] **Step 1:** Refactor `apply_layout_and_route.js`:
  - Reduce `runAutoRouteJob` poll interval from `600ms` to `200ms` and trim redundant sleeps (`500/400ms -> 150ms`, save wait `2000ms -> 800ms`);
  - Consolidate `stage1Vias` + `postRouteVias` rebuilds inside `placeVerifiedVias` (avoid unnecessary double-rebuilds when no vias placed);
  - Replace serial per-pad loop in `stage3_gnd_escape_dropper` with 4-pass batch algorithm:
    - **Pass A**: Try 0 direct dogleg to nearest connected GND via (0 pour rebuilds);
    - **Pass B**: Batch non-conflicting same-layer Voronoi top stubs across all remaining unrouted GND pads → 1 pre-DRC prune (ignoring `/Copper|Pour|Region|Fill/i`) → 1 `rebuildAllCopperRegions()` → 1 DRC & connectivity check keeping only clean connected stubs (up to 1 retry wave with 2nd-choice stub/45° dogleg);
    - **Pass C**: Batch non-conflicting compliant `minVia` (`engineConfig.rules.via`) + stub across any remaining unrouted GND pads → 1 pre-DRC prune → 1 `rebuildAllCopperRegions()` → 1 DRC & connectivity check;
    - **Pass D**: Stubborn single-pad fallback (max 2 alternates per pad) + single final rebuild if modified.
- [ ] **Step 2:** Run real end-to-end atomic CLI (`prepare → validate-plan → build`) on **Case 1**, **Case 2**, and **Case 3** using `examples/gemini_plans/case{1,2,3}_gemini_plan.json` into `runs/v2_m2a_case{1,2,3}/`.
- [ ] **Step 3:** Inspect `eval_report.json` for all 3 cases: verify `DRC=0`, `unrouted=0%`, Case 1 `diff_pair_max_skew_mm == 0.0`, `constraint_compliance_rate == 1.0`, and Case 1 & Case 2 `engine_latency_sec < 60s`. Verify zero residual CLI sessions and zero `_zhibu_stage_*` temp dirs.
- [ ] **Step 4:** Commit Task 4.

---

### Task 5: Universal Multi-Agent Skill & Adapters (TDD RED-GREEN-REFACTOR)

**Files:**
- Create: `.agents/skills/zhibu-layout/SKILL.md`, `.agents/skills/zhibu-layout/references/plan-schema-guide.md`, `.agents/skills/zhibu-layout/references/engineering-profile-guide.md`, `.claude/skills/zhibu-layout/SKILL.md`, `.claude/skills/zhibu-layout/references/plan-schema-guide.md`, `.claude/skills/zhibu-layout/references/engineering-profile-guide.md`, `AGENTS.md`, `CLAUDE.md`, `.cursor/rules/zhibu-layout.mdc`
- Test: `tests/unit/test_skill_package.py`

- [ ] **Step 1 (RED — Skill TDD baseline):** Dispatch a fresh subagent WITHOUT `SKILL.md` on a realistic multi-pressure PCB layout scenario (tight deadline + user urges quick coordinate placement + unknown IC in netlist) and record exact baseline failures/rationalizations verbatim.
- [ ] **Step 2 (RED — Automated package tests):** Write failing `tests/unit/test_skill_package.py` checking `SKILL.md` frontmatter (`name: zhibu-layout`, `description` starts with `Use when`, <= 1024 chars, no workflow steps leaked in description), byte-identical sync between `.agents/skills/zhibu-layout/` and `.claude/skills/zhibu-layout/`, existence of all referenced files, and presence of `AGENTS.md`, `CLAUDE.md`, `.cursor/rules/zhibu-layout.mdc`.
- [ ] **Step 3 (GREEN):** Author canonical `.agents/skills/zhibu-layout/SKILL.md` + `references/plan-schema-guide.md` + `references/engineering-profile-guide.md` addressing observed RED failures, copy byte-identically to `.claude/skills/zhibu-layout/`, and author thin adapters `AGENTS.md`, `CLAUDE.md`, `.cursor/rules/zhibu-layout.mdc`.
- [ ] **Step 4 (VERIFY GREEN + REFACTOR):** Run `pytest tests/unit/test_skill_package.py -v` (PASS), and re-run the exact multi-pressure scenario WITH `SKILL.md` on a fresh subagent; close any remaining loopholes and re-verify if needed.
- [ ] **Step 5:** Commit Task 5.

---

### Task 6: Docs, Final Whole-Branch Review, Full Verification & Private Push

**Files:**
- Modify: `README.md`, `docs/ACCEPTANCE.md`, `docs/HANDOFF.md`

- [ ] **Step 1:** Update `README.md` (multi-Agent 3-step setup for Codex / Claude Code / Antigravity / Cursor / WorkBuddy / Gemini CLI / Cline + "一句话让 AI 自动安装" + V2-M2a speedup benchmark table), `docs/ACCEPTANCE.md`, and `docs/HANDOFF.md` with exact freshly measured V2-M2a numbers.
- [ ] **Step 2:** Run full test suite (`.\.venv\Scripts\python.exe -m pytest -v`) and `.\.venv\Scripts\zhibu-layout.exe doctor`, confirm zero leftover `origin: "cli"` sessions and zero `_zhibu_stage_*` dirs.
- [ ] **Step 3:** Dispatch fresh whole-branch code reviewer subagent across `0540054..HEAD` against spec & Review Focus; fix any Critical/Important findings via TDD in one pass.
- [ ] **Step 4:** Re-run full `pytest -v` (and re-verify affected `.eprj3` case if JS/engine changed), commit final docs/fixes, and push to private `origin/main` (confirm repo stays Private).
