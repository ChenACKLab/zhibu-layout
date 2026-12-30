# 智布 Layout（ZonePilot / zhibu-layout）项目目标验收表（Target Acceptance Table）

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 赛道：AI Agent 赛道（活动周期：`2026-12-03` – `2027-02-12`）  
> 架构定位：与官方 **`easyeda-cli` Skill** 互补协同的 **7 命令确定性硬件外骨骼**（`rules` / `place` / `route-pair` / `route-native` / `pour-stitch` / `silkscreen` / `audit`），兼容 `cloud:<uuid>`、`active`、`.epro2` 与本地 `.eprj3`。  
> 说明：本表随真实开发里程碑持续更新，每一项“已通过”状态均对应可复现命令与真实日志/产物证据，严禁提前勾选或填写未经实测的数据。

---

## 一、V1 核心功能与量化验收指标

| 编号 | 所属模块 / 场景 | 输入 / 触发指令 | 预期量化结果（客观验收标准） | 实际表现与证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **ACC-01** | **数据契约与安全边界**<br>（Schema & 多模型配置） | `pytest tests/unit/test_schemas_and_config.py` | 1. 4 份核心契约 Schema 校验通过且与 `docs/schemas/*.schema.json` 一致；<br>2. `LayoutPlan` 传入任何 `x_mm`/`y_mm` 绝对坐标字段时**100% 拒绝报错**；<br>3. `LayoutConstraints` 中 `L3_FALLBACK` 缺少 `fallback_reason` 时**100% 拒绝**；<br>4. 5 家模型厂商配置完整加载且支持单/双面及多层板字段。 | `pytest tests/unit/test_schemas_and_config.py` 实测 `7 passed in 0.32s`；4 份 Schema 同步导出至 `docs/schemas/`，绝对坐标与缺失 L3 原因均被 Pydantic `extra="forbid"` / 校验器拦截。 | ✅ 已通过（Step 1） |
| **ACC-02** | **模块 1：原生工程解析**<br>（在线模式 `.eprj3` 解析） | `python -m src.parser --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --out runs/case1_board_context.json` | 1. 在 `ONLINE` 模式下通过 `lceda-pro` CLI 打开真实 `.eprj3` 并解析；<br>2. 成功输出符合 `BoardContext` Schema 的 JSON，器件数/立创编号 `Cxxxx`/焊盘网络/板框尺寸/物理叠层与 EDA 内完全一致；<br>3. 坐标精确完成 `mil -> mm` 换算且清理 CLI 自建会话无窗口残留。 | 实测通过：`pytest` 12/12 通过；在线模式运行 `python -m src.parser` 成功解析真实 `case_1_usb_uart_power.eprj3`（2L、46.0×34.0 mm、14 颗真实立创器件含 `Cxxxx`、11 条网表、1 组 USB 差分对、4 颗 M3 安装孔、4 个原理图聚类），无残留 CLI 会话。 | ✅ 已通过（Step 2） |
| **ACC-03** | **模块 2：三级漏斗知识检索**<br>（可溯源约束 & 零幻觉降级） | `python -m src.knowledge --context runs/case1_board_context.json --out runs/case1_constraints.json` | 1. 100% 约束均附带合法 `source_level` 与非空 `citation`；<br>2. 命中 L1 通用规则与本地 L2 Datasheet 片段（精确到章节/页码）；<br>3. 对无 L1/L2 命中的关键芯片**必须生成显式 `L3_FALLBACK` 与 `fallback_notices`**，人工复核标记为 `true`，零幻觉条款。 | 实测通过：`pytest` 15/15 通过（覆盖 L1、L2 Markdown、L2 真实 PDF 页码抽取、L2 OSHW、4 层板自适应双面策略与未知芯片 `U99` 强制 L3 降级）；在 Case 1 实测产出 12 条可溯源约束（L1=8, L2_DS=3, L2_OSHW=1）。 | ✅ 已通过（Step 3） |
| **ACC-04** | **模块 3：LLM 主程规划器**<br>（高层决策 & 禁绝对坐标） | `python run_agent.py --project <case.eprj3> --planner-mode agent-plan --plan-file examples/gemini_plans/<case>_gemini_plan.json --agent-provider google --agent-model gemini-agent` 或 `--model <preset>` | 1. 输出严格通过 `LayoutPlan` 校验，不包含绝对坐标；<br>2. 0 个虚构位号/网络名（100% 校验存在于 `board_context.json`）；<br>3. 100% 显式回应全部 `P0`/`P1` 约束；<br>4. 正确支持单面优先及双面/多层板配置，记录 Token 与耗时。 | 实测通过：`pytest` 25/25 通过（覆盖非法绝对坐标拦截、虚构位号 `U404`/`U999` 拦截与重试修复、2 层板误配 `INNER_1` 拦截、5 厂商配置加载与 `examples/gemini_plans/*.json` 强 Schema 校验）；**Google Gemini** 主程规划已直接驱动全部 3 个真实 `.eprj3` 基准工程达成 100% 约束遵从与原生 `DRC=0`。 | ✅ 已通过（Google Gemini 实测） |
| **ACC-05** | **模块 4：确定性合法化施工**<br>（双面/多层 Legalizer + 写回 + 差分等长调谐 + 铺铜） | `python -m src.engine --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --context runs/case1_board_context.json --plan examples/gemini_plans/case1_gemini_plan.json --out-dir runs/case1_routed_eprj3` | 1. 器件碰撞重叠数 = **0**，越出板框数 = **0**，侵犯安装孔/禁布区数 = **0**（支持 TOP/BOTTOM 双面独立占位 + THT 跨面占位）；<br>2. 锁边接插件朝向 100% 符合 `edge_locks`；去耦电容吸附距离满足阈值；<br>3. 成功通过 `PCB_PrimitiveComponent.modify` 写回真实 `.eprj3`，自动布线（2L `ULTRA_FAST` / 4+L `FASTER`）+ 事务式 45° 蛇形差分等长调谐（自动回滚违例方案）+ 多层 GND 铺铜。 | 实测通过：全部 3 案例均达成 0 重叠 / 0 越框 / 0 安装孔侵犯；Case 1 新增事务式 45° 蛇形差分等长调谐将 USB 差分等长差从 `4.502 mm` 压缩至 **`0.000 mm`** 且零间距违例，独立重开会话复验 **全部 3 案例原生 DRC 归零**。 | ✅ 已通过（Step 5 + 差分等长增强） |
| **ACC-06** | **模块 5：原生独立会话复验**<br>（保存关闭 → 重开 → 量化评估） | `python -m src.evaluator --project <out.eprj3> --context ... --constraints ... --plan ... --out eval_report.json` | 1. 执行保存并 `--destroy` 原会话，随后**独立新开会话**读取 `PCB_Drc.checkDetailed()`、`getRatlines()`、`getNetLength()` 与 `PCB_PrimitiveVia.getAll()`；<br>2. 产出符合 `EvalReport` Schema 的 JSON 与 Markdown 报告（含 `reopened_in_fresh_session=true`、实测去耦距离、朝向校验与渲染截图）。 | 实测通过：`pytest` 25/25 通过；在全部 3 个案例上均以独立新会话重开验证（`reopened_in_fresh_session=True`），自动产出 `eval_report.json`、`eval_report.md` 与 `preview.png` 真实渲染图，无残留 CLI 会话与临时目录。 | ✅ 已通过（Step 6） |
| **ACC-07** | **端到端闭环迭代与 3 测试案例**<br>（Google Gemini 主程规划 × 3/3 原生 DRC=0） | `python run_agent.py --project tests/fixtures/<case>/<case>.eprj3 --planner-mode agent-plan --plan-file examples/gemini_plans/<case>_gemini_plan.json --agent-provider google --agent-model gemini-agent --max-iters 1` | 1. 在 **3 个不同拓扑/层数的可运行测试工程**（Case 1 基础差分板、Case 2 晶振板、Case 3 双面 4 层板）上全流程跑通；<br>2. 满足 **DRC 错误数 = 0**、**未布通率 = 0%**、**P0 约束遵从率 ≥ 95%**；<br>3. 支持 `--plan-only` 人在回路审阅门控与 `--max-iters` 闭环纠偏。 | **全部 3/3 案例首轮达成 ✅ PASS（原生 DRC=0）**：<br>• **Case 1 (2L USB-C+CH340C)**：**✅ PASS** — 原生 **DRC=`0`**、未布通=`0%`、USB 差分等长差=**`0.000 mm`**、约束遵从率=`100.0%`、平均去耦距 `2.642 mm`、`342.81 mm` / 18 过孔；<br>• **Case 2 (2L STM32+16MHz 晶振)**：**✅ PASS** — 原生 **DRC=`0`**、未布通=`0%`、约束遵从率=`100.0%`、平均去耦距 `2.402 mm`、`365.90 mm`（较规则基线缩短 20.3%）/ 24 过孔（含 `Y1` `L3_FALLBACK`）；<br>• **Case 3 (4L 双面贴片 THT+SMD)**：**✅ PASS** — 原生 **DRC=`0`**、未布通=`0%`、约束遵从率=`100.0%`、平均去耦距 `1.648 mm`、`244.80 mm` / **仅 3 过孔**、主面 SMD 占比 `61.5%`（8 TOP + 5 BOTTOM + 3 THT，含 `NE555P` `L3_FALLBACK`）；<br>• `--plan-only` 人在回路门控实测通过。 | ✅ 已通过（3/3 原生 DRC=0） |
| **ACC-08** | **多模型厂商兼容横评**<br>（赛事兼容性加分项） | 同一版本、同一测试案例依次执行 `--planner-mode agent-plan --agent-provider google` 或 `--model gemini-flash / deepseek-chat / kimi-k2 / openai-gpt4o / glm-4-plus` | 1. 统一适配层支持 5 家厂商一键切换无代码改动；<br>2. 自动输出含模型名、厂商、Token、耗时、DRC、走线长、过孔数、遵从率的 `benchmark_summary.csv`；<br>3. 至少实测通过 ≥ 1~2 家（目标 3~5 家）真实厂商并留存运行日志。 | 已完成 **第 1 家厂商 Google (`google/gemini-agent`)** 全部 3 个真实 `.eprj3` 案例 3/3 `DRC=0` 全量实测并写入 `runs/benchmark_summary.csv`；其余 4 家厂商（DeepSeek / Kimi / OpenAI / GLM）统一适配层已通过单元测试，填入 `.env` API Key 后即可一键补录跨厂商横评。 | 🚧 Google 3/3 已实测通过 / 其余 4 厂商待填 Key 横评 |

