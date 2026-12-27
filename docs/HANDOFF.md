# 智布 Layout（ZonePilot / `zhibu-layout`）工作交接与续作文档

> **更新时间**：2026-12-27  
> **适用对象**：新开对话的 AI Agent（Antigravity / Codex / Claude Code / Cursor / WorkBuddy / Gemini CLI）或项目维护者  
> **建议用法**：开启全新干净对话后，先阅读本文件（本地带个人云端工程索引的完整会话版位于 gitignored 路径 `out/HANDOFF.md`），即可零损耗衔接使用或继续迭代开发。

---

## 一、项目定位、环境与不可违背的硬约束

### 1. 基本信息
- **参赛赛事**：嘉立创EDA「AI驱动硬件开发工具生态热身赛」—— **AI Agent 赛道（参考方向 3：Layout 工程师 AI 助手）**
- **必带话题**：`#嘉立创EDA AI生态热身赛` ｜ **开源协议**：MIT License
- **项目名称**：**智布 Layout（ZonePilot / `zhibu-layout`）**
- **GitHub 公开仓库**：`https://github.com/ChenACKLab/zhibu-layout`（**Public 开源仓库**，分支 `main`）
- **本机运行环境**：
  - OS：Windows（PowerShell 5.1；命令串联用 `;` 并检查 `$LASTEXITCODE`，不用 `&&`；捕获 `lceda-pro` 输出加 `| Out-String`）
  - Python 虚拟环境：`.venv\Scripts\python.exe`（Python 3.13+，已安装全局命令 `.venv\Scripts\zhibu-layout.exe`，**`99/99` 单元测试全通过**）
  - 嘉立创EDA 专业版 CLI：`lceda-pro` **V4.1.128.eafc08c8**（当前运行模式 **`ONLINE` 全在线模式**，全程直接操作嘉立创云端工程，画完可直接进入嘉立创云端一键下单，无需本地导生产文件）

### 2. 六条不可违背的工程与赛事硬红线
1. **严禁 LLM 盲猜绝对坐标**：大模型规划器只输出高层结构化决策（分区岛、板边朝向锁、单/双面贴片、去耦配对、有序防护链、载流方案、晶振保护）；`LayoutPlan` Schema 使用 `extra="forbid"` 强拦截任何 `x_mm`/`y_mm` 坐标；全部精确坐标、封装外框避让与走线由确定性引擎完成。
2. **原生云端 / `.eprj3` 真闭环与独立会话复验**：最终必须写回嘉立创可编辑的真实 PCB 工程（云端新建工程或本地 `.eprj3`），且每次 `build` 必须执行 **保存关闭释放编辑锁 → 销毁施工会话 → 独立全新会话重开 → 读取原生 `PCB_Drc.checkDetailed()` 与 `getRatlines()`**；支持单/双面贴片及 2 层/4 层/多层板。
3. **可溯源三级知识漏斗，零幻觉编造**：每条约束必须附带 `source_level`（`L1_LOCAL` / `L2_DATASHEET` / `L2_OSHW` / `L3_FALLBACK`）与 `citation`；未命中时必须显式走 `L3_FALLBACK` 并在施工前主动向用户汇报。
4. **不写死主观硬件工艺偏好**：铜厚（1oz/0.5oz）、温升 ΔT、焊盘十字热风连接 vs 直连 vs 按电流自动切换、普通信号与电源布线顺序、螺帽避让倍率、丝印与过孔规范全部托管于 `config/engineering_profile.yaml`，施工前须先向用户展示或确认。
5. **客户端原生优先（Client-First）+ API 可选**：以标准开放 Agent Skill（`.agents/skills/zhibu-layout/SKILL.md` ↔ `.claude/skills/zhibu-layout/SKILL.md`）+ 原子 CLI（`zhibu-layout`）交付，免额外 API Key 即可给市面上绝大多数 AI Agent 直接调用，同时保留 `run_agent.py` 多厂商 API 闭环模式供无头/CI 使用。
6. **会话安全清洁与全在线保护**：
   - 绝不关闭或干扰 `origin: "user"` 的用户 GUI 窗口；
   - **在 `ONLINE` 模式下严禁调用 `lceda-pro open --path <.eprj3>`**（嘉立创 V4.1.x 会静默将桥接降级为 `HALF_OFFLINE`）；必须统一使用 `cloud:<uuid>`、`active` 或 `.epro2`；
   - 本仓库已公开，严禁将 `.env`、API Key、个人云端工程 UUID、客户号或本机绝对用户路径提交进 Git 追踪文件。

