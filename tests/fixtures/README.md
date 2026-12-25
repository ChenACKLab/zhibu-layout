# zhibu-layout 可运行基准测试案例集（Benchmark Fixtures）

本目录包含 **4 个梯度真实 `.eprj3` 测试工程**（均通过 [scripts/build_fixtures.py](../../scripts/build_fixtures.py) 在嘉立创EDA 专业版全在线模式下直接调用立创官方元件库 `lib_Device` 构建，包含真实原理图、完整网表、真实立创编号 `Cxxxx`、板框与安装孔，且故意设为未优化的初始凌乱布局态以检验 Agent 的工程纠偏能力）。

| 案例 | 目录 | 叠层 / 贴片模式 | 关键电路特征 | 预期量化结果 |
| :--- | :--- | :--- | :--- | :--- |
| **Case 1** | `case_1_usb_uart_power/` | 2 层板 / 单面贴片优先 | USB-C 16P (`C2765186`) + CH340C (`C84681`) + AMS1117-3.3 (`C6186`) + USB 差分对 + 4 颗去耦/滤波电容 + 1×4P 排针 + 双 LED + 4×M3 安装孔（46×34mm） | 14 颗器件全部零重叠/不越框/避安装孔；`J1`/`J2` 锁边朝外；`C3`/`C4` 吸附到 `U2` 电源脚 ≤ 3mm；DRC=0，未布通率=0% |
| **Case 2** | `case_2_stm32_minsys/` | 2 层板 / 含晶振紧耦合 | STM32F103C8T6 (`C8734`) + 16MHz 晶振 (`C13738`) + 22pF 负载电容 + 5V 输入排针 + 多路 100nF 去耦 + 复位按键 + SWD 排针 + L3 降级测试件（54×40mm） | 晶振+负载电容紧贴 `OSC_IN/OUT`；晶振底部 0 跨线 + GND 过孔围栏；命中 L2 Datasheet 条款并产出 L3 显式降级清单；DRC=0 |
| **Case 3** | `case_3_multilayer_dual_side/` | 4 层板 / 双面贴片允许 | 4 层高密度混装板（NE555P THT + LM358 模拟前端 + ME6211 LDO + 4×M3 安装孔，40×30mm） | 验证 TOP/BOTTOM 双面独立占位 + THT 跨面避让 + 4 层铺铜（INNER_2 3V3 内电层 20H 内缩） + L3 降级；DRC=0 |
| **Case 4** | `case_4_typec_fuse_power/` | 2 层板 / 高电流防护链 | USB-C 16P (`C2765186`) + ST USB ESD/TVS (`C7519` USBLC6-2SC6) + 1206 2A PTC 自恢复保险丝 (`C883135`) + AMS1117-3.3 + CH340C + 5V 辅助大电流排针 `J3` + UART 排针 `J2` + 4×M3（52×36mm） | 验证 `J1→D1→U2` / `J1→F1→C1→U1` 有序防护链、≥2A `DIRECT_CONNECT` 全连接与局部高优先级电源铜皮、USB 差分 0.000mm 调谐、丝印零碰撞与排针脚位丝印；DRC=0 |

## 复现命令

```powershell
# 单独测试模块 1 工程解析
python -m src.parser --project tests/fixtures/case_1_usb_uart_power/case_1_usb_uart_power.eprj3 --out runs/case1_context.json

# 如需从头在线重生成基准 .eprj3 工程（需保持嘉立创EDA专业版在线模式）
python scripts/build_fixtures.py --case case_1_usb_uart_power
```