---

## 二、可运行测试案例索引（已扩展至 6 个真实 `.eprj3` 工程，含 2 个立创开源广场真实原理图）

| 案例编号 | 目录路径 | 板层与规模 | 重点验证能力 | 实测结果（V2-M2c 独立新会话） |
| :--- | :--- | :--- | :--- | :--- |
| **Case 1** | `tests/fixtures/case_1_usb_uart_power/` | 2 层板 / 14 器件 | USB-C + CH340C + AMS1117-3.3 + USB 差分对：Stage-1 锁死 USB 差分（`0.000 mm` 等长）、45° 倒角正交 `_ZP_PWR_VBUS` 局域铺铜、Stage-1.5 锁定去耦地孔与 `PWR`/`TX` 灯标丝印 | ✅ **PASS**（**DRC=0**, 未布通 0%, 差分差 `0.000 mm`, `222.59 mm`, **`52.20s`** [脚本 `39.11s`], 丝印 `20` 项 0/0, 去耦地孔最大 **`1.93 mm`**, 遵从率 100%） |
| **Case 2** | `tests/fixtures/case_2_stm32_minsys/` | 2 层板 / 17 器件 | STM32F103C8T6 最小系统：16MHz 晶振保护 + 4 颗 LQFP-48 `IC_GND_FANOUT` 锁定腹地扇出孔 + 正交 `_ZP_PWR_VIN` 铜皮 + `J2` 统一横排脚位丝印 | ✅ **PASS**（**DRC=0**, 未布通 0%, `223.60 mm`, **`40.99s`** [脚本 `27.06s`, 提速 40%], 晶振距 `6.14 mm` / 底部跨线 **`0`** / 围栏 `11` 孔, 去耦地孔最大 **`1.39 mm`**, 丝印 `24` 项 0/0, 遵从率 100%） |
| **Case 3** | `tests/fixtures/case_3_multilayer_dual_side/` | 4 层板 / 16 器件（双面混装） | ME6211 + LM358 + NE555P DIP-8：双面合法化、THT 跨面避让、`INNER_2` 3V3 内电层、底层镜像丝印、Stage-1.5 锁定过孔使总走线缩短 43% | ✅ **PASS**（**DRC=0**, 未布通 0%, **`154.94 mm`**, **`39.73s`** [脚本 `26.72s`], 24 过孔, 去耦地孔最大 **`1.39 mm`**, 丝印 `21` 项 0/0, 遵从率 100%） |
| **Case 4** | `tests/fixtures/case_4_typec_fuse_power/` | 2 层板 / 15 器件（高电流防护链） | Type-C + `USBLC6-2SC6` ESD + 1206 2A PTC 保险丝 + AMS1117 + CH340C：有序防护链、≥2A `DIRECT_CONNECT` 双正交局域电源铜皮、过 ESD `0.000 mm` 差分调谐 | ✅ **PASS**（**DRC=0**, 未布通 0%, 差分差 **`0.000 mm`**, `232.81 mm`, **`50.34s`** [脚本 `37.23s`], 去耦地孔最大 **`1.39 mm`**, 丝印 `22` 项 0/0, 遵从率 100%） |
| **Case 5** | `tests/fixtures/case_5_oshw_mp1584_buck/` | 2 层板 / 19 器件（**立创开源广场真实原理图**, GPL 3.0） | 复现 `oshwhub.com/264xry/dc-dc-jiang-ya-mo-kuai-_mp1584en`：`MP1584EN` 3A 开关降压（西入东出线性功率流、`IN+`/`SW`/`OUT+` 三路 3A `DIRECT_CONNECT` 正交铜皮、SOIC-8EP 散热过孔、敏感 `FB/COMP` 隔离、实时可视化 `--visible --keep-open` 演示） | ✅ **PASS**（**DRC=0**, 未布通 0%, **`155.69 mm`**, **`31.43s`** [脚本 **`16.71s`**], 去耦地孔最大 **`1.61 mm`**, 丝印 `27` 项 0/0, 3 路 3A 铜皮全过, 遵从率 100%） |
| **Case 6** | `tests/fixtures/case_6_oshw_tb6612_motor/` | 4 层板 / **41 器件**（**立创开源广场真实原理图**, CC BY-NC-SA 3.0） | 复现 `oshwhub.com/winsen1/tb6612-motor-drive-module-with-5`：`TB6612FNG` 双 H 桥 + `RT8289GSP` 12V→5V 3A 降压 + `RT9013` 3.3V LDO + PMOS 防反接 + PTC/TVS + 8 边锁接口（`INNER_1=GND`/`INNER_2=5V` + 4L 外层 `[1, 2]` `ULTRA_FAST` + EP 散热孔双层隔离窗） | ✅ **PASS**（**DRC=0**, 未布通 0%, `1546.93 mm`, **`75.71s`** [脚本 `57.89s`, Stage-2 仅 `11.59s`], 去耦地孔最大 **`1.39 mm`**, **`70`** 项丝印 **0/0**, 12 路电源/电机相线 100% 载流达标, 遵从率 91.7%） |

