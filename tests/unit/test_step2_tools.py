"""Unit tests for Step 2 formal exoskeleton tools: `route-native`, `pour-stitch`, and `route-pair` / `tune-pair`."""

from __future__ import annotations

import math

from shapely.geometry import Point

from src.engine.coupled_router import (
    BoardScene,
    pad_polygon_mil,
    route_coupled_pair,
    tune_pair_skew_in_scene,
)
from src.engine.native_route import build_native_route_config
from src.engine.pour_stitch import (
    plan_decoupling_and_stitch_gnd_vias,
    plan_epad_and_tvs_gnd_vias,
    plan_power_and_gnd_pours,
)
from tests.unit.test_exoskeleton_v3 import _make_dense_4l_usb3_context


def test_route_native_config_masks_inner1_and_keeps_power_on_outer_layers() -> None:
    ctx = _make_dense_4l_usb3_context()
    cfg = build_native_route_config(
        ctx,
        signal_via_cost=42,
        power_via_cost=28,
        skip_nets=["XTAL_X1", "XTAL_X2"],
    )
    ec = cfg["engineConfig"]
    layers_by_id = {l["id"]: l for l in ec["layers"]}
    assert layers_by_id[1]["use"] == "signal"
    assert layers_by_id[15]["use"] == "none"
    assert layers_by_id[16]["use"] == "signal"
    assert layers_by_id[2]["use"] == "signal"
    assert "pairClasses" not in ec
    assert "GND" in ec["skipNets"]
    assert "XTAL_X1" in ec["skipNets"]
    assert "P1_SSTX_P" in ec["skipNets"]
    assert "UP_DP" in ec["skipNets"]
    pwr_classes = [c for c in ec["classes"] if c["name"].startswith("PWR_")]
    assert pwr_classes and all(c["layers"] == [1, 2] for c in pwr_classes)
    assert all(c["viaCost"] == 28 for c in pwr_classes)
    low_cls = next(c for c in ec["classes"] if c["name"] == "LOW_SPEED_SIG")
    assert low_cls["viaCost"] == 42


def test_coupled_router_polygon_l_token_and_same_net_th_via_guard() -> None:
    poly = pad_polygon_mil({"x": 100.0, "y": 100.0, "rot": 0.0, "pad": ["POLYGON", [80, 80, "L", 120, 80, 120, 120, 80, 120]]})
    assert poly.area > 1000.0

    scene = BoardScene.from_live(
        {
            "comps": [
                {
                    "des": "J1", "x": 200, "y": 200, "rot": 0, "layer": 1,
                    "pins": [{"num": "B7", "net": "UP_DM", "x": 200, "y": 200, "rot": 0, "layer": 12, "pad": ["ELLIPSE", 24, 24], "hole": ["ROUND", 16]}],
                }
            ],
            "vias": [],
            "lines": [],
            "outlineMil": [[0, 0], [1000, 0], [1000, 800], [0, 800]],
        }
    )
    # Must refuse via inside same-net TH pad (Hole vs Hole DRC!)
    assert scene.via_clear("UP_DM", 200.0, 200.0, 16.0) is False
    # Safe 40 mil away must pass
    assert scene.via_clear("UP_DM", 240.0, 200.0, 16.0) is True


