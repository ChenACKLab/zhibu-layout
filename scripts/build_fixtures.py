"""Build genuine, reproducible JLCEDA Pro (.eprj3) benchmark fixtures using real online LCSC library parts.

Usage:
    python scripts/build_fixtures.py --case case_1_usb_uart_power
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.bridge.lceda_cli import LcedaCli, discover_allowed_project_roots
from src.bridge.units import mm_to_mil

FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"

# Each fixture defines:
# - board size (mm), copper layer count (2 or 4), corner M3 mounting holes
# - components with real LCSC IDs, schematic cluster coordinates (sch_x, sch_y),
#   pin->net mapping, and deliberately unoptimized initial PCB pose (mm)
FIXTURE_SPECS: dict[str, dict[str, Any]] = {
    "case_1_usb_uart_power": {
        "description": "开源 USB-C 转 TTL (CH340C) + AMS1117-3.3 稳压基准板（2层板，46x34mm，4xM3安装孔）",
        "copper_layers": 2,
        "board_width_mm": 46.0,
        "board_height_mm": 34.0,
        "mounting_holes_mm": [
            {"name": "H1", "x_mm": 3.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H2", "x_mm": 42.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H3", "x_mm": 42.5, "y_mm": 30.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H4", "x_mm": 3.5, "y_mm": 30.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
        ],
        "diff_pairs": [
            {"name": "USB_DIFF", "pos": "USB_DP", "neg": "USB_DM"},
        ],
        "components": [
            # Cluster 1 (Left in schematic): USB-C Input & CC pull-downs
            {
                "designator": "J1", "lcsc": "C2765186", "sch_x": 150, "sch_y": 500,
                "init_pcb": {"x_mm": 23.0, "y_mm": 17.0, "rot": 90, "layer": 1},
                "pins": {
                    "A1B12": "GND", "B1A12": "GND", "13": "GND", "14": "GND",
                    "A4B9": "VBUS", "B4A9": "VBUS",
                    "A5": "CC1", "B5": "CC2",
                    "A6": "USB_DP", "B6": "USB_DP",
                    "A7": "USB_DM", "B7": "USB_DM",
                },
            },
            {
                "designator": "R1", "lcsc": "C25905", "sch_x": 120, "sch_y": 320,
                "init_pcb": {"x_mm": 35.0, "y_mm": 25.0, "rot": 0, "layer": 1},
                "pins": {"1": "CC1", "2": "GND"},
            },
            {
                "designator": "R2", "lcsc": "C25905", "sch_x": 200, "sch_y": 320,
                "init_pcb": {"x_mm": 35.0, "y_mm": 21.0, "rot": 0, "layer": 1},
                "pins": {"1": "CC2", "2": "GND"},
            },
            # Cluster 2 (Bottom-left in schematic): 5V -> 3.3V LDO Power Block
            {
                "designator": "U1", "lcsc": "C6186", "sch_x": 160, "sch_y": 140,
                "init_pcb": {"x_mm": 30.0, "y_mm": 10.0, "rot": 180, "layer": 1},
                "pins": {"1": "GND", "2": "3V3", "3": "VBUS", "4": "3V3"},
            },
            {
                "designator": "C1", "lcsc": "C15850", "sch_x": 80, "sch_y": 140,
                "init_pcb": {"x_mm": 10.0, "y_mm": 26.0, "rot": 0, "layer": 1},
                "pins": {"1": "VBUS", "2": "GND"},
            },
            {
                "designator": "C2", "lcsc": "C15850", "sch_x": 240, "sch_y": 140,
                "init_pcb": {"x_mm": 14.0, "y_mm": 26.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # Cluster 3 (Center in schematic): CH340C USB-UART Core + Decoupling
            {
                "designator": "U2", "lcsc": "C84681", "sch_x": 650, "sch_y": 420,
                "init_pcb": {"x_mm": 14.0, "y_mm": 12.0, "rot": 0, "layer": 1},
                "pins": {
                    "1": "GND", "2": "UART_TXD", "3": "UART_RXD",
                    "4": "3V3", "5": "USB_DP", "6": "USB_DM", "16": "3V3",
                },
            },
            {
                "designator": "C3", "lcsc": "C14663", "sch_x": 600, "sch_y": 240,
                "init_pcb": {"x_mm": 38.0, "y_mm": 8.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            {
                "designator": "C4", "lcsc": "C14663", "sch_x": 700, "sch_y": 240,
                "init_pcb": {"x_mm": 38.0, "y_mm": 13.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # Cluster 4 (Right in schematic): Output Header & Status LEDs
            {
                "designator": "J2", "lcsc": "C54620387", "sch_x": 1150, "sch_y": 460,
                "init_pcb": {"x_mm": 23.0, "y_mm": 26.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND", "3": "UART_TXD", "4": "UART_RXD"},
            },
            {
                "designator": "R3", "lcsc": "C21190", "sch_x": 1100, "sch_y": 220,
                "init_pcb": {"x_mm": 18.0, "y_mm": 6.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "LED_PWR_A"},
            },
            {
                "designator": "LED1", "lcsc": "C2286", "sch_x": 1180, "sch_y": 220,
                "init_pcb": {"x_mm": 23.0, "y_mm": 6.0, "rot": 0, "layer": 1},
                "pins": {"1": "LED_PWR_A", "2": "GND"},
            },
            {
                "designator": "R4", "lcsc": "C21190", "sch_x": 1100, "sch_y": 140,
                "init_pcb": {"x_mm": 28.0, "y_mm": 26.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "LED_TX_A"},
            },
            {
                "designator": "LED2", "lcsc": "C72043", "sch_x": 1180, "sch_y": 140,
                "init_pcb": {"x_mm": 32.0, "y_mm": 26.0, "rot": 0, "layer": 1},
                "pins": {"2": "LED_TX_A", "1": "UART_TXD"},
            },
        ],
    },
    "case_2_stm32_minsys": {
        "description": "开源 STM32F103C8T6 最小系统核心板（2层板，54x40mm，16MHz晶振+多路去耦+复位按键+SWD排针+4xM3安装孔）",
        "copper_layers": 2,
        "board_width_mm": 54.0,
        "board_height_mm": 40.0,
        "mounting_holes_mm": [
            {"name": "H1", "x_mm": 3.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H2", "x_mm": 50.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H3", "x_mm": 50.5, "y_mm": 36.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H4", "x_mm": 3.5, "y_mm": 36.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
        ],
        "diff_pairs": [],
        "components": [
            # Power Input & LDO Cluster (Left)
            {
                "designator": "J1", "lcsc": "C124375", "sch_x": 120, "sch_y": 500,
                "init_pcb": {"x_mm": 26.0, "y_mm": 20.0, "rot": 0, "layer": 1},
                "pins": {"1": "VIN", "2": "GND"},
            },
            {
                "designator": "U2", "lcsc": "C82942", "sch_x": 220, "sch_y": 420,
                "init_pcb": {"x_mm": 40.0, "y_mm": 30.0, "rot": 180, "layer": 1},
                "pins": {"1": "VIN", "2": "GND", "3": "VIN", "5": "3V3"},
            },
            {
                "designator": "C1", "lcsc": "C15850", "sch_x": 160, "sch_y": 300,
                "init_pcb": {"x_mm": 12.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "VIN", "2": "GND"},
            },
            {
                "designator": "C2", "lcsc": "C15850", "sch_x": 260, "sch_y": 300,
                "init_pcb": {"x_mm": 16.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # Core STM32F103C8T6 + Multi-rail Decoupling (Center)
            {
                "designator": "U1", "lcsc": "C8734", "sch_x": 650, "sch_y": 440,
                "init_pcb": {"x_mm": 18.0, "y_mm": 14.0, "rot": 0, "layer": 1},
                "pins": {
                    "1": "3V3", "2": "LED_USR_K", "5": "OSC_IN", "6": "OSC_OUT",
                    "7": "NRST", "8": "GND", "9": "3V3", "23": "GND", "24": "3V3",
                    "34": "SWDIO", "35": "GND", "36": "3V3", "37": "SWCLK",
                    "44": "BOOT0", "47": "GND", "48": "3V3",
                },
            },
            {
                "designator": "C3", "lcsc": "C14663", "sch_x": 580, "sch_y": 220,
                "init_pcb": {"x_mm": 44.0, "y_mm": 10.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            {
                "designator": "C4", "lcsc": "C14663", "sch_x": 650, "sch_y": 220,
                "init_pcb": {"x_mm": 44.0, "y_mm": 15.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            {
                "designator": "C5", "lcsc": "C14663", "sch_x": 720, "sch_y": 220,
                "init_pcb": {"x_mm": 44.0, "y_mm": 20.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # HSE 16MHz Crystal + 22pF Load Caps Cluster (Top Center)
            {
                "designator": "Y1", "lcsc": "C13738", "sch_x": 640, "sch_y": 680,
                "init_pcb": {"x_mm": 10.0, "y_mm": 10.0, "rot": 0, "layer": 1},
                "pins": {"1": "OSC_IN", "3": "OSC_OUT", "2": "GND", "4": "GND"},
            },
            {
                "designator": "C6", "lcsc": "C1653", "sch_x": 580, "sch_y": 740,
                "init_pcb": {"x_mm": 35.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "OSC_IN", "2": "GND"},
            },
            {
                "designator": "C7", "lcsc": "C1653", "sch_x": 700, "sch_y": 740,
                "init_pcb": {"x_mm": 39.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "OSC_OUT", "2": "GND"},
            },
            # Reset Button, Pull-up/down & SWD Header + LED (Right)
            {
                "designator": "SW1", "lcsc": "C318884", "sch_x": 1050, "sch_y": 540,
                "init_pcb": {"x_mm": 26.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "NRST", "3": "GND"},
            },
            {
                "designator": "R1", "lcsc": "C25804", "sch_x": 1120, "sch_y": 540,
                "init_pcb": {"x_mm": 20.0, "y_mm": 32.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "NRST"},
            },
            {
                "designator": "R2", "lcsc": "C25804", "sch_x": 1120, "sch_y": 460,
                "init_pcb": {"x_mm": 24.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "BOOT0", "2": "GND"},
            },
            {
                "designator": "J2", "lcsc": "C54620387", "sch_x": 1120, "sch_y": 320,
                "init_pcb": {"x_mm": 30.0, "y_mm": 20.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "SWDIO", "3": "SWCLK", "4": "GND"},
            },
            {
                "designator": "R3", "lcsc": "C21190", "sch_x": 1060, "sch_y": 180,
                "init_pcb": {"x_mm": 16.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "LED_USR_A"},
            },
            {
                "designator": "LED1", "lcsc": "C72043", "sch_x": 1140, "sch_y": 180,
                "init_pcb": {"x_mm": 20.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"2": "LED_USR_A", "1": "LED_USR_K"},
            },
        ],
    },
    "case_3_multilayer_dual_side": {
        "description": "4层高密度双面贴片混装信号板（ME6211+LM358模拟前端+NE555P通孔脉冲源，40x30mm，4xM3安装孔，验证双面合法化/THT避让/4层铺铜/L3降级）",
        "copper_layers": 4,
        "board_width_mm": 40.0,
        "board_height_mm": 30.0,
        "mounting_holes_mm": [
            {"name": "H1", "x_mm": 3.2, "y_mm": 3.2, "drill_mm": 3.0, "pad_mm": 5.2, "net": "GND"},
            {"name": "H2", "x_mm": 36.8, "y_mm": 3.2, "drill_mm": 3.0, "pad_mm": 5.2, "net": "GND"},
            {"name": "H3", "x_mm": 36.8, "y_mm": 26.8, "drill_mm": 3.0, "pad_mm": 5.2, "net": "GND"},
            {"name": "H4", "x_mm": 3.2, "y_mm": 26.8, "drill_mm": 3.0, "pad_mm": 5.2, "net": "GND"},
        ],
        "diff_pairs": [],
        "components": [
            # Power Input + ME6211 3.3V LDO (Left)
            {
                "designator": "J1", "lcsc": "C124375", "sch_x": 120, "sch_y": 460,
                "init_pcb": {"x_mm": 20.0, "y_mm": 15.0, "rot": 0, "layer": 1},
                "pins": {"1": "VIN", "2": "GND"},
            },
            {
                "designator": "U1", "lcsc": "C82942", "sch_x": 220, "sch_y": 380,
                "init_pcb": {"x_mm": 28.0, "y_mm": 22.0, "rot": 0, "layer": 1},
                "pins": {"1": "VIN", "2": "GND", "3": "VIN", "5": "3V3"},
            },
            {
                "designator": "C1", "lcsc": "C15850", "sch_x": 160, "sch_y": 260,
                "init_pcb": {"x_mm": 10.0, "y_mm": 22.0, "rot": 0, "layer": 1},
                "pins": {"1": "VIN", "2": "GND"},
            },
            {
                "designator": "C2", "lcsc": "C15850", "sch_x": 260, "sch_y": 260,
                "init_pcb": {"x_mm": 14.0, "y_mm": 22.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # NE555P THT Pulse Generator (Center — unindexed in L2 -> triggers L3_FALLBACK + THT cross-side avoidance!)
            {
                "designator": "U2", "lcsc": "C46749", "sch_x": 620, "sch_y": 420,
                "init_pcb": {"x_mm": 14.0, "y_mm": 12.0, "rot": 0, "layer": 1},
                "pins": {
                    "1": "GND", "2": "N555_TRIG", "3": "PWM_OUT", "4": "3V3",
                    "5": "N555_CONT", "6": "N555_TRIG", "7": "N555_DISCH", "8": "3V3",
                },
            },
            {
                "designator": "R1", "lcsc": "C21190", "sch_x": 560, "sch_y": 260,
                "init_pcb": {"x_mm": 30.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "N555_DISCH"},
            },
            {
                "designator": "R2", "lcsc": "C25804", "sch_x": 640, "sch_y": 260,
                "init_pcb": {"x_mm": 30.0, "y_mm": 12.0, "rot": 0, "layer": 1},
                "pins": {"1": "N555_DISCH", "2": "N555_TRIG"},
            },
            {
                "designator": "C3", "lcsc": "C14663", "sch_x": 580, "sch_y": 180,
                "init_pcb": {"x_mm": 32.0, "y_mm": 16.0, "rot": 0, "layer": 1},
                "pins": {"1": "N555_CONT", "2": "GND"},
            },
            {
                "designator": "C4", "lcsc": "C14663", "sch_x": 660, "sch_y": 180,
                "init_pcb": {"x_mm": 32.0, "y_mm": 20.0, "rot": 0, "layer": 1},
                "pins": {"1": "N555_TRIG", "2": "GND"},
            },
            # LM358 Analog RC Filter + Dual Buffer (Right-Center — hits L2_DATASHEET + backside BOTTOM decoupling!)
            {
                "designator": "U3", "lcsc": "C7950", "sch_x": 1020, "sch_y": 420,
                "init_pcb": {"x_mm": 24.0, "y_mm": 12.0, "rot": 0, "layer": 1},
                "pins": {
                    "1": "AOUT_BUF", "2": "AOUT_BUF", "3": "AIN_FILT", "4": "GND",
                    "5": "AOUT_BUF", "6": "AOUT_2", "7": "AOUT_2", "8": "3V3",
                },
            },
            {
                "designator": "R3", "lcsc": "C25804", "sch_x": 960, "sch_y": 280,
                "init_pcb": {"x_mm": 12.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "PWM_OUT", "2": "AIN_FILT"},
            },
            {
                "designator": "C5", "lcsc": "C14663", "sch_x": 1040, "sch_y": 280,
                "init_pcb": {"x_mm": 16.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "AIN_FILT", "2": "GND"},
            },
            {
                "designator": "C6", "lcsc": "C14663", "sch_x": 1100, "sch_y": 280,
                "init_pcb": {"x_mm": 20.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # Output Header & Power LED (Right)
            {
                "designator": "J2", "lcsc": "C54620387", "sch_x": 1350, "sch_y": 420,
                "init_pcb": {"x_mm": 20.0, "y_mm": 24.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND", "3": "PWM_OUT", "4": "AOUT_BUF"},
            },
            {
                "designator": "R4", "lcsc": "C21190", "sch_x": 1320, "sch_y": 220,
                "init_pcb": {"x_mm": 25.0, "y_mm": 24.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "LED_PWR_A"},
            },
            {
                "designator": "LED1", "lcsc": "C2286", "sch_x": 1400, "sch_y": 220,
                "init_pcb": {"x_mm": 28.0, "y_mm": 24.0, "rot": 0, "layer": 1},
                "pins": {"1": "LED_PWR_A", "2": "GND"},
            },
        ],
    },
    "case_4_typec_fuse_power": {
        "description": "高电流 Type-C 供电防护与串口板（2层板，52x36mm，USB ESD/TVS USBLC6-2SC6 + 1206 2A PTC自恢复保险丝 + AMS1117-3.3 + CH340C + 5V大电流输出口 + 4xM3安装孔）",
        "copper_layers": 2,
        "board_width_mm": 52.0,
        "board_height_mm": 36.0,
        "mounting_holes_mm": [
            {"name": "H1", "x_mm": 3.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H2", "x_mm": 48.5, "y_mm": 3.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H3", "x_mm": 48.5, "y_mm": 32.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
            {"name": "H4", "x_mm": 3.5, "y_mm": 32.5, "drill_mm": 3.2, "pad_mm": 5.5, "net": "GND"},
        ],
        "diff_pairs": [
            {"name": "USB_DIFF", "pos": "USB_DP", "neg": "USB_DM"},
        ],
        "components": [
            # Cluster 1 (Left): USB-C Input, CC Pull-Downs, ESD/TVS & 1206 2A PTC Fuse
            {
                "designator": "J1", "lcsc": "C2765186", "sch_x": 120, "sch_y": 540,
                "init_pcb": {"x_mm": 26.0, "y_mm": 18.0, "rot": 90, "layer": 1},
                "pins": {
                    "A1B12": "GND", "B1A12": "GND", "13": "GND", "14": "GND",
                    "A4B9": "VBUS", "B4A9": "VBUS",
                    "A5": "CC1", "B5": "CC2",
                    "A6": "USB_DP", "B6": "USB_DP",
                    "A7": "USB_DM", "B7": "USB_DM",
                },
            },
            {
                "designator": "R1", "lcsc": "C25905", "sch_x": 100, "sch_y": 360,
                "init_pcb": {"x_mm": 38.0, "y_mm": 28.0, "rot": 0, "layer": 1},
                "pins": {"1": "CC1", "2": "GND"},
            },
            {
                "designator": "R2", "lcsc": "C25905", "sch_x": 180, "sch_y": 360,
                "init_pcb": {"x_mm": 38.0, "y_mm": 24.0, "rot": 0, "layer": 1},
                "pins": {"1": "CC2", "2": "GND"},
            },
            {
                "designator": "D1", "lcsc": "C7519", "sch_x": 320, "sch_y": 540,
                "init_pcb": {"x_mm": 40.0, "y_mm": 14.0, "rot": 180, "layer": 1},
                "pins": {
                    "1": "USB_DP", "2": "GND", "3": "USB_DM",
                    "4": "USB_DM", "5": "VBUS", "6": "USB_DP",
                },
            },
            {
                "designator": "F1", "lcsc": "C883135", "sch_x": 280, "sch_y": 240,
                "init_pcb": {"x_mm": 42.0, "y_mm": 8.0, "rot": 90, "layer": 1},
                "pins": {"1": "VBUS", "2": "VBUS_PROT"},
            },
            # Cluster 2 (Bottom-Left): Protected 5V Rail -> AMS1117-3.3 LDO & 5V High-Current Aux Output
            {
                "designator": "C1", "lcsc": "C15850", "sch_x": 420, "sch_y": 200,
                "init_pcb": {"x_mm": 12.0, "y_mm": 28.0, "rot": 0, "layer": 1},
                "pins": {"1": "VBUS_PROT", "2": "GND"},
            },
            {
                "designator": "U1", "lcsc": "C6186", "sch_x": 540, "sch_y": 200,
                "init_pcb": {"x_mm": 32.0, "y_mm": 10.0, "rot": 180, "layer": 1},
                "pins": {"1": "GND", "2": "3V3", "3": "VBUS_PROT", "4": "3V3"},
            },
            {
                "designator": "C2", "lcsc": "C15850", "sch_x": 660, "sch_y": 200,
                "init_pcb": {"x_mm": 16.0, "y_mm": 28.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            {
                "designator": "J3", "lcsc": "C124375", "sch_x": 440, "sch_y": 80,
                "init_pcb": {"x_mm": 22.0, "y_mm": 28.0, "rot": 0, "layer": 1},
                "pins": {"1": "VBUS_PROT", "2": "GND"},
            },
            # Cluster 3 (Center): CH340C USB-UART Core + Decoupling
            {
                "designator": "U2", "lcsc": "C84681", "sch_x": 760, "sch_y": 500,
                "init_pcb": {"x_mm": 15.0, "y_mm": 14.0, "rot": 0, "layer": 1},
                "pins": {
                    "1": "GND", "2": "UART_TXD", "3": "UART_RXD",
                    "4": "3V3", "5": "USB_DP", "6": "USB_DM", "16": "3V3",
                },
            },
            {
                "designator": "C3", "lcsc": "C14663", "sch_x": 700, "sch_y": 340,
                "init_pcb": {"x_mm": 44.0, "y_mm": 18.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            {
                "designator": "C4", "lcsc": "C14663", "sch_x": 820, "sch_y": 340,
                "init_pcb": {"x_mm": 44.0, "y_mm": 23.0, "rot": 90, "layer": 1},
                "pins": {"1": "3V3", "2": "GND"},
            },
            # Cluster 4 (Right): UART Header & Power LED
            {
                "designator": "J2", "lcsc": "C54620387", "sch_x": 1160, "sch_y": 500,
                "init_pcb": {"x_mm": 28.0, "y_mm": 28.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "GND", "3": "UART_TXD", "4": "UART_RXD"},
            },
            {
                "designator": "R3", "lcsc": "C21190", "sch_x": 1120, "sch_y": 260,
                "init_pcb": {"x_mm": 20.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "3V3", "2": "LED_PWR_A"},
            },
            {
                "designator": "LED1", "lcsc": "C2286", "sch_x": 1200, "sch_y": 260,
                "init_pcb": {"x_mm": 25.0, "y_mm": 8.0, "rot": 0, "layer": 1},
                "pins": {"1": "LED_PWR_A", "2": "GND"},
            },
        ],
    },
}

BUILD_JS = r"""
const spec = __CLI__.args.spec;
let proj = null;
for (let attempt = 0; attempt < 30; attempt++) {
  await eda.dmt_Project.waitForReady(undefined, 5000);
  proj = await eda.dmt_Project.getCurrentProjectInfo();
  if (proj && proj.uuid) break;
  await new Promise((r) => setTimeout(r, 500));
}
if (!proj || !proj.uuid) throw new Error('No active project loaded after 15s');
await eda.dmt_Project.waitForReady(proj.uuid, 30000);