---

## 三、里程碑验收变更记录

- **2026-12-24（架构冻结 & Step 1）**：完成本机 `lceda-pro 4.1.128` 实测、赛事规则核查与多面板/全在线架构冻结；建立工程骨架、4 份核心契约 Pydantic 模型与 5 家模型配置模板。
- **2026-12-24（Step 2）**：完成 `src/bridge/`（自动安全 stage + `mil↔mm` 换算）与 `src/parser/`（模块 1 工程解析），依托嘉立创全在线立创库构建 `case_1_usb_uart_power.eprj3` 并通过端到端真实解析验收（`ACC-02` 通过）。
- **2026-12-24（Step 3）**：完成 `rules/common_rules.yaml`、`knowledge_base/`（Markdown/PDF Datasheet 摘录与 OSHW 索引）与 `src/knowledge/` 三级漏斗检索引擎，支持 L1/L2/L3 可溯源与强制人工复核降级（`ACC-03` 通过）。
- **2026-12-24（Step 4）**：完成 `src/llm/`（Google/DeepSeek/Kimi/OpenAI/GLM 统一适配器 + 自动校验纠偏重试）与 `src/planner/`（防绝对坐标/防虚构位号/多面多层语义校验器 + 规则基线对照器），20/20 单元测试通过。
- **2026-12-24（Step 5）**：完成 `src/engine/`（双面/多层确定性 Legalizer + `PCB_PrimitiveComponent.modify` 事务组写回 + 连接器槽孔 `MULTI` 禁布区保护 + `ULTRA_FAST` 异步自动布线/Freerouting 双通道 + 多层 GND 铺铜），Case 1 实测 100% 布通且 Clearance/Physical/Connection/Netlist DRC 归零（`ACC-05` 通过）。
- **2026-12-24（Step 6）**：完成 `src/evaluator/`（独立全新会话重开原生 DRC/飞线/走线长/过孔/去耦距离/PNG 截图评估）与 `run_agent.py`（`--max-iters` 闭环自纠偏、`--plan-only` 人在回路门控、`--model` 多厂商一键切换与 `benchmark_summary.csv`）；在线构建 3 个真实 `.eprj3` 基准案例。
- **2026-12-24（Step 6.5 — 3/3 原生 DRC=0 与 Google Gemini 主程规划闭环验证）**：新增 `--planner-mode agent-plan` 支持宿主 AI Agent（如 Google Gemini）直接提供经强 Schema 与语义护栏校验的高层零坐标规划；在施工引擎中新增事务式 45° 蛇形差分等长调谐器（提交后实时原生 DRC 校验，出现任何间距违例自动 `undoLastCommandGroup` 回滚）。在全部 3 个真实 `.eprj3` 基准案例上以 **Google Gemini** 主程规划完成端到端闭环实测并独立重开会话复验：**3/3 全部达成原生 `DRC=0`、`未布通=0%`、`约束遵从率=100.0%`**（Case 1 USB 差分等长差 `0.000 mm`，Case 2 总走线较规则基线缩短 `20.3%`，Case 3 4 层双面仅 `3` 过孔）；单元测试增至 25/25 全部通过。
- **2026-12-24（V2-M1 — 硬件工程级重构：工艺档案、IPC+焊盘电源载流、高速先布锁线、晶振隔离与主动地孔）**：
  1. 新增工程师自定义工艺配置 [`config/engineering_profile.yaml`](../config/engineering_profile.yaml) 与 `src/schemas/engineering_profile.py`（铜厚、温升 ΔT、焊盘十字连接/直连/按电流自适应、信号与电源先后策略、螺帽禁布倍率、晶振保护与过孔规格全可配，不写死主观工艺偏好）；
  2. 新增 `src/engine/power_calc.py`：联立 IPC-2152/2221 载流公式与真实焊盘几何/邻脚间距约束，自动生成降序线宽阶梯（`widths`/`neck`）、高电流入口**局域高优先级电源铜皮**（`priority=1`，覆盖 Type-C/VIN → 滤波电容 → LDO）及 4 层 `INNER_2` 20H 缩进电源平面，并通过 `overwriteCurrentRuleConfiguration` + `overwriteNetRules` 写回原生规则；
  3. 升级 `src/engine/legalizer.py`：修复长条排针侧躺问题（Case 2 `J2` 100% 竖直锁边）、螺帽级安装孔避让、0.25mm 格点对齐、去耦电容 GND 朝外极性与晶振负载电容紧贴 `Y1` 引脚吸附、有序信号链与热源隔离；
  4. 新增 `src/engine/v2_geometry.py` 并重构 `apply_layout_and_route.js`：实现 **Stage 1 高速差分/晶振空板先行 + 原子 DRC/45° 蛇形等长门控并锁定 (`primitiveLock: true`) → Stage 2 默认先信号后电源（`AFTER_SIGNALS`）→ Stage 3 晶振顶层 `NO_POURS` + 底层 `NO_WIRES` + 晶振包地过孔围栏 + 去耦/晶振/热/MCU 腹地地孔 + 板周 `SUTURE` 缝合地孔 + Voronoi 最大空隙净距 GND 逃逸**；
  5. 全量复验结果：**29/29 单元测试通过**；3 个真实 `.eprj3` 工程在同一份最终代码下独立重开会话 **3/3 达成原生 `DRC=0`、`未布通=0%`、`约束遵从率=100.0%`**，总走线长度较 V1 分别缩短 **-37.3%**（Case 1 `214.98 mm`、`USB_DIFF = 0.000 mm`）、**-36.5%**（Case 2 `232.47 mm`）、**-6.1%**（Case 3 `229.97 mm`）。