---

## 二、新会话执行 Workflow 的严格 6 步纪律（严禁跳步！）

> **重要提醒**：此前开发者回归测试曾直接复用 `examples/gemini_plans/` 静态 JSON 跳过交互环节，**新会话在给用户实际画板时严禁偷工减料！必须严格走完 `SKILL.md` 规定的全部 6 步：**

| 步骤 | 命令 / 动作 | 必须交付给用户并确认的内容 |
| :--- | :--- | :--- |
| **Step 0 体检与选板** | `zhibu-layout doctor` + `zhibu-layout cloud active` / `zhibu-layout cloud list` | 确认 `mode=ONLINE`、列出候选云端工程或当前打开工程，明确源工程 `cloud:<uuid>` 与目标新工程名（**每次画板默认克隆/新建独立云端工程，不破坏原工程**）。 |
| **Step 1 工艺确认** | `zhibu-layout profile --show`（或 `--init`） | 向用户摘要展示关键工艺参数（板层、铜厚、温升、电源连接方式、信号/电源顺序、线宽/过孔/丝印规格），**等待用户确认或修改后继续**（若用户已提前授权默认工艺则简明标注）。 |
| **Step 2 解析与知识溯源** | `zhibu-layout prepare --project "cloud:<uuid>" --out-dir out/<run>` | 提取真实 Layer-48 非对称封装外形并生成 `board_context.json`、`layout_constraints.json`、`prepare_summary.md`；**必须逐条向用户汇报全部 `L3_FALLBACK` 降级芯片/约束项与未命中的手册条款**。 |
| **Step 3 零坐标高层规划** | 宿主 AI Agent 现场阅读 `prepare_summary.md` + `plan-schema-guide.md`，编写全新的 `out/<run>/layout_plan.json` | 严禁出现任何 `x_mm`/`y_mm` 坐标；完整规划模块分区、锁边接口朝向、单/双面贴片、去耦吸附配对、有序防护链、大电流载流方案与晶振保护，并逐条回应 P0/P1 约束。 |
| **Step 4 护栏校验与云端施工** | `zhibu-layout validate-plan ...` → `zhibu-layout build ... --visible --keep-open --fail-on-eval-fail` | 先过 `<0.2s` 强 Schema + 语义护栏；再在嘉立创云端单会话新建工程施工 → 自动关闭释放云端编辑锁 → 独立新会话云端原生 `DRC=0` 复检 → 自动重开可见审查窗口，并生成 `eval_report.md`、`eval_report.html`、`preview.png`。 |
| **Step 5 看图审板与多轮真迭代** | 实际读取 `preview.png` + `eval_report.json` + `eval_report.md` | **多模态肉眼审阅 `preview.png`**（检查接插件朝向、排布美观度、电源通道、丝印可读性、过孔密度）；若 `overall_pass=false` 或存在 `C-007` 过孔冗余、约束未满分、视觉布局欠佳等问题，必须修改 `layout_plan.json` 进入 `iter_2` 真实闭环复建，直至工程与视觉双满意。 |

---

## 三、已完成里程碑全景（V1 → V2-M4，当前 `99/99` 单元测试全绿）

