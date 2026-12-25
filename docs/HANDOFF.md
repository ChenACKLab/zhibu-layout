# 智布 Layout（ZonePilot / `zhibu-layout`）工作交接与续作清单

> **生成时间**：2026-12-25  
> **适用对象**：新开对话的 AI Agent（Antigravity / Codex / WorkBuddy / Claude Code）或项目维护者  
> **建议用法**：开启全新干净对话后，先完整阅读本文件即可零损耗衔接开发，无需回翻冗长历史上下文。

---

## 一、项目定位、环境与不可违背的硬约束

### 1. 基本信息
- **参赛赛事**：嘉立创EDA「AI驱动硬件开发工具生态热身赛」—— **AI Agent 赛道（参考方向 3：Layout 工程师 AI 助手）**
- **必带话题**：`#嘉立创EDA AI生态热身赛` ｜ **开源协议**：MIT License
- **项目名称**：**智布 Layout（ZonePilot / `zhibu-layout`）**
- **本地工作区**：`E:\Gemini workspace`
- **GitHub 仓库**：`https://github.com/ChenACKLab/zhibu-layout`（**Private 私有仓库**，分支 `main`，阶段 A `V2-M2a` 已完成并通过 51 项单测与 3/3 原子 CLI `DRC=0` 验收；用户已明确授权由 Agent 自主执行 `git commit / push`，**未经用户明确指示严禁改为 Public**）
- **本机运行环境**：
  - OS：Windows（PowerShell 5.1；注意 PowerShell 捕获 `lceda-pro` stdout 需加 `| Out-String`，且不用 `&&`）
  - Python 虚拟环境：`E:\Gemini workspace\.venv\Scripts\python.exe`（Python 3.13.15，已安装全局入口 `.\.venv\Scripts\zhibu-layout.exe`，`pytest` 51 项单测全通过）
  - 嘉立创EDA 专业版 CLI：`lceda-pro` **V4.1.128.eafc08c8**（客户端运行模式 `HALF_OFFLINE`，同时支持本地 `.eprj3` 双向同步与全在线立创商城元件库）

### 2. 六条不可违背的工程与赛事硬红线
1. **严禁 LLM 盲猜绝对坐标**：大模型规划器只输出高层结构化决策（分区岛、板边朝向锁、单/双面贴片、去耦配对、有序防护链、载流方案、晶振保护）；`LayoutPlan` Schema 用 `extra="forbid"` 强拦截任何 `x_mm`/`y_mm` 坐标；全部精确坐标、避让与走线由确定性引擎完成。
2. **原生 `.eprj3` 工程真闭环**：最终必须写回真实可编辑 `.eprj3`，且验证环节必须执行**保存关闭 → 销毁原会话 → 独立全新会话重开 → 读取原生 `PCB_Drc.checkDetailed()` 与 `getRatlines()`**；支持单面/双面贴片及 2 层/4 层/多层板。
3. **可溯源三级知识漏斗，零幻觉编造**：每条约束必须带 `source_level`（`L1_LOCAL` / `L2_DATASHEET` / `L2_OSHW` / `L3_FALLBACK`）与 `citation`；未命中时必须显式走 `L3_FALLBACK` 并标记人工复核。
4. **不写死主观硬件工艺偏好**：铜厚（1oz/0.5oz）、温升 ΔT、焊盘十字热风连接 vs 直连 vs 按电流自动切换、普通信号与电源布线先后顺序（默认 `after_signals`，**只锁定高速差分/晶振先布**）、螺帽避让倍率、丝印与过孔规范全部放入 `config/engineering_profile.yaml`，由使用该 workflow 的硬件工程师自行决定。
5. **客户端原生优先（Client-First）+ API 可选**：核心面向 **Codex / WorkBuddy / Claude Code / Antigravity** 等 AI 客户端以 **标准 `SKILL.md` + 原子确定性 CLI** 形态交付（免额外 API Key、支持宿主模型直接与工程师确认工艺参数及多模态看图自纠偏、天然支持跨客户端真实横评），同时保留现有 `run_agent.py` API 模式给无头/CI 使用。
6. **会话安全清洁**：绝不关闭或干扰 `origin: "user"` 的用户 GUI 窗口；所有 CLI 自建会话必须 `--destroy` 并清空 `C:\Users\86191\Documents\LCEDA-Pro\projects\_zhibu_stage_*` 临时目录。

---

## 二、已完成工作全景（V1 + V2-M1 + V2-M2a）

