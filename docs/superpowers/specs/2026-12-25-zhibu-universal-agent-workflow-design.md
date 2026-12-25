# 智布 Layout（ZonePilot / `zhibu-layout`）通用多端 AI Agent Workflow 与 V2-M2a 提速设计文档

> **日期**：2026-12-25  
> **所属里程碑**：阶段 A（V2-M2a）  
> **对标赛事**：嘉立创EDA「AI驱动硬件开发工具生态热身赛」—— AI Agent 赛道（`oshwhub.com/activities/ai-hardware-tool-ecosystem`），对标官方 `easyeda/easyeda-cli-skill` 生态规范  
> **基线提交**：`0540054`（V2-M1 已达成 3/3 原生 `DRC=0`、29 项单测通过）  
> **状态**：已通过独立审阅，待最终确认后进入实施计划

---

## 一、意图与背景（Why）

智布 Layout（`zhibu-layout`）已完成核心硬件工程闭环（V2-M1：可配工艺档案、IPC-2152 + 焊盘几何联立电源计算、Stage 1 高速先布锁线 + 45° 蛇形等长调谐、Stage 2 先信号后电源、Stage 3 晶振防护/主动地孔/缝合地孔 + 独立新会话重开原生 `DRC=0` 复验）。

但当前形态仍以单入口闭环脚本 `run_agent.py` 为主，存在两个制约真实使用和赛事跨端横评的瓶颈：
1. **单板施工耗时偏长**：Case 1（173.9s）和 Case 2（135.1s）中，75%+ 耗时消耗在 `stage3_gnd_escape_dropper` 逐焊盘串行调用 30+ 次 `rebuildAllCopperRegions()` 上，导致人机交互或 Agent 多轮自纠偏等待过久；
2. **缺乏面向市面上主流 AI Agent 的标准 Workflow 与原子命令**：主流终端/IDE Agent（Codex、Claude Code、Antigravity、Cursor、WorkBuddy、Gemini CLI、Cline 等）最擅长“自主调原子 CLI → 读紧凑摘要 → 与工程师确认工艺 → 产出结构化规划 → 校错 → 施工 → 多模态看 `preview.png` 自纠偏”，而当前缺少标准 `SKILL.md`、多端发现入口、秒级 `validate-plan` 护栏以及跨客户端遥测/双版本 EDA 自动探测。

**本轮目标**：在严格守住项目六条工程硬红线的前提下，将 `zhibu-layout` 升级为一套**快（单板施工 < 60s）、稳（3/3 原生 `DRC=0` 零回退）、通用（市面上主流 AI Agent 零额外 API Key 开箱即用）**的标准 PCB Layout 工作流。

---

## 二、目标、非目标与反目标

### 目标（Goals）
1. **4× 施工提速（A1）**：重构 `stage3_gnd_escape_dropper` 为分阶段全板批量铜皮重建，优化自动布线轮询节奏，使 Case 1 / Case 2 `engine_latency_sec < 60s`，且 3/3 基准工程继续保持原生 `DRC=0`、未布通 `0%`、USB 差分 `0.000 mm`、约束遵从率 `100%`。
2. **原子子命令 CLI + 跨端兼容（A2）**：提供 `doctor`、`prepare`、`validate-plan`、`build` 四个原子子命令（同时 100% 向后兼容旧 `python run_agent.py --project ...` 闭环调用），支持 `lceda-pro`（国内版）与 `easyeda-pro`（海外版）自动探测，扩展跨客户端遥测字段（`client` + 扩展 `ProviderName`），并补齐 V2 规划字段的确定性语义校验。
3. **主流 Agent 通用 Workflow 包（A3）**：以开放 Agent Skills 规范 `.agents/skills/zhibu-layout/SKILL.md` 为单一事实来源，配紧凑参考手册与多端轻量入口适配（`AGENTS.md`、`CLAUDE.md`、`.claude/skills/zhibu-layout/SKILL.md`、`.cursor/rules/zhibu-layout.mdc` 及 `README.md` 各客户端接入说明），支持交互式工艺确认 + 多模态审图自纠偏闭环。