- **2026-12-25（V2-M2a — 通用多端 AI Agent Workflow + 跨目录原子 CLI + 批量铜皮重建提速）**：
  1. 新增 `src/paths.py`（CWD 无关包资产解析）与双版本 EDA CLI 自动探测（`lceda-pro` / `easyeda-pro` + `>= 4.1.70` 版本校验），支持克隆仓库与任意外部 PCB 工程目录双场景即插即用；
  2. 扩展跨客户端遥测（`ProviderName` 新增 `anthropic`/`qwen`/`minimax`/`other`，`RunTelemetry` 与 `benchmark_summary.csv` 新增 `client` 列并支持旧表头无损升级）、修复 `LayoutPlan.power_routing_order` 默认 `None` 严格继承 `engineering_profile.yaml`、并补齐 V2 字段（`ordered_chains`/`power_delivery_plan`/`crystal_protections`/重复 `edge_locks`）语义护栏，同步导出全部 `docs/schemas/*.schema.json`；
  3. 新增 `zhibu-layout doctor | profile | prepare | validate-plan | build` 五个原子子命令（`src/cli.py` + `pyproject.toml` console script + `run_agent.py` 100% 向后兼容分发）；
  4. 封装并完成子代理 RED-GREEN 压力实测的通用多端 Skill 包（`.agents/skills/zhibu-layout/` + 逐字节同步的 `.claude/skills/zhibu-layout/` + `AGENTS.md` / `CLAUDE.md` / `.cursor/rules/zhibu-layout.mdc`），覆盖 Codex / Claude Code / Antigravity / Cursor / WorkBuddy / Gemini CLI / Cline；
  5. 全量复验结果：**51/51 单元测试通过**；3/3 `--fail-on-eval-fail` 原子 CLI 独立新会话原生 `DRC=0`（Case 1 `64.95s` [2.68×]、Case 2 `76.80s` [1.76×]、Case 3 `50.32s`）。
