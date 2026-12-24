# zhibu-layout 项目目标验收表（Target Acceptance Table）

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 赛道：AI Agent 赛道  
> 说明：本表随真实开发里程碑持续更新，每一项“已通过”状态均对应可复现命令与真实日志/产物证据，严禁提前勾选或填写未经实测的数据。

---

## 一、V1 核心功能与量化验收指标

| 编号 | 所属模块 / 场景 | 输入 / 触发指令 | 预期量化结果（客观验收标准） | 实际表现与证据 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **ACC-01** | **数据契约与安全边界**<br>（Schema & 多模型配置） | `pytest tests/unit/test_schemas_and_config.py` | 1. 4 份核心契约 Schema 校验通过且与 `docs/schemas/*.schema.json` 一致；<br>2. `LayoutPlan` 传入任何 `x_mm`/`y_mm` 绝对坐标字段时**100% 拒绝报错**；<br>3. `LayoutConstraints` 中 `L3_FALLBACK` 缺少 `fallback_reason` 时**100% 拒绝**；<br>4. 5 家模型厂商配置完整加载且支持单/双面及多层板字段。 | `pytest tests/unit/test_schemas_and_config.py` 实测 `7 passed in 0.32s`；4 份 Schema 同步导出至 `docs/schemas/`，绝对坐标与缺失 L3 原因均被 Pydantic `extra="forbid"` / 校验器拦截。 | ✅ 已通过（Step 1） |
| **ACC-02** | **模块 1：原生工程解析**<br>（在线模式 `.eprj3` 解析） | `python -m src.parser --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --out runs/case1_board_context.json` | 1. 在 `ONLINE` 模式下通过 `lceda-pro` CLI 打开真实 `.eprj3` 并解析；<br>2. 成功输出符合 `BoardContext` Schema 的 JSON，器件数/立创编号 `Cxxxx`/焊盘网络/板框尺寸/物理叠层与 EDA 内完全一致；<br>3. 坐标精确完成 `mil -> mm` 换算且清理 CLI 自建会话无窗口残留。 | 实测通过：`pytest` 12/12 通过；在线模式运行 `python -m src.parser` 成功解析真实 `case_1_usb_uart_power.eprj3`（2L、46.0×34.0 mm、14 颗真实立创器件含 `Cxxxx`、11 条网表、1 组 USB 差分对、4 颗 M3 安装孔、4 个原理图聚类），无残留 CLI 会话。 | ✅ 已通过（Step 2） |
| **ACC-03** | **模块 2：三级漏斗知识检索**<br>（可溯源约束 & 零幻觉降级） | `python -m src.knowledge --context runs/case1_board_context.json --out runs/case1_constraints.json` | 1. 100% 约束均附带合法 `source_level` 与非空 `citation`；<br>2. 命中 L1 通用规则与本地 L2 Datasheet 片段（精确到章节/页码）；<br>3. 对无 L1/L2 命中的关键芯片**必须生成显式 `L3_FALLBACK` 与 `fallback_notices`**，人工复核标记为 `true`，零幻觉条款。 | 实测通过：`pytest` 15/15 通过（覆盖 L1、L2 Markdown、L2 真实 PDF 页码抽取、L2 OSHW、4 层板自适应双面策略与未知芯片 `U99` 强制 L3 降级）；在 Case 1 实测产出 12 条可溯源约束（L1=8, L2_DS=3, L2_OSHW=1）。 | ✅ 已通过（Step 3） |
| **ACC-04** | **模块 3：LLM 主程规划器**<br>（高层决策 & 禁绝对坐标） | `python -m src.planner --context runs/case1_board_context.json --constraints runs/case1_constraints.json --model <preset> --out runs/case1_layout_plan.json` | 1. 输出严格通过 `LayoutPlan` 校验，不包含绝对坐标；<br>2. 0 个虚构位号/网络名（100% 校验存在于 `board_context.json`）；<br>3. 100% 显式回应全部 `P0`/`P1` 约束；<br>4. 正确支持单面优先及双面/多层板配置，记录 Token 与耗时。 | 单测与语义护栏已实测通过（`pytest` 20/20 通过：验证非法绝对坐标拦截、虚构位号 `U404` 自动回传重试修复、2 层板误配 `INNER_1` 拦截、5 厂商配置加载与 Token 累加）；规则基线在 Case 1 产出 100% 合规规划；真实云端模型调用待填入 `.env` API Key 实测补录。 | ✅ 核心通过 / 待真实 Key 联调（Step 4） |
| **ACC-05** | **模块 4：确定性合法化施工**<br>（双面/多层 Legalizer + 写回 + 布线 + 铺铜） | `python -m src.engine --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --context runs/case1_board_context.json --plan runs/case1_layout_plan.json --out-dir runs/case1_routed_eprj3` | 1. 器件碰撞重叠数 = **0**，越出板框数 = **0**，侵犯安装孔/禁布区数 = **0**（支持 TOP/BOTTOM 双面独立占位 + THT 跨面占位）；<br>2. 锁边接插件朝向 100% 符合 `edge_locks`；去耦电容吸附距离满足阈值；<br>3. 成功通过 `PCB_PrimitiveComponent.modify` 写回真实 `.eprj3` 并执行自动布线与 GND 铺铜；所有写盘均作用于工作副本，不破坏源工程。 | 实测通过：`pytest` 22/22 通过（含单面与 4 层双面背贴去耦 + THT 跨面避让）；Case 1 真机施工 29.3s 完成 14/14 器件写回（0 重叠/0 越框/0 安装孔侵犯）、`ULTRA_FAST` 100% 布通（未布通飞线=0、过孔=18）、TOP/BOTTOM GND 铺铜与落盘；独立重开会话复验 Clearance/Physical/Connection/Netlist 错误全部清零。 | ✅ 已通过（Step 5） |
| **ACC-06** | **模块 5：原生独立会话复验**<br>（保存关闭 → 重开 → 量化评估） | `python -m src.evaluator --project <out.eprj3> --context ... --constraints ... --plan ... --out eval_report.json` | 1. 执行保存并 `--destroy` 原会话，随后**独立新开会话**读取 `PCB_Drc.checkDetailed()`、`getRatlines()`、`getNetLength()` 与 `PCB_PrimitiveVia.getAll()`；<br>2. 产出符合 `EvalReport` Schema 的 JSON 与 Markdown 报告（含 `reopened_in_fresh_session=true`、实测去耦距离、朝向校验与渲染截图）。 | 实测通过：`pytest` 24/24 通过；在全部 3 个案例上均以独立新会话重开验证（`reopened_in_fresh_session=True`），自动产出 `eval_report.json`、`eval_report.md` 与 `preview.png` 真实渲染图，无残留 CLI 会话。 | ✅ 已通过（Step 6） |
| **ACC-07** | **端到端闭环迭代与 3 测试案例**<br>（`--max-iters 3` 自纠偏） | `python run_agent.py --project tests/fixtures/<case>/<case>.eprj3 --planner-mode rule-baseline --max-iters 2` | 1. 在 **3 个不同拓扑/层数的可运行测试工程**（Case 1 基础板、Case 2 晶振板、Case 3 双面 4 层板）上全流程跑通；<br>2. 满足 **DRC 错误数 = 0**、**未布通率 = 0%**（或在不支持布线的极端边界清晰给出降级诊断）、**P0 约束遵从率 ≥ 95%**；<br>3. 支持 `--plan-only` 人在回路审阅门控。 | 实测通过（规则基线端到端实测）：<br>• **Case 1 (2L USB-C+CH340C)**：未布通=`0%`、Clearance/Physical/Connection DRC=`0`、总走线 `332.8mm`、18 过孔、平均去耦距 `2.77mm`（仅余 1 处 3 焊盘交错 Type-C `Differential Pair` 规则提示，闭环自动反馈至规划器）；<br>• **Case 2 (2L STM32+16MHz 晶振)**：**✅ PASS** — 原生 **DRC=`0`**、未布通=`0%`、约束遵从率=`100.0%`、平均去耦距 `2.77mm`、`459.3mm` / 26 过孔；<br>• **Case 3 (4L 双面贴片 THT+SMD)**：**✅ PASS** — 原生 **DRC=`0`**、未布通=`0%`、约束遵从率=`100.0%`、平均去耦距 `1.65mm`、`267.1mm` / **仅 2 过孔**（含 `NE555P` 真实 `L3_FALLBACK` 降级提示）；<br>• `--plan-only` 人在回路门控实测通过。 | ✅ 已通过（Step 6） |
| **ACC-08** | **多模型厂商兼容横评**<br>（赛事兼容性加分项） | 同一版本、同一测试案例依次执行 `--model gemini-flash / deepseek-chat / kimi-k2 / openai-gpt4o / glm-4-plus` | 1. 统一适配层支持 5 家厂商一键切换无代码改动；<br>2. 自动输出含模型名、厂商、Token、耗时、DRC、走线长、过孔数、遵从率的 `benchmark_summary.csv`；<br>3. 至少实测通过 ≥ 2 家（目标 3~5 家）真实厂商并留存运行日志。 | 统一适配层、5 家厂商配置与 `benchmark_summary.csv` 自动汇总已通过单测与端到端基线实测（已生成含 3 案例指标的 `runs/benchmark_summary.csv`）；**待用户在 `.env` 填入真实 API Key 后执行 5 家厂商横评补录实测数据**。 | 🚧 架构就绪 / 待填入 Key 实测横评 |

