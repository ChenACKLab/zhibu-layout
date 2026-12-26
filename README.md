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
│   ├── engine/                     # 模块 4：确定性 Legalizer、IPC 载流计算、写回、分层锁线路由、批量铺铜与丝印合法化
│   └── evaluator/                  # 模块 5：独立重开会话 100% 物理几何审计与《电气载流与 DFM 工程计算书》
└── tests/
    ├── unit/                       # 单元测试（72 项全绿）
    └── fixtures/                   # 6 个可运行真实工程（case_1~4 基准 + 2 个立创开源广场真实原理图 case_5/case_6）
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

# 运行全量单元测试（72 项）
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

# 4. 实时可视化实况画板 + 自动在嘉立创工程目录保存独立审查工程（--save-to-eda 默认开启，可用 --eda-project-name 自定义名称，不干扰现有用户窗口）
zhibu-layout build --project tests/fixtures/case_5_oshw_mp1584_buck/case_5_oshw_mp1584_buck.eprj3 --context runs/v2_m2c_oshw/case5/board_context.json --constraints runs/v2_m2c_oshw/case5/layout_constraints.json --plan examples/gemini_plans/case5_oshw_mp1584_plan.json --out-dir runs/demo_live --eda-project-name zhibu-case5-oshw-mp1584-buck --visible --keep-open --watch-delay-ms 450 --fail-on-eval-fail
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

## 五、目标验收表与 V2-M2c 全量 6 案例（含 2 个立创开源广场真实原理图）实测基准

详细量化目标、验收方法与各阶段实测状态请见：[**目标验收表（docs/ACCEPTANCE.md）**](docs/ACCEPTANCE.md)。

在 **V2-M2c** 里程碑中，围绕“更短画板时间、更高工程质量、真实开源广场复杂原理图验证、嘉立创桌面端实况可见画板”完成四大升级：
1. **Stage-1.5 锁定回流/扇出过孔 + 智能四层外层 `ULTRA_FAST` 提速**：在 Stage 2 布线前锁定全部 `DECOUPLING_GND` / `THERMAL_GND` / `CRYSTAL_GND_RETURN` / 多脚 IC `IC_GND_FANOUT` 过孔，彻底杜绝细间距 LQFP/SSOP 接地脚被包夹并把去耦电容接地过孔距离全面压入 **`≤ 1.93 mm`（全绿）**；4 层高密度板自动使用限定外层 `[1, 2]` 的 `ULTRA_FAST`（保护 `INNER_1=GND` / `INNER_2=POWER` 完整内电层，41 器件复杂板布线耗时从超时 >90s 降至 **`11.59s`**）；
2. **45° 倒角正交电源铜皮 + 丝印美学升级**：以正交岛+L 走廊+`0.32 mm` 45° 倒角替代斜拉凸包电源铜皮，排针引脚丝印全排统一朝向，自动为状态灯标注功能丝印（`PWR`/`TX`/`RX`/`USR`），密集板新增布线后实时螺旋避让兜底；
3. **立创开源广场真实工程实测扩展至 6/6 全量通过**：引入两个全新拓扑的真实立创开源广场专业版工程——**Case 5** 19 器件 2 层 3A 开关降压模块（`DC-DC降压模块_MP1584EN`, GPL 3.0）与 **Case 6** 41 器件 4 层双路电机驱动+5V 降压+3.3V 稳压模块（`TB6612电机驱动模块`, CC BY-NC-SA 3.0），同步增强解析器与功率计算对 `H*` 多脚排针、`U*` 端子/XH/TVS/MOS、`IN+`/`OUT+`/`VM` 电源网及显式开关节点 `SW`/电机相线的原生支持；
4. **嘉立创 EDA 实时可视化画板模式（`--visible --keep-open --watch-delay-ms`）**：支持在独立可视化嘉立创窗口中分 5 波次实时观看器件落位、过孔落孔、分层布线、正交电源铜皮浇注与丝印整理全过程，完成后保持窗口打开供工程师交互检查，同时不干扰既有用户窗口（`origin: "user"`）。

全部 **6 个真实 `.eprj3` 工程** 均通过 `zhibu-layout prepare → validate-plan → build --fail-on-eval-fail` 在 `lceda-pro 4.1.128` **独立新会话重开原生 `DRC=0`** 严格复验（`72/72` 单元测试全绿，全量无残留临时目录）：