### 1. 已完成的里程碑提交历史（`origin/main`）
- `f80e426` — Step 1：仓库骨架、4 份核心契约 Schema、5 厂商模型配置模板、`README.md`、`docs/ACCEPTANCE.md`
- `17a2f33` — Step 2：`lceda-pro` CLI 桥接（安全 staging + `mil↔mm`）、模块 1 解析器、在线 Case 1 `.eprj3`
- `7605d48` — Step 3：模块 2 三级漏斗知识检索（`L1` YAML + `L2` MD/PDF 页码 + OSHW + `L3` 显式降级）
- `bb826c5` — Step 4：5 厂商统一 LLM 适配器（Google/DeepSeek/Kimi/OpenAI/GLM）+ 模块 3 规划器与语义护栏
- `1c8dae7` — Step 5：双面/多层确定性 Legalizer + EDA 写回 + 内置自动布线 / Freerouting 双通道 + 多层铺铜
- `161fbc2` — Step 6：模块 5 独立重开会话原生评估器 + `run_agent.py` 闭环入口 + Case 2 / Case 3 基准工程
- `6d8d97b` / `1e17e23` — Step 6.5：事务式 45° 蛇形差分等长调谐器、`--planner-mode agent-plan` 宿主 Agent 模式、品牌统一为“智布 Layout（ZonePilot）”、V1 达成 3/3 原生 `DRC = 0`
- `0540054` — V2-M1 硬件工程级重构：可配 `engineering_profile.yaml`、IPC-2152+焊盘联立电源计算、Legalizer V2、Stage 1 高速锁线 + 晶振保护 + 主动地孔与缝合孔
- **`V2-M2a`（当前里程碑已完成：`0f9ea81` / `181f77f` / `36dff5a` / `6fac725` / `c3d7b55` + 审查修复）**：
  - 跨目录 CWD 无关资产解析 `src/paths.py` + `lceda-pro`/`easyeda-pro` 双版本自动探测
  - 扩展跨客户端遥测（`ProviderName` + `RunTelemetry.client` + CSV 无损升级）、修复 `LayoutPlan.power_routing_order` 默认继承 `engineering_profile.yaml`、补齐 V2 语义护栏
  - 原子子命令 CLI `src/cli.py`（`zhibu-layout doctor | profile | prepare | validate-plan | build`，100% 向后兼容 `run_agent.py`）
  - 通用多端 AI Agent Skill 包（`.agents/skills/zhibu-layout/` + 逐字节同步 `.claude/skills/zhibu-layout/` + `AGENTS.md` / `CLAUDE.md` / `.cursor/rules/zhibu-layout.mdc`，通过子代理 RED-GREEN 压力实测）
  - 批量 GND 逃逸铜皮重建与统一过孔校验提速（3/3 严格 `--fail-on-eval-fail` 原子 CLI 独立新会话原生 `DRC=0`）

### 2. 当前代码文件清单
```text
config/
  engineering_profile.yaml        # 工程师自定义工艺配置
  models.yaml                     # 5 厂商模型统一配置（API 模式）
src/
  schemas/                        # board_context / layout_constraints / layout_plan / eval_report / engineering_profile
  bridge/
    lceda_cli.py                  # lceda-pro CLI 安全包装与 staging
    units.py                      # mil <-> mm 换算
    scripts/
      parse_board.js              # 原理图+PCB 解析探针
      apply_layout_and_route.js   # V2-M1 分层锁线、规则写回、差分调谐、铜皮、主动地孔与 GND 逃逸
      import_ses_and_pour.js      # Freerouting SES 导入与铺铜
      evaluate_board.js           # 独立新会话原生 DRC / 飞线 / 走线长 / 过孔 / 截图采集
  parser/board_parser.py          # 模块 1（含真实焊盘尺寸、邻脚 pitch、PROTECTION 分类）
  knowledge/retriever.py          # 模块 2（三级漏斗检索引擎）
  llm/client.py                   # 5 厂商 API 适配器
  planner/layout_planner.py       # 模块 3（主程规划器 + 强语义护栏）
  engine/
    power_calc.py                 # IPC-2152/2221 + 焊盘几何联立电源计算器
    legalizer.py                  # 双面/多层确定性合法化布局算法 V2
    v2_geometry.py                # 晶振禁布/围栏、主动地孔、局域电源铜皮、20H 电源层、缝合孔几何生成
    executor.py                   # 模块 4 执行编排与工程溯源统计
  evaluator/
    board_evaluator.py            # 模块 5 独立重开会话量化评估
    markdown_report.py            # Markdown 验收报告生成
run_agent.py                      # 主闭环 CLI 入口（支持 --profile / --planner-mode agent-plan / --model / --plan-only）
tests/
  fixtures/
    case_1_usb_uart_power/        # 2L USB-C + CH340C + AMS1117（14 器件，USB 差分）
    case_2_stm32_minsys/          # 2L STM32F103 + 16MHz 晶振 + ME6211（17 器件）
    case_3_multilayer_dual_side/  # 4L 双面混装 ME6211 + LM358 + NE555P（16 器件）
  unit/                           # 7 个单测文件，共 29 项单元测试全部通过
examples/gemini_plans/            # 3 个案例的零坐标 Google Gemini 高层规划 JSON
```