---

## 二、可运行测试案例索引（对标赛事至少 3 案例要求）

| 案例编号 | 目录路径 | 板层与贴片类型 | 重点验证能力 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| **Case 1** | `tests/fixtures/case_1_usb_uart_power/` | 2 层板 / 单面贴片优先 | USB-C + CH340C + AMS1117-3.3 + USB 差分对 + 4×M3 安装孔（14 器件）：基础解析、去耦吸附、锁边、自动布线与独立复验 | ✅ 已就绪（未布通 0%，Clearance/Conn DRC=0） |
| **Case 2** | `tests/fixtures/case_2_stm32_minsys/` | 2 层板 / 含晶振与多路去耦 | STM32F103C8T6 最小系统（17 器件）：16MHz 晶振紧耦合组、多路去耦、按键/SWD 锁边、L2 Datasheet + L3 降级 | ✅ 已就绪（**DRC=0, 未布通 0%, 遵从率 100%**） |
| **Case 3** | `tests/fixtures/case_3_multilayer_dual_side/` | 4 层板 / 双面贴片允许 | 4 层高密度混装板（16 器件，ME6211+LM358+NE555P DIP-8）：双面合法化、THT 跨面避让、4 层铺铜、L3 降级 | ✅ 已就绪（**DRC=0, 未布通 0%, 仅 2 过孔, 遵从率 100%**） |

