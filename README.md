# 智布 Layout（ZonePilot / `zhibu-layout`）

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 参赛赛道：嘉立创EDA「AI驱动硬件开发工具生态热身赛」—— **AI Agent 赛道（参考方向 3：Layout 工程师 AI 助手）**  
> 开源协议：MIT License

**智布 Layout（ZonePilot / `zhibu-layout`）** 是一套知识溯源与约束驱动、面向 **嘉立创EDA 专业版 / EasyEDA Pro CLI（`lceda-pro` / `easyeda-pro`）与 `.eprj3` 原生工程** 的通用多端 AI Agent 闭环 PCB 布局布线工作流（Standard Agent Skill + 原子 CLI），支持 **Codex、Claude Code、Antigravity、Cursor、WorkBuddy、Gemini CLI、Cline** 等主流 AI Agent 零额外 API Key 开箱即用，兼容**单面/双面贴片及 2 层/4 层/多层板**与**全在线（`ONLINE`）模式**。

---

## 一、解决什么工程痛点？

传统 AI 画板与纯飞线自动布局存在五大典型“外行翻车”问题：
1. **许愿式猜坐标**：让大模型直接输出器件毫米坐标，极易导致封装重叠、越出板框、撞安装孔、飞线死结。
2. **忽视器件手册与硬件约束**：去耦电容远离芯片电源脚、晶振远离 MCU、USB/排针朝向装反。
3. **单/双面与过孔缺乏工艺意识**：不区分单面贴片优先或双面高密度布局策略，导致过孔冗余、手焊困难或回流焊成本激增。
4. **编造芯片手册条款**：模型张口就来“手册第 5 页要求……”，缺乏可溯源出处与降级提醒。
5. **停留在假数据或静态图**：未真正写回可编辑的 `.eprj3` 工程，未在独立重开的 EDA 会话中接受原生 DRC 与飞线核验。

**智布 Layout（ZonePilot）的核心架构原则——“确定性与大模型解耦”**：
- **大模型只做高层硬件主程决策**：模块化分区岛、板边接口朝向锁定、单/双面贴片与低冗余过孔策略、去耦配对与电源/差分优先级；**通过 Schema 强约束严禁输出任何绝对坐标**。
- **确定性几何与 EDA 引擎负责精准施工**：基于板框/禁布区/安装孔/顶底层双面碰撞模型，将规划翻译为无重叠精确坐标，自动将去耦电容吸附到对应电源引脚最近可行位，并通过 `lceda-pro` 原生 API 写回 `.eprj3`、执行自动布线（内置异步路由 / Freerouting DSN-SES 双通道）与多层 GND 铺铜。
- **独立会话原生闭环复验**：每次施工后执行 `保存 → 关闭会话 → 独立新会话重开 → 读取原生 DRC、飞线、走线长度、过孔数与约束遵从率`，若未达标则把具体报错回传规划器自动迭代修正。

---

## 二、系统架构与数据契约

```mermaid
flowchart LR
    A["原生 .eprj3 工程<br/>(全在线模式兼容)"] --> M1["模块 1: 工程解析<br/>src/parser/"]
    M1 -->|"board_context.json"| M2["模块 2: 三级漏斗知识检索<br/>src/knowledge/<br/>L1 规则 / L2 手册&案例 / L3 显式降级"]
    M2 -->|"layout_constraints.json"| M3["模块 3: LLM 主程规划器<br/>src/planner/ + src/llm/<br/>(5 家模型一键切换, 禁绝对坐标)"]
    M3 -->|"layout_plan.json<br/>(支持 --plan-only 人在回路审阅)"| M4["模块 4: 确定性施工引擎<br/>src/engine/<br/>双面/多层 Legalizer + 写回 + 自动布线 + 铺铜"]
    M4 -->|"写回 .eprj3 并保存关闭"| M5["模块 5: 独立会话量化评估<br/>src/evaluator/<br/>重开会话读取原生 DRC / 飞线 / 遵从率"]
    M5 -->|"eval_report.json<br/>(未达标报错回传, 最多 --max-iters 轮)"| M3
    M5 --> OUT["验收报告 Markdown +<br/>benchmark_summary.csv +<br/>可编辑 .eprj3"]
```