// 1. Wait briefly for auto-initialized Board1; if still empty, create one; deduplicate if multiple
await new Promise((r) => setTimeout(r, 1500));
let schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
let pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
if (!schs.length || !pcbs.length) {
  await eda.dmt_Board.createBoard();
  await new Promise((r) => setTimeout(r, 1500));
  await eda.dmt_Project.waitForReady(proj.uuid, 30000);
  schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
}
const allBoards = (await eda.dmt_Board.getAllBoardsInfo()) || [];
if (allBoards.length > 1) {
  for (const extra of allBoards.slice(1)) {
    try { await eda.dmt_Board.deleteBoard(extra.name); } catch (_) {}
  }
  await eda.dmt_Project.waitForReady(proj.uuid, 30000);
  schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  pcbs = (await eda.dmt_Pcb.getAllPcbsInfo()) || [];
}
if (!schs.length || !pcbs.length) throw new Error('Failed to obtain paired schematic and PCB');

let sch = schs[0];
const pcb = pcbs[0];
const boardName = pcb.parentBoardName || (allBoards[0] && allBoards[0].name) || 'Board1';
// Ensure schematic name is strictly unique inside project
if (schs.filter((s) => s.name === sch.name).length > 1) {
  await eda.dmt_Schematic.modifySchematicName(sch.uuid, 'MainSchematic');
  await eda.dmt_Project.waitForReady(proj.uuid, 30000);
  schs = (await eda.dmt_Schematic.getAllSchematicsInfo()) || [];
  sch = schs.find((s) => s.uuid === sch.uuid) || schs[0];
}
const page = sch.page[0];
const identity = { projectId: proj.uuid, schematicName: sch.name, pageName: page.name };

