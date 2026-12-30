# Engineering Profile Confirmation Guide

Use this reference during **Step 1** before calling `rules` / `place` / `pour-stitch` (or legacy `prepare` / `build` on simple 2L boards). Subjective hardware process preferences belong to the hardware engineer — never hardcode a single personal habit inside the planner.

## Five Preferences to Confirm

Run `zhibu-layout profile --show` first, then confirm these five items in one brief message:

| # | Parameter (`engineering_profile.yaml`) | Default (`standard_jlcpcb_1oz`) | Common Alternatives |
| :--- | :--- | :--- | :--- |
| 1 | **Copper Weight** (`electrical.copper_thickness_oz` / `inner_copper_thickness_oz`) | `1.0 oz` outer / `0.5 oz` inner | `2.0 oz` outer for high-current power boards |
| 2 | **Allowed Temp Rise ΔT** (`electrical.temp_rise_c`) | `10.0 °C` (conservative IPC-2152) | `20.0 °C` for compact / tighter traces |
| 3 | **Power Pad Connection** (`electrical.power_pad_connection`) | `auto_by_current` (`< 2A` thermal relief `0.30 mm` spoke; `≥ 2A` direct connect) | `thermal_relief` (easier hand soldering) or `direct_connect` (high current / low thermal resistance) |
| 4 | **Signal vs. Power Routing Order** (`routing_and_vias.power_routing_order`) | `after_signals` (high-speed diff/clock first via `route-pair`; remaining signals & outer-layer power via `route-native`) | `joint_with_class_rules` (route signals and power jointly by net class) |
| 5 | **Crystal Protection & Via Spec** (`routing_and_vias.*`) | `enable_crystal_protection: true`, profile default `0.305 / 0.61 mm` (`12/24 mil`, override for fine-pitch boards), `forbid_via_in_smd_pad: true` | Custom via drill/diameter (e.g. `0.20 / 0.40 mm` / `8/16 mil` for dense 4L QFN boards) |

## Compact Confirmation Prompt Template

> 当前将按默认工艺档案 `standard_jlcpcb_1oz` 执行：**外层 1oz / 内层 0.5oz、ΔT=10°C、功率焊盘按电流自动切换（<2A 十字热风 / ≥2A 全连接）、高速先走线后先信号再电源（`after_signals`）、开启晶振禁铺铜+包地孔围栏、档案默认过孔 12/24 mil 且禁 SMD 盘中孔（高密 4L 板可按工艺收紧至 8/16 mil）**。是否直接沿用，还是需要调整其中某项？

## Customizing Outside the Repository

If the engineer asks to change any item:
1. Run `zhibu-layout profile --init "<run_dir>/engineering_profile.yaml"`.
2. Edit only the requested keys in `<run_dir>/engineering_profile.yaml`.
3. Pass `--profile "<run_dir>/engineering_profile.yaml"` to `zhibu-layout rules`, `place`, `route-native`, `pour-stitch`, and `audit` (or legacy `prepare`/`build`).
4. In optional legacy `layout_plan.json`, leave `power_routing_order` omitted (`null`) so the engineer's profile remains authoritative.

## Explicit Opt-Out Rule

If the engineer explicitly states up front to use defaults without asking questions (e.g. "按默认工艺直接跑" / "pick sensible defaults and go fast"):
- Do **not** pause for confirmation.
- Still run `zhibu-layout profile --show` and report the exact applied defaults in your final summary so nothing is hidden.
