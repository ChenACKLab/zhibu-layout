# 智布 Layout（ZonePilot / `zhibu-layout`）

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 参赛赛道：嘉立创EDA「AI驱动硬件开发工具生态热身赛」（`2026-12-03` – `2027-02-12`）—— **AI Agent 赛道（参考方向 3：Layout 工程师 AI 助手）**  
> 开源协议：MIT License

**智布 Layout（ZonePilot / `zhibu-layout`）** 是一套与嘉立创官方 **`easyeda-cli` Skill** 互补协同的轻量级 **7 命令确定性硬件外骨骼**，面向 **嘉立创EDA 专业版 / EasyEDA Pro**（原生支持 `cloud:<uuid>`、`active`、`.epro2` 与本地 `.eprj3`），帮助 **Codex、Claude Code、Antigravity、Cursor、WorkBuddy、Gemini CLI、Cline** 等主流 AI Agent 在零额外 API Key 下更稳定地完成多层高速 PCB 布局、紧耦合差分路由、铺铜打孔、丝印整理与独立会话 DFM 审计。

---

## 一、与官方 `easyeda-cli` 的清晰分工（不做重复造轮子）

| 层级 | 负责方 | 职责边界 |
| :--- | :--- | :--- |
| **连接与画布操作层** | **官方 `easyeda-cli` Skill** | 客户端探测、在线/离线会话管理、`doc api` / `doc format` 查阅、`invoke --code-file` 增量改线与等长微调、`format validate` |
| **工程规则与布局外骨骼层** | **`zhibu-layout`（本项目）** | 计算叠层阻抗与 IPC-2152 载流（`rules`）、无碰撞初始摆放（`place`）、严格紧耦合差分路由（`route-pair`）、安全封装原生布线（`route-native`）、散热/回流地孔与分层铺铜（`pour-stitch`）、0 碰撞丝印整理（`silkscreen`）、只读独立会话物理审计（`audit`） |

**三条反黑盒铁律：**
1. **模型负责工程决策**：拓扑流经顺序、分区规划、层策略与遇阻取舍（移被动件 / 换层 / 调顺序）保留在 AI Agent 与工程师手中。
2. **外骨骼做无策略确定性几何与校验，遇阻大声报错**：差分路由默认 `strict=true` 禁止静默退化单端，遇阻精确返回 `{reason, blocker}` 与坐标；云端写操作强制显式 `--in-place` 或 `--clone-name`，杜绝静默复制垃圾副本。
3. **单一板卡补丁不进 `src/`**：任何新策略须在 ≥ 2 种不同板卡拓扑验证通过后再收编进工具。

---

## 二、V3 七命令外骨骼工作流

```mermaid
flowchart LR
    A["原生工程<br/>cloud / active / .epro2 / .eprj3"] --> R["1. rules (只读)<br/>叠层阻抗 / IPC-2152 / L3 降级"]
    R --> P["2. place (仅开局一次)<br/>Layer-48 真实外壳无碰撞摆放"]
    P --> RP["3. route-pair (strict)<br/>高速差分双线紧耦合路由"]
    RP --> RN["4. route-native<br/>安全 ULTRA_FAST (屏蔽内层 GND)"]
    RN --> PS["5. pour-stitch<br/>EPAD/TVS/退耦地孔 + 分层铺铜 + DRC 回滚"]
    PS --> S["6. silkscreen --in-place<br/>0 碰撞 / 0 倒置 / 去重"]
    S --> AU["7. audit (只读新会话)<br/>DRC / 分速率耦合率 / 坐标级修复单 + preview.png"]
    AU -->|"若有 actionable_fixes"| CLI["官方 easyeda-cli 原地手术修线 / 调等长"]
    CLI --> AU
```

| 命令 | 模式 | 作用 |
| :--- | :---: | :--- |
| `zhibu-layout doctor [--json]` | 只读 | 检查 Python、包资产与 `lceda-pro` / `easyeda-pro` ≥ 4.1.70 |
| `zhibu-layout cloud list \| active \| import` | 只读/导入 | 发现 `cloud:<uuid>` 工程或识别当前打开的桌面窗口 |
| `zhibu-layout profile [--show] [--init <path>]` | 只读/本地 | 查看或初始化可编辑 `engineering_profile.yaml` |
| `zhibu-layout rules (--project <p> \| --context <c>) --out-dir <d>` | **只读** | 零幻觉参数书：90/100/120Ω 叠层阻抗、IPC-2152 载流、大小退耦电容分级、AC 耦合电容对、晶振隔离与 `L3_FALLBACK` |
| `zhibu-layout place --project <p> (--in-place \| --clone-name <n>)` | 写入(受护) | 仅开局执行 0 碰撞摆放（不布线、不铺铜、不锁死器件） |
| `zhibu-layout route-pair --project <p> --in-place --edges-json <f>` | 写入(受护) | 严格紧耦合差分路由（默认禁静默退化单端；支持跨极性 2 过孔换位与 `POLYGON` 焊盘解析） |
| `zhibu-layout route-native --project <p> (--in-place \| --clone-name <n>)` | 写入(受护) | 安全封装嘉立创 `ULTRA_FAST`（屏蔽 `INNER_1` GND、可调 `viaCost`、默认外层 `1oz` 走电源） |
| `zhibu-layout pour-stitch --project <p> --in-place` | 写入(受护) | 主芯片 EPAD 散热孔、TVS 中心地孔、退耦回流孔、欠载电源底面 `1oz` 局域铜皮与多层 GND 铺铜（含 NPTH Live DRC 回滚） |
| `zhibu-layout silkscreen --project <p> (--in-place \| --clone-name <n>)` | 写入(受护) | 任意已布线板一键 0 碰撞 / 0 倒置 / 功能灯标去重丝印整理 |
| `zhibu-layout audit --project <p> --out-dir <d>` | **只读** | 独立新会话复检：原生 DRC、分速率差分紧耦合率（USB3/USB2）、大小容分级约束、`actionable_fixes` 与 `preview.png` |
| `zhibu-layout export --project <p> --out-dir <d>` | 只读导出 | `DRC=0` 门控导出 JLCPCB Gerber/BOM/CPL/STEP/iBOM/PDF 生产包 |