- **2026-12-25（V2-M2b — 硬件工程完整度：丝印合法化 + Case 4 高电流防护样板 + 模块 5 100% 物理几何审计与 DFM 计算书）**：
  1. **B1 确定性丝印合法化器**（`397c088`，`src/engine/silkscreen.py` + `apply_layout_and_route.js`）：统一 `0.9 mm / 0.15 mm` 丝印字体、严格 `0°/90°` 正向朝向、Shapely 障碍避让（含底层 Layer 4 镜像丝印与双排排针防跨列）+ 布线后实时过孔/焊盘防碰撞自动晋升备选位、以及 THT 排针脚位功能丝印；
  2. **B2 Case 4 高电流 Type-C + ESD/TVS + 1206 2A PTC 防护样板**（`8f842a6`，`tests/fixtures/case_4_typec_fuse_power/` + `examples/gemini_plans/case4_gemini_plan.json`）：调用立创真实在线元件库构建 `C2765186` + `C7519` (`USBLC6-2SC6`) + `C883135` (`BSMD1206-200-12V`) + `AMS1117-3.3` + `CH340C` + `J3`/`J2` 双排针工程，并修复 `board_parser.py` 保护器件分类优先级；
  3. **B3 模块 5 100% 物理几何审计与《电气载流与 DFM 工程计算书》**（`b178c24` / `71f88fd`，`evaluate_board.js` + `board_evaluator.py` + `markdown_report.py` + `docs/schemas/eval_report.schema.json`）：全面消除声明式占位检查，新增按线长加权与分层铜厚的 IPC-2152 载流审计、晶振距 MCU / 底面跨线数 / GND 围栏过孔实测、去耦地孔距离实测与全板丝印碰撞/倒置审计并接入 `overall_pass` 门控；
  4. **Windows 大板卡命令行防超长修复**（`48626f0`，`src/bridge/lceda_cli.py`）：`invoke_file` 对超过 12 KB 的 `--args` 自动安全内联至临时 `--code-file`，彻底规避 Windows `CreateProcess` 32 KB 上限（`WinError 206`）；
  5. **全分支审查 + 终轮 4/4 全量实测验收**（`71f88fd`）：完成独立代码审查与全部 Critical/Important 问题 TDD 修复，**`65/65` 单元测试全绿**，全部 **4/4 真实 `.eprj3` 案例** 经 `prepare → validate-plan → build --fail-on-eval-fail` 独立新会话复验达成原生 **`DRC=0`**、**`0%` 未布通**、**`100%` 约束遵从**、**丝印 `0` 碰撞 / `0` 倒置**、Case 1 & Case 4 USB 差分均 **`0.000 mm`**、Case 2 晶振底面跨线 **`0`**，且 4 张 `preview.png` 均经人工视觉检查确认，无残留 CLI 会话与临时目录。