// 2. Place schematic components using real online LCSC library + wire net stubs
const placedSch = [];
const wireErrors = [];
const leadLen = 25;

for (const c of spec.components) {
  const devs = await eda.lib_Device.getByLcscIds(c.lcsc);
  const dev = Array.isArray(devs) ? devs[0] : devs;
  if (!dev) throw new Error(`LCSC device not found online: ${c.lcsc} (${c.designator})`);

  const addRes = await eda.sch_SourcePrimitiveComponent.add({
    ...identity,
    libraryUuid: dev.libraryUuid,
    name: dev.name,
    x: c.sch_x,
    y: c.sch_y,
    designator: c.designator,
  });
  if (!addRes || !addRes.ok) {
    throw new Error(`SCH add failed for ${c.designator}: ${JSON.stringify(addRes)}`);
  }
  const compId = addRes.value.primitiveId;
  const geomRes = await eda.sch_SourcePin.getGeometry({ ...identity, primitiveId: compId });
  if (!geomRes || !geomRes.ok) {
    throw new Error(`SCH getGeometry failed for ${c.designator}: ${JSON.stringify(geomRes)}`);
  }
  const pinsGeom = (geomRes.value && geomRes.value.pins) ? geomRes.value.pins : (Array.isArray(geomRes.value) ? geomRes.value : []);
  let wiredCount = 0;

  for (const pin of pinsGeom) {
    const pnum = String(pin.pinNumber);
    const netName = c.pins[pnum];
    if (!netName) continue;
    let dx = -leadLen, dy = 0;
    const side = String(pin.side || '').toLowerCase();
    if (side === 'right') { dx = leadLen; dy = 0; }
    else if (side === 'top') { dx = 0; dy = leadLen; }
    else if (side === 'bottom') { dx = 0; dy = -leadLen; }
    else if (side === 'left') { dx = -leadLen; dy = 0; }

    const wRes = await eda.sch_SourcePrimitiveWire.add({
      ...identity,
      line: [[pin.x, pin.y], [pin.x + dx, pin.y + dy]],
      net: netName,
    });
    if (!wRes || !wRes.ok) {
      wireErrors.push({ comp: c.designator, pin: pnum, net: netName, err: wRes });
    } else {
      wiredCount += 1;
    }
  }
  placedSch.push({ designator: c.designator, lcsc: c.lcsc, name: dev.name, wiredCount });
}