> 注：旧版 2 层一键兼容流水线（`prepare` → `validate-plan` → `build`）仍保持冻结可用，仅用于简单 2 层原型；高密与 4 层+ 工程统一使用上方 7 命令外骨骼 + 官方 `easyeda-cli`。此外，`route-pair --tune-skew-mm` 因旧实现会弹窗移位且未删除原线 ID，现已显式禁用以防重叠双线；等长微调请直接通过官方 `easyeda-cli` 原地完成。

---

## 三、目录结构

```text
zhibu-layout/
├── README.md                       # 项目说明、与官方 easyeda-cli 协同定位与赛事入口
├── AGENTS.md / CLAUDE.md           # Codex / Antigravity / Gemini CLI / WorkBuddy / Claude Code 入口
├── .agents/skills/zhibu-layout/    # 标准开放 Agent Skill（SKILL.md + 4 份按需 references/，单一事实来源）
├── .claude/skills/zhibu-layout/    # Claude Code 逐字节同步镜像（pytest 防漂移）
├── .cursor/rules/zhibu-layout.mdc  # Cursor 轻量规则入口
├── config/
│   ├── engineering_profile.yaml    # 工艺画像（铜厚/温升/焊盘连接/信号电源顺序/晶振保护/过孔与丝印）
│   └── models.yaml                 # 多厂商 API 模式配置模板
├── docs/
│   ├── ACCEPTANCE.md               # 赛事《目标验收表》与各里程碑实测记录
│   └── schemas/                    # 4 份冻结 JSON Schema 契约
├── rules/ & knowledge_base/        # L1 通用规范 + L2 本地手册摘录与开源索引
├── src/
│   ├── cli.py                      # 7 命令外骨骼 + 辅助命令 + 旧版 2L 兼容 CLI
│   ├── engine/                     # exoskeleton / coupled_router / native_route / pour_stitch / silkscreen / legalizer / power_calc / impedance_calc
│   ├── evaluator/                  # 独立新会话审计、分速率耦合率、分级退耦核验、Markdown/HTML 报告
│   ├── bridge/                     # lceda-pro / easyeda-pro 探测与安全 staging
│   ├── parser/ & knowledge/        # 工程解析 + 三级漏斗零幻觉检索
│   └── schemas/                    # Pydantic v2 契约模型
└── tests/
    ├── unit/                       # 121+ 项单元测试（含 Skill 包字节同步与步骤 2/3 工具测试）
    └── fixtures/                   # 6 个可运行历史 `.eprj3` 工程（V3 跨拓扑统一复测待收尾验收）
```

---

## 四、快速安装与自检

### 1. 前置条件
- **嘉立创EDA 专业版桌面客户端 V4.1.70+**（本机实测 `4.1.128`；支持全在线 `ONLINE` 与本地模式，**零 Java / 零 FreeRouting 依赖**）
- **Python 3.11+**

### 2. 安装与导入 Skill
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 复制 Skill 到全局目录（可选，供任意外部 PCB 工程目录唤起）
# Codex / Antigravity / Gemini CLI / Cursor: ~/.agents/skills/zhibu-layout
# Claude Code: ~/.claude/skills/zhibu-layout

# 环境自检 & 运行全量单元测试
zhibu-layout doctor
zhibu-layout profile --show
pytest -v
```

### 3. 常用命令示例（支持 `cloud:<uuid>`、`active`、`.epro2` 与本地 `.eprj3`）
```powershell
# 1) 只读工程参数书（零幻觉阻抗/载流/退耦分级/L3 降级）
zhibu-layout rules --project "<cloud:<uuid>|board.eprj3>" --out-dir "runs/board"

# 2) 开局无碰撞摆放（云端工程显式命名单副本，本地工程可 --in-place 或 --out-dir）
zhibu-layout place --project "<cloud:<uuid>|board.eprj3>" --clone-name "working-board" --out-dir "runs/board"

# 3) 紧耦合差分路由（edges.json 字段见 .agents/skills/zhibu-layout/references/edges-schema.md）
zhibu-layout route-pair --project "<working_ref>" --in-place --edges-json "runs/board/edges.json"

# 4) 原生 ULTRA_FAST 补全低速与外层电源 + 打孔铺铜 + 丝印清理
zhibu-layout route-native --project "<working_ref>" --in-place
zhibu-layout pour-stitch --project "<working_ref>" --in-place
zhibu-layout silkscreen --project "<working_ref>" --in-place

# 5) 独立新会话只读审计与可视化验收
zhibu-layout audit --project "<working_ref>" --out-dir "runs/board/audit_1"
```

---

## 五、实测基准

开发完成后将统一执行跨拓扑实测并补充可复现测试案例、量化对比表与演示视频，详见 [**docs/ACCEPTANCE.md**](docs/ACCEPTANCE.md)。

---

## 六、开源与参赛声明

- 本项目仓库仅包含通用工具源码、脱敏基准指标与开源工程夹具；个人云端 UUID、API Key、本地运行缓存（`out/`、`runs/`）均已通过 `.gitignore` 隔离。
- 欢迎通过 Issue / PR 反馈不同拓扑与器件封装的实测阻塞报告（`route_pair_report.json` / `audit_report.md`）。

> **#嘉立创EDA AI生态热身赛**