def test_coupled_router_strict_blocks_with_diagnosis_and_crossover_preserves_coupling() -> None:
    live = {
        "comps": [
            {
                "des": "A", "x": 200, "y": 400, "rot": 0, "layer": 1,
                "pins": [
                    {"num": "1", "net": "DP", "x": 200, "y": 390, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                    {"num": "2", "net": "DM", "x": 200, "y": 410, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                ],
            },
            {
                "des": "B", "x": 600, "y": 400, "rot": 0, "layer": 1,
                "pins": [
                    {"num": "1", "net": "DP", "x": 600, "y": 410, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                    {"num": "2", "net": "DM", "x": 600, "y": 390, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                ],
            },
        ],
        "vias": [],
        "lines": [],
        "outlineMil": [[0, 0], [900, 0], [900, 800], [0, 800]],
    }
    # 1) Polarity reversed with allow_crossover_via=False => strict explicit failure (NO silent fallback!)
    s1 = BoardScene.from_live(live)
    r_blk = route_coupled_pair(
        s1, "DP", "DM", (200, 390), (200, 410), (600, 410), (600, 390),
        allow_crossover_via=False, strict=True,
    )
    assert r_blk["ok"] is False and r_blk["mode"] == "BLOCKED_POLARITY_REVERSED"
    assert len(s1.segs) == 0

    # 2) Polarity reversed with allow_crossover_via=True => coupled trunk + symmetric 2-via underpass!
    s2 = BoardScene.from_live(live)
    r_ok = route_coupled_pair(
        s2, "DP", "DM", (200, 390), (200, 410), (600, 410), (600, 390),
        allow_crossover_via=True, strict=True,
    )
    assert r_ok["ok"] is True and r_ok["mode"].startswith("COUPLED_SWAP_L")
    assert len(s2.vias) == 2

    # 3) Skew tuner closes mismatch on shorter leg using 45° bump
    s2.add_seg("DP", 1, (600, 410), (640, 410), 5.0)
    tune = tune_pair_skew_in_scene(s2, "DP", "DM", target_skew_mil=4.0, width=5.0)
    assert tune["after_skew_mm"] < tune["before_skew_mm"]

    # 4) Solid obstacle wall across both layers => strict=True fails cleanly with zero committed junk
    wall_live = {
        **live,
        "comps": [
            {
                "des": "A", "x": 200, "y": 400, "rot": 0, "layer": 1,
                "pins": [
                    {"num": "1", "net": "DP", "x": 200, "y": 390, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                    {"num": "2", "net": "DM", "x": 200, "y": 410, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                ],
            },
            {
                "des": "B", "x": 600, "y": 400, "rot": 0, "layer": 1,
                "pins": [
                    {"num": "1", "net": "DP", "x": 600, "y": 390, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                    {"num": "2", "net": "DM", "x": 600, "y": 410, "rot": 0, "layer": 1, "pad": ["RECT", 12, 12]},
                ],
            },
        ],
        "lines": [
            {"net": "BLK", "layer": 1, "x1": 400, "y1": 20, "x2": 400, "y2": 780, "w": 30},
            {"net": "BLK", "layer": 2, "x1": 400, "y1": 20, "x2": 400, "y2": 780, "w": 30},
        ],
    }
    s3 = BoardScene.from_live(wall_live)
    before_segs = len(s3.segs)
    r_wall = route_coupled_pair(s3, "DP", "DM", (200, 390), (200, 410), (600, 390), (600, 410), strict=True)
    assert r_wall["ok"] is False and r_wall["mode"] == "BLOCKED_STRICT"
    assert len(s3.segs) == before_segs
    assert r_wall["blocker"] is not None and r_wall["blocker"]["net"] == "BLK"


def test_pour_stitch_places_epad_3x3_tvs_center_dec_vias_and_bottom_power_pours() -> None:
    ctx = _make_dense_4l_usb3_context()
    live = {
        "comps": [
            {
                "des": "U1", "x": 1600, "y": 800, "rot": 0, "layer": 1,
                "pins": [
                    {"num": "65", "net": "GND", "x": 1600, "y": 800, "rot": 0, "layer": 1, "pad": ["RECT", 210, 210]},
                    {"num": "1", "net": "+5V", "x": 1440, "y": 800, "rot": 0, "layer": 1, "pad": ["RECT", 10, 24]},
                ],
            },
            {
                "des": "D1", "x": 800, "y": 800, "rot": 0, "layer": 1,
                "pins": [{"num": "3", "net": "GND", "x": 800, "y": 800, "rot": 0, "layer": 1, "pad": ["RECT", 30, 24]}],
            },
            {
                "des": "C2", "x": 1200, "y": 800, "rot": 0, "layer": 1,
                "pins": [{"num": "2", "net": "GND", "x": 1200, "y": 800, "rot": 0, "layer": 1, "pad": ["RECT", 24, 24]}],
            },
        ],
        "vias": [],
        "lines": [
            # Thin +5V trace routed on 0.5oz INNER_2 => should trigger 1oz BOTTOM local copper pour!
            {"net": "+5V", "layer": 16, "x1": 1000, "y1": 800, "x2": 1440, "y2": 800, "w": 8.0},
        ],
        "outlineMil": [[0, 0], [3150, 0], [3150, 1575], [0, 1575]],
    }
    scene = BoardScene.from_live(live, context=ctx)
    e_stats = plan_epad_and_tvs_gnd_vias(scene)
    assert e_stats["epad_vias"] == 9
    assert e_stats["tvs_vias"] == 1

    d_stats = plan_decoupling_and_stitch_gnd_vias(scene, add_stitch_grid=True)
    assert d_stats["decoupling_vias"] >= 1
    assert d_stats["stitch_vias"] >= 1

    local_pours, gnd_pours, p_stats = plan_power_and_gnd_pours(scene, ctx)
    assert any(lp["net"] == "+5V" and lp["layer"] == 2 and lp["priority"] == 0 for lp in local_pours)
    assert sorted(gp["layer"] for gp in gnd_pours) == [1, 2, 15, 16]
    assert all(gp["priority"] == 1 for gp in gnd_pours)
    assert p_stats["power_pours"] >= 1

    # Verify EPAD 3x3 vias sit cleanly inside U1.65 and respect spacing
    epad_vias = [v for v in scene.vias if 1495 <= v["x"] <= 1705 and 695 <= v["y"] <= 905]
    assert len(epad_vias) == 9
    for i in range(len(epad_vias)):
        for j in range(i + 1, len(epad_vias)):
            assert math.hypot(epad_vias[i]["x"] - epad_vias[j]["x"], epad_vias[i]["y"] - epad_vias[j]["y"]) >= 27.0