### 非目标（Non-Goals）
- 不在本轮实现阶段 B（丝印合法化器、Case 4 保险丝示范板、模块 5 全部物理几何指标升级）和阶段 C（在线 Datasheet PDF 抓取缓存、跨客户端真实跑分横评、转 Public 发布）。
- 不在本轮封装独立 MCP Server（后续可在同一套原子函数上零成本扩展）。
- 不改变六条核心架构约束（禁止 LLM 输出绝对坐标、强制独立新会话重开验证、三级可溯源知识漏斗、不写死主观工艺偏好、Client-First + API 可选、会话安全清洁）。

### 反目标（Anti-Goals，出现即视为失败）
- **为了提速牺牲质量**：任何案例出现 DRC > 0、未布通飞线 > 0、USB 差分等长恶化、漏掉独立新会话重开验证或引入 2L `stage3_gnd_link` 冗余地线。
- **多端 Skill 文案漂移或上下文臃肿**：在多个文件各写一套互不一致的冗长说明，或让宿主 Agent 被迫把 80KB 原始 JSON 全塞进上下文。
- **破坏既有调用习惯**：已有 `run_agent.py --project ...`、`pytest` 29 项既有单测、既有 `benchmark_summary.csv` 历史行被破坏。
- **客户端假设写死**：假设用户只用 Windows PowerShell、只装 `lceda-pro`、或只能跑 5 家固定模型厂商。

---

## 三、方案对比与选型（Approaches）

在讨论阶段评估了两种交付形态：

| 方案 | 核心形态 | 优点 | 权衡 / 局限 |
| :--- | :--- | :--- | :--- |
| **方案 1（已选定）** | **标准 Agent Skill + 原子 CLI + 多端入口适配**（`.agents/skills/` + `AGENTS.md` / `CLAUDE.md` / `.claude/skills/` / `.cursor/rules/`） | 零常驻进程、克隆/导入即可用、天然兼容 Codex / Claude Code / Antigravity / Cursor / WorkBuddy / Gemini CLI / Cline；最契合赛事展示与跨客户端横评；上下文高效按需加载 | 依赖宿主 Agent 具备终端执行能力（市面上所有主流代码/工程 Agent 均已原生支持） |
| **方案 2（暂缓）** | 在方案 1 基础上额外封装本地 stdio MCP Server | 额外覆盖无终端权限的纯 MCP 桌面端 | 增加 MCP 依赖、客户端 JSON 配置门槛与调试面，当前阶段性价比低于先把 CLI + Skill 打磨扎实 |

**选定结论**：采用 **方案 1**，并将 A2 原子逻辑清晰收敛在 `src/workflow/`（或 `src/cli.py`）纯 Python 服务函数中，为未来按需零成本加壳 MCP Server 预留清晰接口。

---

## 四、详细设计

### 模块 A1：4× 批量铜皮重建提速（`src/bridge/scripts/apply_layout_and_route.js`）

#### 根因分析
当前 `stage3_gnd_escape_dropper` 在 `for (const gp of targetGndPads)` 内逐焊盘执行 Try 1（最多 3 次 `rebuildAllCopperRegions()`）、Try 1b（最多 2 次）、Try 2（最多 4 次），每次铜皮重建耗 3–4 秒，导致单板累积 30+ 次重建（100s+）。

#### 批量改造方案
将 `stage3_gnd_escape_dropper` 重构为 **4 个明确 Pass**（仍严格遵循“不依赖重建后的 `undoLastCommandGroup()`，全部按显式图元 ID `delete()` 裁剪”的硬规）：

1. **Pass A — 零重建直连最近已连通 GND 过孔（Try 0 保留并集中前置）**
   - 对所有当前未连通 GND 焊盘，优先尝试 1~2 段短线直连 200 mil 内已连通的 GND 过孔（不触发 `rebuildAllCopperRegions()`），通过 `checkDetailed()` 验证非 `No Connection` 错误不增加且 `No Connection` 数量下降即保留。
   - 耗时：< 1s，零铜皮重建。