### 3. V2-M2a 最新实测验证结果（原子 CLI `prepare → validate-plan → build --fail-on-eval-fail`）
- **单元测试**：`.\.venv\Scripts\python.exe -m pytest -v` → **`51 passed`**
- **3 个真实 `.eprj3` 独立重开会话复验结果**（`runs/v2_m2a_verified_benchmark.csv`）：

| 案例 | 原生 DRC | 未布通率 | USB 差分等长差 | V1 → V2-M2a 总走线长 | V2-M1 → V2-M2a 施工耗时 | 过孔（含主动/缝合地孔） | 约束遵从率 | 最新产物目录 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Case 1**（2L USB-C） | **`0`** | **`0.0%`** | **`0.000 mm`** | `342.81` → **`220.96 mm` (-35.5%)** | `173.9s` → **`64.95s` (2.68×)** | `34`（3 去耦 + 14 缝合） | **`100.0%`** | `runs/v2_m2a_final2_case1/` |
| **Case 2**（2L STM32+晶振） | **`0`** | **`0.0%`** | `N/A` | `365.90` → **`219.16 mm` (-40.1%)** | `135.1s` → **`76.80s` (1.76×)** | `59`（6 晶振围栏 + 3 晶振回流 + 4 腹地 + 31 缝合） | **`100.0%`** | `runs/v2_m2a_final2_case2/` |
| **Case 3**（4L 双面混装） | **`0`** | **`0.0%`** | `N/A` | `244.80` → **`231.34 mm` (-5.5%)** | `58.7s` → **`50.32s`** | `19`（2 去耦 + 15 缝合） | **`100.0%`** | `runs/v2_m2a_final2_case3/` |

---

## 三、`lceda-pro 4.1.128` 实测踩坑与关键 API 备忘（新会话必读，省 3 小时排错！）

1. **分层锁线布线**：`ULTRA_FAST (2)` 必须用 `engineConfig.skipNets` 控网（`props.RoutingNets` 无效）；搭配 `keepExisting: true`、`existingPrimitiveMode: 'keep'` 与 `primitiveLock: true` 可 100% 锁定 Stage-1 高速线。4+ 层板请用 `FASTER (0)`。
2. **Stage-1 差分原子重试门控**：Type-C 16P 交错差分引脚上 `ULTRA_FAST` 偶发不可调谐走线，必须将 `tuneDifferentialPairs()` 放进 Stage-1 重试循环内，且检查 `drcS1` 时要忽略 `errorType === 'Differential Pair Error' && !obj1 && !obj2`（那是调谐前的纯长度差提示，不是实体间距违例）。
3. **2 层板 Stage-3 禁跑 `stage3_gnd_link`**：`ULTRA_FAST` 不感知 GND 铜皮，若对已有实心 GND 铜皮的 2 层板跑 `stage3_gnd_link`，会拉出 300mm+ 冗余地线且修改已有图元 ID（导致 rollback 误删已逃逸焊盘）。2 层板只用局部 GND 逃逸，4 层板才用 `stage3_gnd_link_4L`（`FASTER (0)`）。
4. **铜皮重建与性能瓶颈（V2-M2a 重点提速目标）**：
   - `eda.pcb_PrimitivePour.rebuildAllCopperRegions()` 每次耗时约 **3–4 秒**，且会覆盖 Undo 栈——**绝对不要在其后依赖 `undoLastCommandGroup()`**，必须按图元 ID 显式 `delete()`；
   - 当前 Case 1（174s）与 Case 2（135s）之所以慢，是因为 `stage3_gnd_escape_dropper` 在循环里**逐焊盘串行调用了 30+ 次 `rebuildAllCopperRegions()`**（占总耗时 75%+）；改成**全板批量投点 + 2~3 次批量重建 + DRC 批量裁剪**即可直接提速 **4×**；
   - 铜皮重建前调 `checkDetailed()` 会对旧铜皮区报假间距错误，预检必须过滤 `/Copper|Pour|Region|Fill/i`。
