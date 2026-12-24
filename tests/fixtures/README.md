# zhibu-layout 可运行基准测试案例集（Benchmark Fixtures）

本目录包含 **3 个梯度真实 `.eprj3` 测试工程**（均通过 [scripts/build_fixtures.py](../../scripts/build_fixtures.py) 在嘉立创EDA 专业版全在线模式下直接调用立创官方元件库 `lib_Device` 构建，包含真实原理图、完整网表、真实立创编号 `Cxxxx`、板框与安装孔，且故意设为未优化的初始凌乱布局态以检验 Agent 的工程纠偏能力）。

| 案例 | 目录 | 叠层 / 贴片模式 | 关键电路特征 | 预期量化结果 |
| :--- | :--- | :--- | :--- | :--- |
| **Case 1** | `case_1_usb_uart_power/` | 2 层板 / 单面贴片优先 | USB-C 16P (`C2765186`) + CH340C (`C84681`) + AMS1117-3.3 (`C6186`) + USB 差分对 + 4 颗去耦/滤波电容 + 1×4P 排针 + 双 LED + 4×M3 安装孔（46×34mm） | 14 颗器件全部零重叠/不越框/避安装孔；`J1`/`J2` 锁边朝外；`C3`/`C4` 吸附到 `U2` 电源脚 ≤ 3mm；DRC=0，未布通率=0% |
| **Case 2** | `case_2_stm32_minsys/` | 2 层板 / 含晶振紧耦合 | STM32F103C8T6 (`C8734`) + 16MHz 晶振 (`C13738`) + 22pF 负载电容 + USB-C + 多路 100nF 去耦 + 复位按键 + 排针 + L3 降级测试件 | 晶振+负载电容紧贴 `OSC_IN/OUT`；命中 L2 Datasheet 条款并产出 L3 显式降级清单；DRC=0 |
| **Case 3** | `case_3_multilayer_dual_side/` | 4 层板 / 双面贴片允许 | 4 层高密度混装板（THT+SMD 混装 + 模拟运放 LM358 + LDO ME6211 + USB-C + 安装孔禁布区） | 验证 TOP/BOTTOM 双面独立占位 + THT 跨面避让 + 4 层铺铜 + 多模型横评对比 |

## 复现命令

```powershell
# 单独测试模块 1 工程解析
python -m src.parser --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --out runs/case1_context.json

# 如需从头在线重生成基准 .eprj3 工程（需保持嘉立创EDA专业版在线模式）
python scripts/build_fixtures.py --case case_1_usb_uart_power
```