2. **Pass B — 全板批量同层短线逃逸（Batch Try 1）**
   - 收集 Pass A 后仍未连通的 GND 焊盘列表；
   - 为每个焊盘按现有 Voronoi 最大净距评分选出第 1 顺位无几何自冲突短线（同时保证本批次不同焊盘的候选线之间也互不碰撞，间距 ≥ `8 + 5` mil），**一次性全部创建**；
   - 执行 **1 次**预检 `checkDetailed()`（过滤 `/Copper|Pour|Region|Fill/i` 旧铜皮假报），按图元 ID 批量删除引发实体碰撞的短线；
   - 若仍有存活候选线，执行 **1 次** `rebuildAllCopperRegions()` + **1 次** `checkDetailed()`：
     - 删除引发任何真实 DRC 违例的候选线（并标记需要再重建）；
     - 检查哪些目标焊盘已从 `No Connection` 集合中消失：成功逃逸的保留并加入 `escSegs`，未接通铜皮的无效短线按 ID 清理。
   - 最多重复 1 轮次选角度（备选第 2 顺位或 45° dogleg 批量），总计最多 2 次 `rebuildAllCopperRegions()`。
3. **Pass C — 全板批量合规地孔逃逸（Batch Try 2）**
   - 仅对 Pass B 后仍未连通的极少数 GND 焊盘，基于 `engineConfig.rules.via`（如 `12/24 mil`，绝不硬编码）计算 Voronoi 最高分候选 `(via + stub)`，并在批次内做**互不碰撞过滤**（不同焊盘新地孔中心距 ≥ `viaDia + 10 mil`）；
   - **一次性批量创建**地孔 + 短线 → **1 次**忽略旧铜皮的预检删冲突项 → **1 次** `rebuildAllCopperRegions()` → **1 次** `checkDetailed()`：清理触发 DRC 或仍未接通的 `(via, stub)` 对，成功项并入 `escVias` / `connectedGndVias` / `escSegs`。
4. **Pass D — 极少数顽固焊盘单点兜底（最多 2 个备选点/焊盘）**
   - 仅当 Pass C 后仍有未连通 GND 焊盘时，对剩余焊盘逐个最多尝试 2 个备选 `(via + stub)` 或 dogleg，最后仅在有新增/删除变动时执行 **1 次**收尾 `rebuildAllCopperRegions()`。
5. **通用轮询与等待压缩**
   - `runAutoRouteJob` 轮询间隔从 `600ms` 降至 `200ms`；
   - 精简 `setTimeout`（铺铜后 `500ms/400ms` 降至 `150ms`，保存后 `2000ms` 降至 `800ms` 并在 Python 侧保持既有 `.epcb2` 非空校验）；
   - `placeVerifiedVias`：合并 `stage1Vias` + `crystalFenceVias` + `stitchingViaCandidates` 的铜皮重建——`stage1Vias`（去耦/热/晶振回流地孔）与 `postRouteVias`（围栏+缝合孔）按优先级依次校验，减少多余重复 `rebuildAllCopperRegions()` 调用（从 3 次压至 1~2 次）。
   - **硬约束不变**：2L 仍严禁跑 `stage3_gnd_link`；Stage 1 差分原子调谐与 `primitiveLock: true` 不变；模块 5 独立新会话重开验证绝对不省。

---

### 模块 A2：原子子命令 CLI、跨版本 EDA 探测与跨端遥测

#### 1. 命令入口、跨目录可用性与向后兼容（对齐嘉立创官方 `easyeda-cli-skill` 体验）
- **核心逻辑与统一路径解析**：
  - 新增 `src/paths.py`，统一解析 `config/`、`rules/`、`knowledge_base/` 与 `src/bridge/scripts/*.js`（支持 `ZHIBU_HOME` 环境变量优先，其次按包安装根路径解析，**彻底消除对当前工作目录 CWD 的依赖**）；
  - `pyproject.toml` 注册全局命令行入口 `zhibu-layout = "src.cli:main"` 并通过 `[tool.setuptools.package-data]` 纳入 `src/bridge/scripts/*.js`，用户在 `pip install -e .` 后可于**任意外部 PCB 工程目录**直接执行 `zhibu-layout <subcommand>`；