### 1. 里程碑演进（均已提交并推送 `origin/main`）
- **`V1`（`f80e426` ~ `1e17e23`）**：5 模块数据契约与闭环骨架、三级知识漏斗、5 厂商统一 LLM 适配器、事务式 45° 蛇形差分等长调谐器、`--planner-mode agent-plan`，3/3 基础案例原生 `DRC=0`。
- **`V2-M1`（`0540054`）**：可配 `engineering_profile.yaml`、IPC-2152+焊盘几何联立电源计算器、Legalizer V2、Stage-1 高速锁线 + 晶振顶底层隔离与围栏 + 主动地孔与缝合孔。
- **`V2-M2a`（`0f9ea81` ~ `7c8f1e6`）**：CWD 无关包路径 `src/paths.py`、双版本 EDA 探测、`zhibu-layout` 原子子命令 CLI、批量铜皮重建提速、多端标准 Skill 包（`.agents/` ↔ `.claude/` 逐字节同步）+ RED-GREEN 压力实测。
- **`V2-M2b`（`397c088` ~ `98ac2d8`）**：确定性零碰撞/零倒置丝印合法化器（含底层镜像与双排排针功能脚位丝印）、Case 4 高电流 Type-C + ESD + 1206 2A PTC 防护板、模块 5 升级为 100% 物理几何审计与《电气载流与 DFM 工程计算书》、Windows 32 KB `invoke_file` 参数内联修复。
- **`V2-M2c`（`0668974` ~ `ae39311`）**：Stage-1.5 锁定去耦/IC 腹地扇出过孔、45° 倒角正交电源铜皮、LED 状态丝印、4L 外层 `[1, 2]` `ULTRA_FAST` 15× 提速、引入 2 个立创开源广场真实工程（Case 5 `MP1584EN` 3A 降压、Case 6 41 器件 4L `TB6612` 双路电机驱动）、嘉立创实时可见画板模式（`--visible --keep-open --watch-delay-ms`）。
- **`V2-M3 & V2-M4`（`0f3ead6`）**：
  1. **原生全在线（`ONLINE`）嘉立创云端管道**：
     - `zhibu-layout cloud list | active | import`、`--project cloud:<uuid> | active | <.epro2>`、`--save-target auto|cloud|local`、`--cloud-team`、`--cloud-folder`、`--in-place`；
     - `ONLINE` 模式防降级硬守卫（`EPRJ3_IN_ONLINE_MODE` + `isOnlineMode() === true`）；
     - 单会话云端克隆/导入（`copyProject` + `getProjectFileByProjectUuid → importProjectByProjectFile` 无盘回退 + 同名自动时间戳重试）；
     - 云端独占编辑锁安全编排（保存关闭释放锁 → 独立新会话云端评估 → 自动重开可见审查窗口）；
     - 自包含交互式 HTML 工程审查报告 `eval_report.html`（每次 `build` 自动产出）与可选 `DRC=0` 门控的 `zhibu-layout export`（支持 8 MB IPC 分块传输）。
  2. **V2-M4 画板质量与速度跃升**：
     - 直接从 `.elib`/`.elibu` 提取 **Layer 48 (`COMPONENT_SHAPE`) + 丝印 + 焊盘**真实非对称封装包围盒（`ComponentInfo.body_bounds_local_mm`）；
     - 边沿非对称接插件/侧拨开关（如 `XH2.54-6PWZ`、`SS-12D11L5`）插口/拨杆自动朝外且外壳外缘严格齐平板内 `0.6 mm`；评估器同步按旋转后真实外壳外缘测距；
     - 纯浮点内循环快路径（41 器件 Case 6 合法化耗时由 `40.8s → 9.0s` [4.5×]）+ **6 候选确定性多起点寻优**（按硬碰撞、锁边、加权 HPWL、飞线交叉数、去耦距离联合择优）；
     - 通用 2L & 4L+ 散热焊盘（SOIC-8EP / QFN-EP）背面 `NO_WIRES` 保护；修复 H 桥 `AIN1`/`AIN2` 误判 `ANALOG`；`apply_layout_and_route.js` 批量 `Promise.all` 锁线与紧凑 4L GND 落孔半径（`22/28/36 mil`）。

### 2. 已验证基准成绩总表（全部经独立全新会话原生 `DRC = 0` 复验）