5. **原生规则与铺铜优先级**：
   - `eda.pcb_Drc.overwriteCurrentRuleConfiguration(current.config)` 必须传解包后的 `current.config`；`Plane["Copper Zone"]` 的 `connectMode` 为 `0`（十字热风）/`1`（直连），通过 `overwriteNetRules()` 绑定到电源网络；
   - `PCB_PrimitivePour` 的 `pourPriority` **数值越小优先级越高**（局域电源铜皮用 `1`，全板 GND 铺铜用 `10`，`preserveSilos = false`）；
   - `PCB_PrimitiveRegion` 规则类型：`[7]` = `NO_POURS`，`[5]` = `NO_WIRES`。
6. **过孔与晶振安全规则**：
   - 严禁在 Stage-2 自动布线前提前落锁死 `SUTURE` 晶振围栏过孔（会卡死 `ULTRA_FAST` 进度在 20%），所有主动地孔/围栏/缝合孔必须在 Stage-3 落孔并先 `rebuildAllCopperRegions()` 再 DRC 裁剪；
   - `stage3_gnd_escape_dropper` 必须读取 `engineConfig.rules.via`（如 `12/24 mil`），不可硬编码 `10/20 mil`（否则触发板级 `Via Size` 报错）；
   - `MCU_CENTER_GND` 腹地地孔只针对 `≥24` 脚四边封装（如 LQFP-48），不可对窄体 2 边 SOP-16（如 CH340C）投放。
7. **丝印与不可用 API 探查结论**：
   - 位号丝印在 `PCB_PrimitiveAttribute` 中（`key === 'Designator'`，`parentPrimitiveId` 关联器件），**已实测探通 `PCB_PrimitiveAttribute.modify(id, { x, y, rotation, fontSize, lineWidth })` 返回 `ok: true`**，V2-M2b 可直接基于此实现丝印合法化；
   - `teardrop` 无公开 API；`PCB_Dfm.getDfmAvailability()` 返回 `{ available: false, reason: "NOT_PRIVATE" }`，DFM 检查统一由模块 5 确定性几何实现。

---

## 四、接下来还需要做什么（明确的三阶段待办清单）

> 当前已与用户对齐最新方向：**先把体验提速 + 客户端原生 Skill/原子 CLI 打通（便于直接交给 Codex / WorkBuddy / Antigravity 使用），再补齐丝印/高电流保险丝示范板/100% 物理评估，最后补齐真在线手册缓存与跨客户端横评。**

### 阶段 A：V2-M2a — 批量提速 + 客户端原生 Skill & 原子 CLI（✅ 已完成并验收）
- [x] **A1. 批量铜皮重建提速与统一过孔验证**（`c3d7b55`：Case 1 `173.9s → 64.95s` [2.68×]、Case 2 `135.1s → 76.80s` [1.76×，`219.16 mm`]、Case 3 `58.7s → 50.32s`，3/3 严格 `--fail-on-eval-fail` 原生 `DRC=0`）
- [x] **A2. 面向多客户端的原子子命令 CLI + 跨目录运行 + 双版本探测**（`0f9ea81` / `181f77f` / `36dff5a`：`zhibu-layout doctor | profile | prepare | validate-plan | build`、`src/paths.py`、扩展 `ProviderName`/`client` 与 CSV 无损升级、修复 `power_routing_order` 继承 `profile`、100% 向后兼容 `run_agent.py`）
- [x] **A3. 通用多端 Agent Skill 包封装与 RED-GREEN 压力实测**（`6fac725`：`.agents/skills/zhibu-layout/` + 逐字节同步的 `.claude/skills/zhibu-layout/` + `AGENTS.md` / `CLAUDE.md` / `.cursor/rules/zhibu-layout.mdc` + `tests/unit/test_skill_package.py` + `README.md` 多端 3 步接入与“一句话 AI 安装”）

> 下一步进入 **阶段 B（V2-M2b）**！

### 阶段 B：V2-M2b — 硬件工程完整度（丝印 + Type-C 保险丝局域铜皮样板 + 100% 物理评估）
- [ ] **B1. 丝印确定性合法化器**（`src/engine/silkscreen.py` + `apply_layout_and_route.js`）
  - 基于已验证的 `PCB_PrimitiveAttribute.modify`，按 `engineering_profile.yaml` 统一字高（默认 `0.9 mm`）与线宽（`0.15 mm`）；
  - 仅允许 `0°`（水平正向）和 `90°`（垂直正向），严禁 `180°`/`270°` 倒字；
  - 使用 Shapely 构建所有焊盘、过孔、安装孔、板边与已摆放丝印的障碍集合，为每个器件位号搜索紧贴器件外缘且 **0 碰撞** 的最优摆放点；
  - 为板边排针 `J*` 可选在相邻空位标注引脚网络丝印（如 `5V` / `GND` / `TX` / `RX` / `SWDIO`）。