- **100% 向后兼容 `run_agent.py`**：
  - 若 `sys.argv[1]` 属于 `{"doctor", "profile", "prepare", "validate-plan", "build"}`，路由至 `src.cli` 原子子命令；
  - 否则原样走既有 `run_closed_loop` 参数解析（100% 兼容 `python run_agent.py --project ... --model ...` 等全部历史命令、单测与验收文档）。

#### 2. 五个原子子命令契约

| 子命令 | 用法与核心参数 | 产出与退出码 |
| :--- | :--- | :--- |
| `doctor` | `zhibu-layout doctor [--json]`（等效 `python run_agent.py doctor`） | 探测 Python 环境、依赖、包资产根目录、默认 `engineering_profile.yaml` 路径、EDA 可执行文件（自动识别国内版 `lceda-pro` / 国际版 `easyeda-pro` 与版本）、`doctor` 桥接连通性与 `mode query`（`ONLINE`/`HALF_OFFLINE`/`OFFLINE`），打印人类可读摘要或纯 JSON。**退出码契约（工程决策）**：仅当缺少 Python 依赖、未找到 `lceda-pro`/`easyeda-pro`、版本 `< 4.1.70`，或 `connected: true` 且 `versionMatch: false` 时返回 `1`（阻塞）；若客户端版本合格但当前未开 GUI 窗口（`connected: false`，冷启动）或处于 `OFFLINE` 模式，返回 `0` 并在 `warnings` 中提示（因 `prepare`/`build` 会按需拉起无头会话处理本地 `.eprj3`） |
| `profile` | `zhibu-layout profile [--show] [--init <dest.yaml>] [--json]` | 支持在任意外部目录查看内置默认 `engineering_profile.yaml`（含 5 项核心工艺偏好摘要与文件路径），或 `--init <dest.yaml>` 拷贝一份可编辑副本到当前硬件工程目录供工程师定制，无需依赖 CWD 存在 `./config/` |
| `prepare` | `zhibu-layout prepare --project <.eprj3> [--profile <yaml>] --out-dir <dir> [--visible]` | 执行模块 1 + 模块 2，写出 `board_context.json`、`layout_constraints.json`、**`prepare_summary.md`**、**`prepare_summary.json`**（并在 `--out-dir` 记录所用工艺档案快照）。`prepare_summary.md` 控制在 ~3–6 KB 以内，直接列出：板子叠层/尺寸/安装孔、器件表（位号/封装/类别/是否锁边候选/关键引脚）、网表与差分对/晶振/电源轨、**需要工程师确认的 `L3_FALLBACK` 清单**、**全部 `P0/P1` 约束 ID 表**、当前工艺配置摘要以及下一步 `validate-plan` 精确命令 |
| `validate-plan` | `zhibu-layout validate-plan --context <ctx.json> --constraints <cst.json> --plan <plan.json> [--json]` | **< 0.2s** 离线确定性护栏校验：Pydantic 严格 Schema 校验（含 `extra="forbid"` 拦截任意 `x_mm`/`y_mm`）+ 全量语义护栏（新增校验 `ordered_chains`、`power_delivery_plan`、`crystal_protections` 中的位号与网络名是否存在，以及 `edge_locks` 同边 `order_along_edge` 冲突检查）。通过返回 `0` 并打印简短通过摘要；失败返回 `2` 并输出编号的逐条可修复报错（JSON 模式输出 `{ok, schema_errors, semantic_errors}`） |
| `build` | `zhibu-layout build --project <.eprj3> --context <ctx.json> --constraints <cst.json> --plan <plan.json> [--profile <yaml>] [--iteration 1] [--router builtin\|freerouting\|none] [--route-timeout 90] [--client <name>] [--provider <name>] [--model <name>] [--out-dir <dir>] [--benchmark-csv <csv>] [--fail-on-eval-fail] [--visible]` | 先自动执行一次 `validate-plan`（拦截未校验规划），再执行模块 4（确定性 Legalizer + 规则/布局写回 + 分层布线 + 差分等长 + 铺铜）+ 模块 5（**独立新会话重开原生 DRC/飞线/截图复验**）。写出 `output_project/`（可编辑 `.eprj3`）、`eval_report.json`、`eval_report.md`、`v2_engineering_trace.json`、`preview.png`，追加 `benchmark_summary.csv`（默认写入 `--out-dir/benchmark_summary.csv` 或显式指定的 CSV，避免污染外部工程），并在终端输出紧凑结果（含 `overall_pass`、`drc_error_count`、`unrouted_ratlines`、`diff_pair_max_skew_mm`、`preview_png`、`blocking_reasons`、`feedback_for_next_iter`）。默认返回 `0`（方便 Agent 正常读取结果进入下一轮自纠偏），传入 `--fail-on-eval-fail` 时若 `overall_pass=false` 返回 `3` |