// Wait for schematic source data to persist and sync
const pRes = await eda.sch_SourceDocument.waitForPersistReady({ projectId: proj.uuid, timeoutMs: 60000 });
if (!pRes || !pRes.ok) throw new Error(`waitForPersistReady failed: ${JSON.stringify(pRes)}`);

// Open schematic once to ensure read-model consistency before PCB import
const schTab = await eda.dmt_EditorControl.openDocument(page.uuid);
if (schTab) await eda.dmt_EditorControl.waitForDocumentReady(schTab, 30000);
await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: 60000 });

// 3. Open and activate PCB, then force-import changes from Schematic
const pcbTab = await eda.dmt_EditorControl.openDocument(pcb.uuid);
if (pcbTab) {
  await eda.dmt_EditorControl.waitForDocumentReady(pcbTab, 30000);
  await eda.dmt_EditorControl.activateDocument(pcbTab);
}

const imported = await eda.pcb_Document.importChanges(sch.uuid, true);
await new Promise((r) => setTimeout(r, 2500));

// 4. Configure copper layer count
if (spec.copper_layers && spec.copper_layers !== 2) {
  await eda.pcb_Layer.setTheNumberOfCopperLayers(spec.copper_layers);
}

// 5. Draw board outline rectangle on BOARD_OUTLINE (layer 11)
// EasyEDA rect ['R', x, y_top, width, height, rot, radius] spans x..x+w, (y_top-height)..y_top
const wMil = spec.board_width_mil;
const hMil = spec.board_height_mil;
const outlinePoly = eda.pcb_MathPolygon.createPolygon(['R', 0, hMil, wMil, hMil, 0, 0]);
await eda.pcb_PrimitivePolyline.create('', 11, outlinePoly, 8, false);