| 工程案例 | 模式 / 板层 / 规模 | 原生 DRC | 未布通 | 总走线长 | 施工耗时 | 去耦地孔最大距 | 丝印（碰撞/倒置） | 核心亮点 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Case 1** USB-C + CH340C | 2L / 14 器件 | **`0`** | **`0%`** | `222.59 mm` | `52.20s` | `1.93 mm` | `20`（`0/0`） | USB 差分 `0.000 mm`、正交 `VBUS` 铜皮 |
| **Case 2** STM32F103 最小系统 | 2L / 17 器件 | **`0`** | **`0%`** | `223.60 mm` | `40.99s` | `1.39 mm` | `24`（`0/0`） | 16MHz 晶振底面 `0` 跨线 + 11 孔围栏 + 腹地扇出 |
| **Case 3** 4L 双面混装 | 4L / 16 器件 | **`0`** | **`0%`** | `154.94 mm` | `39.73s` | `1.39 mm` | `21`（`0/0`） | 双面贴片 + 底层镜像丝印 + `INNER_2` 3V3 内电层 |
| **Case 4** Type-C + ESD + 2A PTC | 2L / 15 器件 | **`0`** | **`0%`** | `232.81 mm` | `50.34s` | `1.39 mm` | `22`（`0/0`） | 2A `DIRECT_CONNECT` 双铜皮 + 过 ESD `0.000 mm` 差分 |
| **Case 5** 开源 `MP1584EN` 3A 降压（**纯 `ONLINE` V2-M4**） | **云端 ONLINE** / 2L / 19 器件 | **`0`** | **`0%`** | `155.69 mm` | **`45.54s`** | **`1.61 mm`** | `27`（`0/0`） | 三路 3A 铜皮 + 通用 EP 背面隔离 + `100%` 遵从率 |
| **Case 6** 开源 `TB6612` 电机驱动（**纯 `ONLINE` V2-M4 精修**） | **云端 ONLINE** / 4L / **41 器件** | **`0`** | **`0%`** | **`1264.05 mm` (-18.3%)** | `132.61s` | **`1.39 mm`** | `68`（`0/0`） | 8 个边沿接插件/开关统一齐平 `0.6 mm` 零探出零互压 + 12 路电源/电机相线 100% IPC 达标 |

---

## 四、`lceda-pro 4.1.128` 实测踩坑与关键运行时备忘（新会话必读！）

1. **`ONLINE` 模式严禁打开本地 `.eprj3`**：在 `mode=ONLINE` 下执行 `lceda-pro open --path <.eprj3>` 会将桌面端桥接内存状态静默降级为 `HALF_OFFLINE`（直至重启桌面端），即使 `config.json` 仍写 `ONLINE`。代码已加硬拦截 `EPRJ3_IN_ONLINE_MODE`；全在线工作流必须始终使用 `cloud:<uuid>`、`active` 或 `.epro2`。
2. **云端工程独占编辑锁**：`--visible --keep-open` 窗口保持打开时会持有云端文档编辑锁，导致另一会话打开同一云端 PCB 时 `waitForDocumentReady()` 返回 `false`。已由引擎内置正确时序：**先保存并关闭施工会话释放云锁 → 独立无头新会话完成原生 DRC/飞线复检 → 复检完毕再重开可见审查窗口**。
3. **封装真实外壳几何来源**：`eda.sys_FileManager.getFootprintFileByFootprintUuid(fp.uuid, fp.libraryUuid)` 返回 2–5 KB `.elib`（ZIP 内含 UTF-8 `.elibu`），直接解析 Layer 48 (`COMPONENT_SHAPE`) + 丝印 + 焊盘即可得到精确非对称外壳坐标，无需任何硬编码封装表。
4. **`copyProject` 空返回回退与同名冲突**：V4.1.128 对部分云端工程调用 `dmt_Project.copyProject` 可能返回 `undefined`，且 `friendlyName` 重复会导入失败；`lceda_cli.py` 已内置无盘 `getProjectFileByProjectUuid → importProjectByProjectFile` 回退和时间戳后缀自动重试。
5. **CLI 8 MB IPC 传输上限与 Windows 32 KB 参数上限**：单次 `invoke` 返回超 8 MB 会触发 `RESULT_TOO_LARGE`（`export_manufacturing.js` 已改用 `CHUNK_CHARS = 2_500_000` 分块读取）；Windows 传入超 12 KB `--args` 会自动内联进临时 `--code-file` 规避 `WinError 206`。
6. **分层锁线与铜皮重建纪律**：
   - `ULTRA_FAST (2)` 用 `engineConfig.skipNets` 控网 + `primitiveLock: true` 锁死 Stage-1 高速线和 Stage-1.5 去耦/IC 扇出孔；4 层高密度板仅开放外层 `[1, 2]` 给 `ULTRA_FAST` 保护内电层；
   - `rebuildAllCopperRegions()` 会覆写 Undo 栈，严禁在其后用 `undoLastCommandGroup()`，须按图元 ID 显式 `delete()`；
   - 2L 禁跑 `stage3_gnd_link`（会拉出 300mm+ 冗余地线）；2L & 4L+ 的 SOIC-8EP / QFN-EP 均已自动生成背面 `NO_WIRES` 防撞隔离窗；
   - 批量 `Promise.all` 锁线 + 紧凑 4L GND 落孔半径（`22/28/36 mil`）已大幅减少 Stage-3 串行耗时。