#### 3. 跨版本 EDA CLI 自动探测（`src/bridge/lceda_cli.py`）
- 新增 `detect_eda_executable()`：
  1. 优先尊重环境变量 `LCEDA_PRO_BIN` 或 `EASYEDA_PRO_BIN`；
  2. 其次通过 `shutil.which` 依次查找 `lceda-pro`、`easyeda-pro`；
  3. 若均不在 `PATH` 中，按 OS 扫描官方默认安装路径（Windows：`C:/Program Files/lceda-pro/lceda-pro.exe`、`C:/Program Files/easyeda-pro/easyeda-pro.exe`、`%LOCALAPPDATA%/Programs/...`；macOS：`/Applications/JLCEDA Pro.app/...`、`/Applications/EasyEDA Pro.app/...`；Linux：`/opt/lceda-pro/...`、`/opt/easyeda-pro/...`）；
  4. `discover_allowed_project_roots()` 同时兼容 `Documents/LCEDA-Pro` 与 `Documents/EasyEDA-Pro`（已部分支持，确保默认回退路径与选中版本一致）。

#### 4. 跨客户端遥测与 Schema 升级（`src/schemas/eval_report.py` & `run_agent.py`）
- **修复既有 `power_routing_order` 优先级隐患（工程决策）**：现有 `LayoutPlan.power_routing_order` 默认值为 `"AFTER_SIGNALS"`，导致 `executor.py` 中的 `plan.power_routing_order or profile_order` 会静默覆盖 `engineering_profile.yaml` 中自定义的 `joint_with_class_rules`。本轮将 `LayoutPlan.power_routing_order` 改为 `Literal["AFTER_SIGNALS", "JOINT_WITH_CLASS_RULES"] | None = None`（默认 `None` = 严格继承 `--profile`；仅当规划器在纠偏迭代中显式填写时才覆盖单次迭代），同时 100% 向后兼容所有已填写该字段的历史 JSON，并运行 `python scripts/export_schemas.py` 同步更新 `docs/schemas/layout_plan.schema.json` 与 `docs/schemas/eval_report.schema.json`。
- `ProviderName` 扩展为：`Literal["google", "deepseek", "kimi", "openai", "glm", "anthropic", "qwen", "minimax", "other"]`（完全兼容既有 5 厂商）；
- `RunTelemetry` 新增带默认值的字段 `client: str = "cli"`（如 `codex`、`claude-code`、`antigravity`、`cursor`、`workbuddy`、`cline`、`gemini-cli`、`api-runner`），兼容旧数据反序列化；
- 运行 `python scripts/export_schemas.py` 同步刷新 `docs/schemas/*.schema.json`，确保 `test_exported_docs_schemas_match_pydantic_models` 100% 通过；
- `BENCHMARK_CSV_HEADERS` 增加 `client` 列；`_append_benchmark_csv` 在追加到**已有旧表头 CSV** 时能读取既有表头并在列数不一致时安全升级表头（补空字符串填充历史行的 `client` 列），绝不破坏既有 `runs/benchmark_summary.csv`！

---

### 模块 A3：通用多端 AI Agent Workflow 与 Skill 封装

#### 1. 目录布局（自包含 Skill + 单一事实来源 + 零文案漂移）