// 6. Place M3 mounting holes as standalone multi-layer through-hole pads (layer 12 = MULTI)
for (const mh of spec.mounting_holes_mil || []) {
  await eda.pcb_PrimitivePad.create(
    12,
    mh.name,
    mh.x_mil,
    mh.y_mil,
    0,
    ['ELLIPSE', mh.pad_mil, mh.pad_mil],
    mh.net || '',
    ['ROUND', mh.drill_mil]
  );
}

// 7. Create differential pairs if specified
for (const dp of spec.diff_pairs || []) {
  try {
    await eda.pcb_Drc.createDifferentialPair(dp.name, dp.pos, dp.neg);
  } catch (_) {}
}

// 8. Move imported PCB components to initial messy poses
const pcbComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const initPoseMap = {};
for (const c of spec.components) initPoseMap[c.designator] = c.init_pcb_mil;

let movedCount = 0;
for (const pc of pcbComps) {
  const des = pc.getState_Designator ? pc.getState_Designator() : '';
  const pose = initPoseMap[des];
  if (pose) {
    await eda.pcb_PrimitiveComponent.modify(pc.getState_PrimitiveId(), {
      layer: pose.layer,
      x: pose.x_mil,
      y: pose.y_mil,
      rotation: pose.rot,
    });
    movedCount += 1;
  }
}