四大核心数据契约（单一事实来源位于 `src/schemas/`，冻结 JSON Schema 导出在 `docs/schemas/`）：
1. [`board_context.schema.json`](docs/schemas/board_context.schema.json)：器件（含立创 `Cxxxx`/厂家/型号/封装尺寸/焊盘偏移）、网表、板框几何、安装孔、禁布区、物理叠层、设计规则与原理图坐标聚类。
2. [`layout_constraints.schema.json`](docs/schemas/layout_constraints.schema.json)：带 `source_level`（`L1_LOCAL` / `L2_DATASHEET` / `L2_OSHW` / `L3_FALLBACK`）与 `citation` 的《布局约束清单》及 L3 人工复核清单。
3. [`layout_plan.schema.json`](docs/schemas/layout_plan.schema.json)：严格禁止绝对坐标的高层布局规划（支持单面优先与双面/多层板配置、锁边朝向、去耦吸附配对、紧耦合组、布线优先级与 P0/P1 约束逐条回应）。
4. [`eval_report.schema.json`](docs/schemas/eval_report.schema.json)：独立会话取证、DRC/飞线/总走线长/过孔/差分等长差/顶底层占比/约束遵从率、具体报错清单及模型 Token/耗时遥测。

---

## 三、目录结构

```text
zhibu-layout/
├── README.md                       # 项目说明、多端 AI Agent 3 步接入与赛事合规入口
├── AGENTS.md                       # Codex / Antigravity / Gemini CLI / WorkBuddy / OpenCode 仓库入口
├── CLAUDE.md                       # Claude Code 仓库入口
├── .agents/skills/zhibu-layout/    # 标准开放 Agent Skill 包（SKILL.md + references/，单一事实来源）
├── .claude/skills/zhibu-layout/    # Claude Code 镜像 Skill 包（与 .agents 逐字节同步，pytest 防漂移）
├── .cursor/rules/zhibu-layout.mdc  # Cursor 轻量引导规则
├── LICENSE                         # MIT License
├── pyproject.toml                  # Python 3.11+ 依赖、zhibu-layout 全局命令与包数据配置
├── .env.example                    # 5 家模型厂商 API Key 模板（无头/CI API 模式可选）
├── run_agent.py                    # 统一 CLI 入口（支持原子子命令 + 兼容旧闭环参数）
├── config/
│   ├── engineering_profile.yaml    # 工程师自定义工艺配置（铜厚/温升/焊盘连接/信号电源顺序/晶振保护/过孔与丝印规范）
│   └── models.yaml                 # Google / DeepSeek / Kimi / OpenAI / GLM 统一配置
├── docs/
│   ├── ACCEPTANCE.md               # 赛事《目标验收表》
│   └── schemas/                    # 4 份核心契约 JSON Schema
├── examples/
│   └── gemini_plans/               # Google Gemini 主程规划示例（零坐标高层 layout_plan.json）
├── rules/                          # L1 通用硬件布局规范库
├── knowledge_base/                 # L2 本地 Datasheet (MD/PDF) 片段与开源参考案例索引
├── src/
│   ├── cli.py                      # 原子子命令 CLI（doctor / profile / prepare / validate-plan / build）
│   ├── paths.py                    # 跨工作目录（CWD 无关）资产路径解析器
│   ├── benchmark_csv.py            # 跨客户端横评 CSV 追加与旧表头无损升级
│   ├── schemas/                    # Pydantic v2 核心数据契约
│   ├── bridge/                     # lceda-pro / easyeda-pro 自动探测、安全 staging 与 JS 探针脚本
│   ├── parser/                     # 模块 1：工程解析
│   ├── knowledge/                  # 模块 2：三级漏斗知识检索
│   ├── llm/                        # 5 家大模型统一适配器
│   ├── planner/                    # 模块 3：LLM 主程规划器与全量 V2 语义护栏
│   ├── engine/                     # 模块 4：确定性 Legalizer、IPC 载流计算、写回、分层锁线路由与批量铺铜
│   └── evaluator/                  # 模块 5：独立重开会话量化评估
└── tests/
    ├── unit/                       # 单元测试（51 项全绿）
    └── fixtures/                   # 3 个可运行基准测试工程（case_1 / case_2 / case_3）
```

---

## 四、环境要求与快速开始

### 1. 前置环境
- **嘉立创EDA 专业版桌面客户端 V4.1.70+**（本机实测版本：`JLCEDA Pro 4.1.128.eafc08c8`，保持**全在线 `ONLINE` 模式**即可正常使用 CLI 与立创元件库）
- **Python 3.11+**（推荐 Python 3.13）
- （可选）**Java 17+ 与 Freerouting JAR**（用于外置 DSN/SES 路由对比通道）

### 2. 安装依赖
```powershell
# 建议创建独立虚拟环境（Windows 若遇到 Microsoft Store python 别名冲突，请指定真实 python.exe 路径）
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 复制并填写至少 1 家模型厂商的 API Key
Copy-Item .env.example .env
```

### 3. 给市面上大多数 AI Agent 使用（3 步接入，免额外 API Key）