| 工程案例 | 板层 / 规模 | 原生 DRC | 未布通率 | 差分等长差 | 总走线长 / 过孔 | 施工耗时（脚本） | 去耦地孔最大距 | 丝印实测（碰撞 / 倒置） | 关键物理 DFM 核验 | 约束遵从率 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- | :---: |
| **Case 1** `case_1_usb_uart_power`（USB-C + CH340C） | 2L / 14 器件 | **`0`** | **`0.0%`** | **`0.000 mm`** | `222.59 mm` / `35` | **`52.20s`** (`39.11s`) | **`1.93 mm`** ✅ | `20` 项（**`0` / `0`**） | 正交 `_ZP_PWR_VBUS` 铜皮、`PWR`/`TX` 灯标、`J2` 统一横排 | **`100.0%`** |
| **Case 2** `case_2_stm32_minsys`（STM32F103 + 16MHz 晶振） | 2L / 17 器件 | **`0`** | **`0.0%`** | `N/A` | `223.60 mm` / `66` | **`40.99s`** (`27.06s`) | **`1.39 mm`** ✅ | `24` 项（**`0` / `0`**） | 晶振距 `6.14 mm` / 底面跨线 **`0`** / 围栏 `11` 孔 / 4 颗 LQFP 腹地扇出孔 | **`100.0%`** |
| **Case 3** `case_3_multilayer_dual_side`（4L 双面混装） | 4L / 16 器件 | **`0`** | **`0.0%`** | `N/A` | **`154.94 mm`** / `24` | **`39.73s`** (`26.72s`) | **`1.39 mm`** ✅ | `21` 项（**`0` / `0`**） | 双面贴片 + 底层镜像丝印 + `INNER_2` 3V3 内电层 | **`100.0%`** |
| **Case 4** `case_4_typec_fuse_power`（Type-C + ESD + 2A PTC） | 2L / 15 器件 | **`0`** | **`0.0%`** | **`0.000 mm`** | `232.81 mm` / `40` | **`50.34s`** (`37.23s`) | **`1.39 mm`** ✅ | `22` 项（**`0` / `0`**） | `VBUS`/`VBUS_PROT` 2A **`DIRECT_CONNECT`** 正交双铜皮 | **`100.0%`** |
| **Case 5** `case_5_oshw_mp1584_buck`（立创开源 `MP1584EN` 3A 降压） | 2L / 19 器件 | **`0`** | **`0.0%`** | `N/A` | **`155.69 mm`** / `37` | **`31.43s`** (`16.71s`) | **`1.61 mm`** ✅ | `27` 项（**`0` / `0`**） | `IN+`/`SW`/`OUT+` 三路 3A **`DIRECT_CONNECT`** 铜皮 + 实时可视化实测 | **`100.0%`** |
| **Case 6** `case_6_oshw_tb6612_motor`（立创开源 `TB6612` 电机驱动+双稳压） | 4L / **41 器件** | **`0`** | **`0.0%`** | `N/A` | `1546.93 mm` / `106` | **`75.71s`** (`57.89s`) | **`1.39 mm`** ✅ | **`70`** 项（**`0` / `0`**） | `INNER_1=GND`/`INNER_2=5V` + 12 路电源/电机相线 100% 载流达标 + 8 边锁接口 | **`91.7%`** |

---

## 六、多模型兼容性与横评矩阵

本项目在 `config/models.yaml` 中统一抽象了 5 家厂商（**Google / DeepSeek / Kimi / OpenAI / GLM**），并在 `EvalReport` 遥测与 `benchmark_summary.csv` 中扩展支持 9 类模型提供商与跨客户端标识（`client`），同时支持客户端原生 Skill 模式与云端 API 模式（`--model <preset>`）。目前已完成 **Google Gemini** 在全部 **6 个真实工程（含 2 个立创开源广场项目）** 上的 `6/6 DRC=0` 物理级实测；配置 `.env` 对应 API Key 或切换 Codex / Claude Code / WorkBuddy 客户端即可一键追加跨厂商横评。

> **#嘉立创EDA AI生态热身赛**