await eda.pcb_Document.save();
await new Promise((r) => setTimeout(r, 2000));

return {
  projectUuid: proj.uuid,
  boardName,
  imported,
  placedSchCount: placedSch.length,
  wireErrors,
  pcbCompCount: pcbComps.length,
  movedCount,
};
"""


def build_case(case_name: str, cli: LcedaCli) -> Path:
    if case_name not in FIXTURE_SPECS:
        raise ValueError(f"Unknown fixture case '{case_name}'. Choices: {list(FIXTURE_SPECS)}")

    spec = json.loads(json.dumps(FIXTURE_SPECS[case_name]))
    spec["board_width_mil"] = mm_to_mil(spec["board_width_mm"])
    spec["board_height_mil"] = mm_to_mil(spec["board_height_mm"])
    spec["mounting_holes_mil"] = [
        {
            "name": mh["name"],
            "x_mil": mm_to_mil(mh["x_mm"]),
            "y_mil": mm_to_mil(mh["y_mm"]),
            "drill_mil": mm_to_mil(mh["drill_mm"]),
            "pad_mil": mm_to_mil(mh["pad_mm"]),
            "net": mh.get("net", ""),
        }
        for mh in spec["mounting_holes_mm"]
    ]
    for c in spec["components"]:
        ip = c["init_pcb"]
        c["init_pcb_mil"] = {
            "x_mil": mm_to_mil(ip["x_mm"]),
            "y_mil": mm_to_mil(ip["y_mm"]),
            "rot": ip["rot"],
            "layer": ip["layer"],
        }

    roots = discover_allowed_project_roots()
    if not roots:
        raise RuntimeError("No JLCEDA Pro APP_PROJECT_DIR found.")
    projects_root = roots[0]

    # Clean any stale temp project with same name inside APP_PROJECT_DIR
    # Note: projectName only allows a-zA-Z0-9 and hyphen '-'
    temp_proj_name = f"zhibu-build-{case_name.replace('_', '-')}"
    temp_proj_dir = projects_root / temp_proj_name
    if temp_proj_dir.exists():
        shutil.rmtree(temp_proj_dir)

    # Step A: Create empty eprj3 project inside APP_PROJECT_DIR
    with cli.session(headless=True) as bare_sess:
        proj_uuid = cli.invoke_code(
            bare_sess.session_id,
            f"""