```text
AGENTS.md                                        # Codex / Antigravity / Gemini CLI / OpenCode / Copilot CLI / Windsurf 仓库入口
CLAUDE.md                                        # Claude Code 仓库入口（精简指向 canonical skill）
.agents/
  skills/
    zhibu-layout/                                # 自包含 Skill 目录（可直接拷入全局 ~/.agents/skills/zhibu-layout）
      SKILL.md                                   # 开放 Agent Skills 规范核心工作流（Canonical Source of Truth）
      references/
        plan-schema-guide.md                     # LayoutPlan 零坐标字段速查 + 1 份精简可运行示例 + 常见护栏报错修复表
        engineering-profile-guide.md             # 工艺参数确认清单（铜厚/温升/焊盘连接/信号电源顺序/晶振保护）
.claude/
  skills/
    zhibu-layout/                                # 与 .agents/skills/zhibu-layout/ 全目录字节一致（含 references/，可直接拷入 ~/.claude/skills/）
      SKILL.md
      references/
        plan-schema-guide.md
        engineering-profile-guide.md
.cursor/
  rules/
    zhibu-layout.mdc                             # Cursor 轻量引导规则（frontmatter + 指向 .agents/skills/zhibu-layout/SKILL.md）
```

> **设计决策（明确标注）**：
> - **双场景即插即用（对齐 `easyeda/easyeda-cli-skill` 生态体验）**：支持（1）克隆本仓库直接在工作区使用；（2）`pip install -e .` 后将 `.agents/skills/zhibu-layout` 或 `.claude/skills/zhibu-layout` 复制到个人全局 skills 目录（`~/.agents/skills/` 或 `~/.claude/skills/`），即可在**用户任意外部 `.eprj3` 硬件工程目录**直接唤起。`README.md` 同步提供“一句话让 AI Agent 自动安装与自检”指令，与官方 `easyeda-cli-skill` 体验保持一致。
> - **零漂移同步**：Windows 下 Git 默认关闭符号链接，因此 `.claude/skills/zhibu-layout/` 完整同步 `SKILL.md` 及 `references/` 并由单元测试校验全目录逐字节一致，同时 Skill 内部所有参考文档均使用相对本 Skill 目录的路径（`references/...`），CLI 优先调用 `zhibu-layout <subcommand>`（并在仓库内兼容 `python run_agent.py <subcommand>`）。
> - **触发发现优化（`writing-skills` 规范）**：`name: zhibu-layout`；`description` 以 `Use when...` 开头、第三人称、只写触发场景/症状（如 `.eprj3` PCB layout/routing、JLCEDA/EasyEDA Pro、DRC fixing），**绝不在 description 中剧透工作流步骤**，防止宿主 Agent 跳过阅读 `SKILL.md` 正文。

#### 2. `SKILL.md` 编排的六步标准 Workflow
1. **Step 0 — 环境自检**：运行 `zhibu-layout doctor`（仓库内可用 `python run_agent.py doctor`）确认 Python 环境、资产路径与 `lceda-pro` / `easyeda-pro`（V4.1.70+）可用，明确目标 `.eprj3` 路径。
2. **Step 1 — 工艺档案确认（门控）**：运行 `zhibu-layout profile --show` 查看当前默认工艺规范，向工程师简洁列出 5 项关键偏好（铜厚、温升 ΔT、焊盘连接策略、普通信号与电源布线顺序、晶振保护与过孔规格）确认是否沿用或调用 `zhibu-layout profile --init <custom.yaml>` 定制；仅当用户显式说明“按默认工艺全自动运行”时可跳过询问直接记录所用配置。
3. **Step 2 — 工程解析与知识溯源（`prepare`）**：执行 `prepare`，阅读紧凑的 `prepare_summary.md`（按需才读 `board_context.json` / `layout_constraints.json` 局部细节）；**强制向工程师显式汇报所有 `L3_FALLBACK` 风险项**（绝不编造芯片手册条款）。
4. **Step 3 — 零坐标高层规划 + 秒级护栏校验（`validate-plan`）**：宿主大模型按 `references/plan-schema-guide.md` 产出零坐标 `layout_plan.json`（分区岛、锁边朝向、单/双面策略、去耦配对、有序链、载流计划、晶振防护、全部 P0/P1 回应），运行 `validate-plan` 直至返回退出码 `0`（绝不猜测 `x_mm`/`y_mm` 坐标，绝不跳过 `validate-plan`）。
5. **Step 4 — 确定性施工与独立重开复验（`build`）**：传入正确的 `--client` / `--provider` / `--model` 运行 `build`；等待确定性施工 + 独立新会话原生 DRC/飞线复验完成。
6. **Step 5 — 多模态看图审阅与闭环自纠偏（最多 3 轮）**：
   - 宿主 Agent 读取 `eval_report.json`（及 `eval_report.md`）**并**若宿主支持多模态图像读取，必须亲自查看 `preview.png` 检查直观布局缺陷（接口朝向、拥挤、绕远、电源走廊遮挡）；
   - 若 `overall_pass=false` 或视觉存在明显工程问题：基于 `feedback_for_next_iter`、`drc_violations`、`unrouted_nets` 与视觉观察，修订 `layout_plan.json`（`iteration + 1`）→ 过 `validate-plan` → 重跑 `build`；
   - 严禁声称通过除非独立新会话 `eval_report.json` 中 `reopened_in_fresh_session=true` 且 `drc_error_count=0`、`unrouted_ratlines=0`。