本仓库同时支持 **① 克隆仓库直接打开工作区使用** 和 **② 全局安装 `zhibu-layout` + 导入 Skill 后在任意外部 `.eprj3` 硬件工程目录直接唤起**（对齐嘉立创官方 `easyeda-cli-skill` 体验）：

| AI Agent 客户端 | 仓库内自动发现文件 | 全局个人 Skill 导入目录（支持外部任意 PCB 目录） |
| :--- | :--- | :--- |
| **Codex / Antigravity / Gemini CLI / OpenCode** | `AGENTS.md` + `.agents/skills/zhibu-layout/SKILL.md` | 复制 `.agents/skills/zhibu-layout` 到 `~/.agents/skills/zhibu-layout` |
| **Claude Code** | `CLAUDE.md` + `.claude/skills/zhibu-layout/SKILL.md` | 复制 `.claude/skills/zhibu-layout` 到 `~/.claude/skills/zhibu-layout` |
| **Cursor** | `.cursor/rules/zhibu-layout.mdc` + `.agents/skills/zhibu-layout/` | 同上，或在规则中引用 `SKILL.md` |
| **WorkBuddy / Cline / Windsurf 等** | `AGENTS.md` + `.agents/skills/zhibu-layout/SKILL.md` | 导入 `SKILL.md` 与 `references/` 目录，终端直接执行 `zhibu-layout` |

> **一句话让你的 AI Agent 自动完成安装与自检（对标官方 `easyeda-cli-skill` 用法）**：
>
> “请在本机克隆或进入 `zhibu-layout` 仓库，执行 `pip install -e ".[dev]"`，把 `.agents/skills/zhibu-layout` 复制到 `~/.agents/skills/zhibu-layout`（如用 Claude Code 同时复制到 `~/.claude/skills/zhibu-layout`），然后运行 `zhibu-layout doctor` 汇报 Python 环境与 `lceda-pro`/`easyeda-pro` 检测结果。”

安装后，直接用自然语言让任意 Agent 操作你的 `.eprj3` 工程，例如：
- “用 `zhibu-layout` 给 `D:/my_pcb/board.eprj3` 做布局布线并验证独立会话原生 DRC=0。”

### 4. 检查 CLI 与运行单元测试
```powershell
# 一键自检 Python 依赖、包资产路径与 lceda-pro / easyeda-pro 版本
zhibu-layout doctor

# 查看默认硬件工艺档案（或在外部工程目录初始化可编辑副本）
zhibu-layout profile --show
zhibu-layout profile --init ./engineering_profile.yaml

# 运行全量单元测试（51 项）
pytest -v
```

### 5. 原子 CLI 复现命令（客户端原生 Workflow 推荐）
```powershell
# 1. 解析 .eprj3 + 三级漏斗知识检索 -> 生成紧凑 prepare_summary.md（含 L3_FALLBACK 提醒）
zhibu-layout prepare --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --out-dir runs/demo_case1

# 2. <0.2s 离线强 Schema 与语义护栏校验（拦截任何 x_mm/y_mm 坐标与虚构位号）
zhibu-layout validate-plan --context runs/demo_case1/board_context.json --constraints runs/demo_case1/layout_constraints.json --plan examples/gemini_plans/case1_gemini_plan.json

# 3. 确定性施工 + 独立新会话重开原生 DRC/飞线/preview.png 复验 + 追加跨客户端横评 CSV
zhibu-layout build --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --context runs/demo_case1/board_context.json --constraints runs/demo_case1/layout_constraints.json --plan examples/gemini_plans/case1_gemini_plan.json --client antigravity --provider google --model gemini-agent --out-dir runs/demo_case1/iter_1
```

### 6. 兼容旧版单命令闭环与云端 API 模式（适合无头 / CI）
```powershell
# 方式 A：宿主 AI Agent（如 Google Gemini）直接产出零坐标高层规划并执行真闭环（免额外 API Key）
python run_agent.py --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --planner-mode agent-plan --plan-file examples/gemini_plans/case1_gemini_plan.json --agent-provider google --agent-model gemini-agent --max-iters 1
python run_agent.py --project tests/fixtures/case_2_stm32_minsys/case_2_stm32_minsys.eprj3 --planner-mode agent-plan --plan-file examples/gemini_plans/case2_gemini_plan.json --agent-provider google --agent-model gemini-agent --max-iters 1
python run_agent.py --project tests/fixtures/case_3_multilayer_dual_side/case_3_multilayer_dual_side.eprj3 --planner-mode agent-plan --plan-file examples/gemini_plans/case3_gemini_plan.json --agent-provider google --agent-model gemini-agent --max-iters 1

# 方式 B：通过 .env API Key 调用 5 家云端模型并开启最多 3 轮自动纠偏闭环（一键切换厂商）
python run_agent.py --project tests/fixtures/case_2_stm32_minsys/case_2_stm32_minsys.eprj3 --model gemini-flash --max-iters 3
python run_agent.py --project tests/fixtures/case_2_stm32_minsys/case_2_stm32_minsys.eprj3 --model deepseek-chat --max-iters 3
python run_agent.py --project tests/fixtures/case_3_multilayer_dual_side/case_3_multilayer_dual_side.eprj3 --model kimi-k2 --max-iters 3

# 方式 C：无 LLM 规则基线对照模式（可用于消融对比）
python run_agent.py --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --planner-mode rule-baseline --max-iters 2

# 人在回路审阅模式（仅产出 layout_plan.json，经人工确认后再执行施工）
python run_agent.py --project tests/fixtures/case_3_multilayer_dual_side/case_3_multilayer_dual_side.eprj3 --planner-mode rule-baseline --plan-only
```