const uuid = await eda.dmt_Project.createProject(
  {json.dumps(temp_proj_name)},
  {json.dumps(temp_proj_name)},
  undefined,
  undefined,
  {json.dumps(spec["description"])},
  undefined,
  'eprj3'
);
await new Promise(r => setTimeout(r, 1000));
return uuid;
""",
            timeout_ms=30000,
        )
    if not proj_uuid:
        raise RuntimeError("dmt_Project.createProject returned empty uuid.")

    eprj3_file = temp_proj_dir / f"{temp_proj_name}.eprj3"
    if not eprj3_file.exists():
        cands = list(temp_proj_dir.glob("*.eprj3"))
        if not cands:
            raise RuntimeError(f"Expected .eprj3 manifest inside {temp_proj_dir}")
        eprj3_file = cands[0]

    # Step B: Populate schematic + sync to PCB + board outline + mounting holes + save
    try:
        with cli.session(eprj3_file, headless=True) as sess:
            result = cli.invoke_code(
                sess.session_id,
                BUILD_JS,
                args={"spec": spec},
                timeout_ms=120000,
            )
            print(f"[{case_name}] Build result:", json.dumps(result, ensure_ascii=False, indent=2))

        # Copy to tests/fixtures/<case_name>/ and rename manifest cleanly to <case_name>.eprj3
        out_dir = FIXTURES_DIR / case_name
        if out_dir.exists():
            shutil.rmtree(out_dir)
        shutil.copytree(temp_proj_dir, out_dir)
        old_manifest = out_dir / eprj3_file.name
        new_manifest = out_dir / f"{case_name}.eprj3"
        if old_manifest != new_manifest and old_manifest.exists():
            old_manifest.rename(new_manifest)
        return new_manifest
    finally:
        # Leave user's Documents/LCEDA-Pro/projects spotless
        shutil.rmtree(temp_proj_dir, ignore_errors=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build genuine JLCEDA Pro .eprj3 benchmark fixtures")
    parser.add_argument("--case", default="case_1_usb_uart_power", help="Case name or 'all'")
    args = parser.parse_args()

    cli = LcedaCli()
    targets = list(FIXTURE_SPECS) if args.case == "all" else [args.case]
    for name in targets:
        out_eprj3 = build_case(name, cli)
        print(f"Built fixture -> {out_eprj3}")


if __name__ == "__main__":
    main()