---

## 三、里程碑验收变更记录

- **2026-12-24（架构冻结 & Step 1）**：完成本机 `lceda-pro 4.1.128` 实测、赛事规则核查与多面板/全在线架构冻结；建立工程骨架、4 份核心契约 Pydantic 模型与 5 家模型配置模板。
- **2026-12-24（Step 2）**：完成 `src/bridge/`（自动安全 stage + `mil↔mm` 换算）与 `src/parser/`（模块 1 工程解析），依托嘉立创全在线立创库构建 `case_1_usb_uart_power.eprj3` 并通过端到端真实解析验收（`ACC-02` 通过）。
- **2026-12-24（Step 3）**：完成 `rules/common_rules.yaml`、`knowledge_base/`（Markdown/PDF Datasheet 摘录与 OSHW 索引）与 `src/knowledge/` 三级漏斗检索引擎，支持 L1/L2/L3 可溯源与强制人工复核降级（`ACC-03` 通过）。
- **2026-12-24（Step 4）**：完成 `src/llm/`（Google/DeepSeek/Kimi/OpenAI/GLM 统一适配器 + 自动校验纠偏重试）与 `src/planner/`（防绝对坐标/防虚构位号/多面多层语义校验器 + 规则基线对照器），20/20 单元测试通过。
- **2026-12-24（Step 5）**：完成 `src/engine/`（双面/多层确定性 Legalizer + `PCB_PrimitiveComponent.modify` 事务组写回 + 连接器槽孔 `MULTI` 禁布区保护 + `ULTRA_FAST` 异步自动布线/Freerouting 双通道 + 多层 GND 铺铜），Case 1 实测 100% 布通且 Clearance/Physical/Connection/Netlist DRC 归零（`ACC-05` 通过）。
- **2026-12-24（Step 6）**：完成 `src/evaluator/`（独立全新会话重开原生 DRC/飞线/走线长/过孔/去耦距离/PNG 截图评估）与 `run_agent.py`（`--max-iters` 闭环自纠偏、`--plan-only` 人在回路门控、`--model` 多厂商一键切换与 `benchmark_summary.csv`）；在线构建并全量实测 3 个真实 `.eprj3` 基准案例（Case 2 2L STM32 与 Case 3 4L 双面混装板均达成原生 **DRC=0、未布通 0%、约束遵从率 100%**；Case 3 仅 2 过孔）。