#### 3. Skill 质量验证（TDD for Skills）
遵循 `writing-skills` 规范，对 `zhibu-layout` Skill 执行子代理 RED-GREEN-REFACTOR 压力/应用验证：
- **RED（无 Skill 基线）**：构造结合“赶时间 + 已有部分思路 + 用户催促直接改 PCB”的真实压力场景，观察无 Skill 时 Agent 是否会直接猜毫米坐标、跳过工艺确认或跳过独立重开 DRC 验证；
- **GREEN（带 Skill 实测）**：加载编写完成的 `SKILL.md` 重跑同一场景，确认 Agent 严格执行 `doctor → 工艺确认 → prepare → 零坐标 plan → validate-plan → build → preview 审图`；
- **REFACTOR**：针对暴露的借口补充明确反制条款与 Red Flags 清单并复测。

---

## 五、交付清单与验收标准

1. **单元测试全绿**：既有 29 项 + 新增单测（覆盖 `doctor`/`prepare`/`validate-plan`/`build` CLI、`detect_eda_executable`、`ProviderName` & `client` 遥测、CSV 表头安全升级、V2 语义校验、`.agents` vs `.claude` Skill 一致性 & frontmatter 合规检查）全部通过。
2. **Skill TDD 验证完成**：子代理 RED-GREEN 验证记录合规，无跳过护栏或猜坐标行为。
3. **3/3 真实 `.eprj3` 端到端实测验收（通过新原子 CLI `prepare → validate-plan → build` 全程跑通！）**：
   - **Case 1**（2L USB-C）：原生 `DRC = 0`、`未布通 = 0%`、USB 差分 `0.000 mm`、约束遵从率 `100%`、**`engine_latency_sec < 60s`**（较 173.9s 提速 ~3–4×）；
   - **Case 2**（2L STM32+晶振）：原生 `DRC = 0`、`未布通 = 0%`、约束遵从率 `100%`、**`engine_latency_sec < 60s`**（较 135.1s 提速 ~2.5–3×）；
   - **Case 3**（4L 双面混装）：原生 `DRC = 0`、`未布通 = 0%`、约束遵从率 `100%`、`engine_latency_sec < 60s`；
   - 无任何残留 `origin: "cli"` 会话或 `_zhibu_stage_*` 临时目录。
4. **文档与 Git 提交**：更新 `README.md`（补齐 Codex / Claude Code / Antigravity / Cursor / WorkBuddy / Cline 3 步上手指引）与 `docs/ACCEPTANCE.md`，将 `V2-M2a` 提交并推送至私有仓库 `origin/main`（绝不更改仓库可见性）。

---

## 六、留给实现阶段的细节（Left to Builder）
- `prepare_summary.md` 的具体 Markdown 排版与截断上限（如大板子器件数超过阈值时的分组摘要策略）；
- `stage3_gnd_escape_dropper` 批量同层冲突检测的具体阈值微调（以 3/3 实测 `DRC=0` 且速度达标为准）；
- `README.md` 与 `AGENTS.md` / `CLAUDE.md` / `.cursor/rules/zhibu-layout.mdc` 的精炼文案编排。