- **2026-12-26（V2-M2c — 速度/布板质量跃升 + 2 个立创开源广场真实工程全量通过 + 嘉立创实时可视化实况画板）**：
  1. **Stage-1.5 锁定回流过孔与 IC 腹地扇出**（`0668974`）：修复铺铜前 `placeVerifiedVias` 误删 `No Connection` 过孔问题，并新增多脚贴片 IC `IC_GND_FANOUT` 锁定扇出，全套 6 块板去耦电容接地过孔最大距均压入 **`1.39~1.93 mm`（全绿 ≤ 2.0 mm）**，Case 2 引擎耗时由 `68.04s` 降至 **`40.99s`（-40%）**，Case 3 总走线缩短 **-43%**（`272 mm → 154.94 mm`）；
  2. **45° 倒角正交电源铜皮 + 丝印美学升级**：新增正交电源铜皮构造器、排针全排统一旋转角、LED 功能丝印（`PWR`/`TX`/`RX`/`USR`）以及高密度板实时螺旋丝印避让兜底；
  3. **真实开源工程适配与 4 层板外层 `ULTRA_FAST` 架构**：扩展 `board_parser.py` / `power_calc.py` / `v2_geometry.py` / `executor.py` 支持多脚 `H*` 排针、`U*` 端子/XH/TVS/MOS、`IN+`/`OUT+`/`VM` 电源网、显式开关节点 `SW`/电机相线 IPC-2152 载流、SOIC-8EP 内置散热过孔 `INNER_2` + 底面 `NO_WIRES` 隔离窗，以及 4 层高密度板外层 `[1, 2]` `ULTRA_FAST` 15× 提速；
  4. **新增 2 个立创开源广场真实工程实测全过 + 嘉立创实况可视化演示**：构建并通过 `case_5_oshw_mp1584_buck`（19 器件 2L 3A 开关降压，`31.43s` / 脚本 `16.71s`，`DRC=0`）与 `case_6_oshw_tb6612_motor`（41 器件 4L 电机驱动+双稳压，`75.71s`，`DRC=0`，`70/70` 丝印 `0` 冲突），并实测 `--visible --keep-open --watch-delay-ms` 在独立嘉立创窗口实时演示完整画板过程且不干扰用户既有窗口；**`72/72` 单元测试全绿**，**6/6 真实工程独立重开会话原生 `DRC=0`**。