---

## 五、目标验收表与 V2-M2a 通用 Agent Workflow + 提速 3/3 原生 DRC=0 实测基准

详细量化目标、验收方法与各阶段实测状态请见：[**目标验收表（docs/ACCEPTANCE.md）**](docs/ACCEPTANCE.md)。

在 **V2-M2a** 里程碑中，基于 V2-M1 硬件工程级核心（工程师可配 [`config/engineering_profile.yaml`](config/engineering_profile.yaml)、IPC-2152 + 焊盘几何联立电源载流计算器、Stage 1 高速差分/晶振锁线与 45° 蛇形等长调谐、Stage 2 `AFTER_SIGNALS`、Stage 3 晶振防护与主动地孔），进一步完成了 **批量铜皮重建与统一过孔校验提速**、**跨目录原子子命令 CLI（`doctor`/`profile`/`prepare`/`validate-plan`/`build`）** 以及 **面向主流 AI Agent 的标准 Skill 工作流封装**。

全部 3 个真实 `.eprj3` 基准工程均通过新原子 CLI `prepare → validate-plan → build --fail-on-eval-fail` 在 `lceda-pro 4.1.128` **独立新会话重开原生 DRC=0** 严格复验，单板施工耗时大幅压低（Case 1 提速 **2.68×**、Case 2 提速 **1.76×** 且总走线再缩短至 **219.16 mm / 较 V1 -40.1%**）：

| 基准工程 | 板层 / 贴片模式 | 原生 DRC | 未布通率 | USB 差分等长差 | V1 → **V2-M2a 总走线长** | V2-M1 → **V2-M2a 施工耗时** | 过孔（含主动/缝合孔） | 约束遵从率 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Case 1** `case_1_usb_uart_power`（USB-C + CH340C + AMS1117） | 2L / 单面贴片 | **`0`** | **`0.0%`** | **`0.000 mm`** | `342.81` → **`220.96 mm` (-35.5%)** | `173.9s` → **`64.95s` (2.68×)** | `34`（含 `3` 去耦 + `14` 缝合） | **`100.0%`** |
| **Case 2** `case_2_stm32_minsys`（STM32F103 + 16MHz 晶振 + ME6211） | 2L / 单面贴片 | **`0`** | **`0.0%`** | `N/A` | `365.90` → **`219.16 mm` (-40.1%)** | `135.1s` → **`76.80s` (1.76×)** | `59`（含 `6` 围栏 + `3` 晶振 + `4` 腹地 + `31` 缝合） | **`100.0%`** |
| **Case 3** `case_3_multilayer_dual_side`（ME6211 + LM358 + NE555P DIP-8） | 4L / **双面混装** | **`0`** | **`0.0%`** | `N/A` | `244.80` → **`231.34 mm` (-5.5%)** | `58.7s` → **`50.32s` (<60s)** | `19`（含 `2` 去耦 + `15` 缝合） | **`100.0%`** |

---

## 六、多模型兼容性与横评矩阵

本项目在 `config/models.yaml` 中统一抽象了 5 家厂商（**Google / DeepSeek / Kimi / OpenAI / GLM**），并同时支持宿主 Agent 模式（`--planner-mode agent-plan`）与云端 API 模式（`--model <preset>`）。每次运行均自动记录模型名、厂商、Prompt/Completion Token、耗时、DRC 错误数、未布通率、总走线长度、过孔数与约束遵从率，并汇总至 `runs/benchmark_summary.csv`。目前已完成 **Google Gemini** 在全部 3 个基准工程上的 `3/3 DRC=0` 实测；配置 `.env` 对应 API Key 后即可一键追加 DeepSeek / Kimi / OpenAI / GLM 跨厂商横评。

> **#嘉立创EDA AI生态热身赛**