---

## 五、当前剩余收尾清单（约最后 10%）

1. **在用户真实云端工程上跑一次“零跳步教科书级”6 步闭环实战**（优先级最高）
   - 严格走完 Step 0（`cloud list` 选板）→ Step 1（展示 `engineering_profile.yaml` 并确认工艺）→ Step 2（`prepare` 并逐条列出 `L3_FALLBACK`）→ Step 3（现场生成零坐标 `layout_plan.json`）→ Step 4（`validate-plan` + 云端新建工程 `build --visible --keep-open`）→ Step 5（肉眼审 `preview.png` + 针对缺陷跑真实 `iter_2` 规划修订并对比改进前后数据）。
2. **高密度板细节继续打磨（按实战反馈驱动）**
   - 降低 41 器件高密度板单网过孔峰值（Case 6 当前 `C-007` 单网最高 8 过孔，目标压至 ≤ 4 过孔达成 `100%` 约束遵从）；
   - 若实战遇到 USB3.0 / 高速差分 / 多路晶振等新拓扑（如拓展坞或电赛核心板），针对性增强差分对识别、阻抗规则与分区布局紧凑度。
3. **参赛材料与可选加分项收口**
   - **`ACC-08` 跨模型 / 跨客户端横评（加分项）**：使用同一套 `zhibu-layout` Skill/CLI 在 Codex / Claude Code / DeepSeek / Kimi 等额外 1–2 个模型跑同一基准板，把真实结果追加进 `benchmark_summary.csv` 并写入 `README.md` / `docs/ACCEPTANCE.md`；
   - 录制 1–2 分钟嘉立创 `--visible --keep-open` 实时画板演示视频 + 展示 `eval_report.html` 与 `DRC=0` 复检证据，发布 `#嘉立创EDA AI生态热身赛` 参赛帖。

---

## 六、新对话一键启动指令（可直接复制发给新会话）

```text
请先阅读 docs/HANDOFF.md（以及本地 out/HANDOFF.md，如有）和 .agents/skills/zhibu-layout/SKILL.md，完整接手 智布 Layout（ZonePilot / zhibu-layout）项目。
读完后请先简短汇报当前仓库状态，然后严格按照 SKILL.md 的 Step 0 → Step 5 全流程（绝不跳过 Step 1 工艺确认、Step 2 L3_FALLBACK 汇报、Step 3 现场编写零坐标规划和 Step 5 看图审板迭代）帮我从嘉立创云端选一块原理图开始实战画板！
```