- [ ] **B2. 新增高电流 Type-C + ESD/TVS + 1206 自恢复保险丝示范工程（Case 4）**
  - 依托全在线立创元件库创建 `tests/fixtures/case_4_typec_fuse_power/case_4_typec_fuse_power.eprj3`（Type-C 16P → USB ESD/TVS → 1206 自恢复保险丝 `F1` → 大容量储能电容 → LDO/DC-DC + MCU）；
  - 验证有序防护链（`J1 -> D_TVS -> F1 -> C_BULK -> U_PWR`）、**大电流入口直接用高优先级局域电源铜皮作导线**、USB 差分 0 等长差与完整丝印整理，独立重开会话达成原生 `DRC = 0`。
- [ ] **B3. 模块 5 评估器升级为 100% 物理几何实测 &《电气载流与 DFM 计算书》**
  - 升级 `src/bridge/scripts/evaluate_board.js` 与 `src/evaluator/board_evaluator.py`，把当前标注为“已在高层规划中显式落实”的约束项全面升级为**真实几何测量**：
    - 晶振距 MCU 引脚距离、晶振底面参考层穿线数（必须 `= 0`）、晶振包地过孔围栏数；
    - 电源网络实测最小线宽 / 局域铜皮覆盖率（对照 IPC 计算值）；
    - 去耦电容最近 GND 回流地孔实测距离；
    - 丝印压焊盘/压过孔/互叠冲突数（必须 `= 0`）与倒字数（必须 `= 0`）；
  - 升级 `src/evaluator/markdown_report.py`，在 `eval_report.md` 输出透明的《**电气载流与 DFM 工程计算书**》表格；
  - 补齐对应单元测试，全量 4 案例（Case 1~4）独立重开会话 `DRC = 0` 通过，提交并推送 `V2-M2b`。

### 阶段 C：V2-M3 — 真在线 Datasheet 缓存 + 跨客户端横评 + 参赛最终收口
- [ ] **C1. 真实在线 L2 Datasheet PDF 检索与持久化本地缓存**（`src/knowledge/datasheet_fetcher.py`）
  - 按立创编号 `Cxxxx` / 原厂型号在线查询立创商城/原厂 PDF 并缓存到 `knowledge_base/datasheets/cache/`，用 `pypdf` 自动抽取真实 `I_max`、引脚定义与 Layout Guidelines 原文条款（绑定真实 PDF 文件名 + 1-based 页码 + 原文引用），查不到仍显式降级 `L3_FALLBACK`。
- [ ] **C2. 真实跨客户端/多模型横评与多轮自纠偏实录**
  - 用同一版本 `zhibu-layout` Skill + CLI 分别在 **Antigravity（Google Gemini）**、**Codex（OpenAI）**、**WorkBuddy（DeepSeek / Kimi / GLM 等）** 实测同一批基准工程，汇总至 `runs/benchmark_summary.csv` 并写入 `README.md` / `docs/ACCEPTANCE.md`；
  - 录制/留存至少 1 组**真实多轮闭环自纠偏日志**（Iter 1 触发约束/DRC 报错 → 回传报错 → Iter 2 自动修至 `DRC = 0`）。
- [ ] **C3. 参赛可视化与开源发布准备**
  - 生成 V1 vs V2 / 多模型 Before-After 对比 HTML 报告；
  - 完整核对 `README.md`、`docs/ACCEPTANCE.md`、`LICENSE` 与 `#嘉立创EDA AI生态热身赛` 话题要求；
  - 经用户最终确认后，由用户或授权将私有仓库转为 Public 并发布参赛成果帖。

---

## 五、新对话一键启动指令（建议直接复制发给新会话）

```text
请先阅读 docs/HANDOFF.md，完整接手 智布 Layout（ZonePilot / zhibu-layout）项目。
读完后简要确认当前状态（V2-M2a 已完成：通用多端 Agent Skill + zhibu-layout 原子 CLI + 批量提速，51 项单测全通过、3/3 原子 CLI 原生 DRC=0），然后直接按阶段 B（V2-M2b：丝印确定性合法化器 + Case 4 高电流 Type-C 保险丝示范板 + 模块 5 100% 物理几何评估与《电气载流与 DFM 计算书》）推进，全部单测与 4 案例 DRC=0 实测通过后自动 commit & push 到私有仓库。
```
