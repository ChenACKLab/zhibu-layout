# `edges.json` Schema Reference (`zhibu-layout route-pair`)

Minimal caller-authored JSON schema specifying **which** differential pair segments to route, in **what order**, and on **which layers**. The model decides topology; `route-pair` performs policy-free twin-rail geometry and fails loudly (`strict: true`) when blocked.

## Top-Level Keys

| Key | Required | Type | Description |
| :--- | :---: | :--- | :--- |
| `edges` | Yes | `list[EdgeSpec]` | Ordered list of coupled pair hops to route sequentially |
| `bridges` | No | `list[BridgeSpec]` | Optional short single-segment jumpers (e.g., straight pad-to-pad links) committed before `edges` |

## `EdgeSpec` Fields

| Field | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `name` | No | `<p_net>/<n_net>` | Human-readable label shown in reports/blockers |
| `p_start` / `n_start` | Yes | — | `[designator, pin_number]` pair for source pads |
| `p_goal` / `n_goal` | Yes | — | `[designator, pin_number]` pair for destination pads |
| `width_mil` | No | `--width-mil` (`5.0`) | Trace width per leg (mil) — take from `engineering_rules.md` |
| `gap_mil` | No | `--gap-mil` (`5.0`) | Edge-to-edge pair gap (mil) — take from `engineering_rules.md` |
| `prefer_layer` | No | `1` | Preferred copper layer ID (`1` TOP, `2` BOTTOM, `16` INNER_2) |
| `allowed_layers` | No | `--layers` (`[1, 2]`) | Allowed layer IDs (never include a solid GND plane layer) |
| `allow_crossover_via` | No | `--no-crossover-via` (`true`) | Allow symmetric 2-via underpass when P/N polarity reverses |
| `strict` | No | `--allow-fallback` (`true`) | When `true`, abort leg with `{reason, blocker}` instead of falling back to uncoupled routing |

## `BridgeSpec` Fields

| Field | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `from` / `to` | Yes | — | `[designator, pin_number]` endpoints |
| `net` | No | `from` pad net | Explicit net name override |
| `layer` | No | `1` | Copper layer ID |
| `width_mil` | No | `--width-mil` (`5.0`) | Trace width (mil) |

## Minimal Skeleton (Schema Only)

```json
{
  "bridges": [
    { "from": ["<DES_A>", "<PIN>"], "to": ["<DES_B>", "<PIN>"], "layer": 1, "width_mil": 5.0 }
  ],
  "edges": [
    {
      "name": "<PAIR_HOP_NAME>",
      "p_start": ["<SRC_DES>", "<P_PIN>"],
      "n_start": ["<SRC_DES>", "<N_PIN>"],
      "p_goal": ["<DST_DES>", "<P_PIN>"],
      "n_goal": ["<DST_DES>", "<N_PIN>"],
      "prefer_layer": 1,
      "allowed_layers": [1, 2],
      "width_mil": 5.0,
      "gap_mil": 5.0,
      "allow_crossover_via": true,
      "strict": true
    }
  ]
}
```

> `--tune-skew-mm` is disabled on `route-pair` to prevent overlapping live copper tracks. Match skew in-place via official `easyeda-cli` after checking `audit_report.md`.