- **2026-12-26（V2-M3 & V2-M4 — 原生全在线嘉立创云端闭环 + 真实非对称封装外壳 + 多候选确定性寻优）**：
  1. **原生全在线（`ONLINE`）嘉立创云端模式**（`src/bridge/lceda_cli.py` + `src/parser/` + `src/engine/` + `src/evaluator/` + `src/cli.py`）：
     - 新增 `cloud:<uuid>` / `active` / `.epro2` 原生云端支持与 `zhibu-layout cloud list | active | import` 子命令；
     - 新增 `ONLINE` 桥接防降级硬护栏（禁止在 `ONLINE` 模式下打开本地 `.eprj3` 路径，避免触发嘉立创 V4.1.x 桥接静默降级至 `HALF_OFFLINE`）；
     - 实现单会话云端导入/克隆（`copyProject` + `getProjectFileByProjectUuid → importProjectByProjectFile` 无盘回退）、锁安全 `--visible --keep-open` 闭环（画完存云关闭释放云端编辑锁 → 独立新会话云端 `DRC=0` 复检 → 复检通过后自动重开可见审查窗口）以及自包含交互式 HTML 工程审查报告 `eval_report.html`；
     - 全部 6 块已验证基准板与开源板已成功存入嘉立创云端 `Personal` 空间且 6/6 云端复检 `DRC=0`；
  2. **V2-M4 画板质量核心突破（真实物理外壳 + 多候选确定性寻优）**：
     - 直接调用 `getFootprintFileByFootprintUuid` 解析每个封装 `.elib`/`.elibu` 的 **Layer 48 (`COMPONENT_SHAPE`) + 丝印 + 焊盘**真实非对称本地包围盒（`ComponentInfo.body_bounds_local_mm`），彻底消除接插件胶壳与电感外壳互压/探出板边问题；
     - 边沿非对称器件（如弯插 `XH2.54-6PWZ`、侧拨开关 `SW-TH_SS-12D11L5`）自动将插口/拨杆朝向板外且严格齐平于板内 `0.6 mm`；评估器同步改用旋转后真实外缘测距；
     - 2L/4L+ 通用散热焊盘（SOIC-8EP / QFN-EP）背面 `NO_WIRES` 保护彻底消除 2L `MP1584EN` 底层走线撞散热过孔 DRC；修复 H 桥 `AIN1`/`AIN2` 误判为 `ANALOG` 问题；
     - 升级 `DeterministicLegalizer` 为纯浮点内循环快路径（41 器件提速 4.5×）+ 6 候选确定性多起点寻优（按零重叠 + 加权 HPWL + 飞线交叉数 + 去耦距离择优）；
  3. **纯 `ONLINE` 云端终验结果**：**`99/99` 单元测试全绿（`5.91s`）**；全程保持 `mode=ONLINE` 实测通过云端新建 **`智布-全在线实测-MP1584-V2`**（`45.54s`、`DRC=0`、`0` 未布通、`100%` 约束遵从、`0/27` 丝印）与 41 器件 4 层板 **`智布-Case6-V2M4精修版`**（`DRC=0`、`0/115` 未布通、总走线由 `1546.93 mm` 压降至 **`1264.05 mm` [-18.3%]**、全部 8 个边沿接插件/开关外壳实测统一齐平 **`0.6 mm`** 零探出零互压、去耦地孔最大 **`1.39 mm`**、`0/68` 丝印碰撞）。
- **待统一补充项（V3 收尾阶段）**：V3 七命令外骨骼的跨拓扑实测数据、可运行测试案例与演示视频将在开发完成后统一补齐。
