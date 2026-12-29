# -*- coding: utf-8 -*-
"""Offline unit tests for the H-845 Stewart Platform (170-leaf-instance) example."""

from __future__ import annotations

import importlib.util
import math
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_SW_PATH = REPO_ROOT / "examples" / "stewart_ir_replayer.py"
_EX_PATH = REPO_ROOT / "examples" / "10_stewart_platform_assembly.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_stewart_metadata_and_color_tables() -> None:
    sw = _load_module("stewart_ir_replayer_test", _SW_PATH)
    ex = _load_module("stewart_showcase_test", _EX_PATH)

    assert len(sw.PART_ORDER) == 11
    assert set(sw.PART_GROUND_TRUTH.keys()) == {f"P{i:02d}" for i in range(1, 12)}
    assert set(ex.PART_COLORS_RGB.keys()) == {f"P{i:02d}" for i in range(1, 12)}
    assert sw.PIN_ASM_GROUND_TRUTH["leaf_count"] == 5
    assert sw.ASSEMBLY_GROUND_TRUTH["leaf_count"] == 170
    assert sw.ASSEMBLY_GROUND_TRUTH["top_level_count"] == 74
    assert sw.ASSEMBLY_GROUND_TRUTH["unique_parts"] == 11


def test_resolve_sketch_frame_synthesizes_datums() -> None:
    sw = _load_module("stewart_ir_replayer_frame_test", _SW_PATH)

    f_front = sw.resolve_sketch_frame({"ref": {"datum": "front", "offset": 0.02}})
    assert f_front["origin"] == pytest.approx([0.0, 0.0, 0.02])
    assert f_front["xdir"] == [1.0, 0.0, 0.0]
    assert f_front["ydir"] == [0.0, 1.0, 0.0]

    f_top = sw.resolve_sketch_frame({"ref": {"datum": "top", "offset": 0.04}})
    assert f_top["origin"] == pytest.approx([0.0, 0.04, 0.0])
    assert f_top["xdir"] == [1.0, 0.0, 0.0]
    assert f_top["ydir"] == [0.0, 0.0, -1.0]

    f_right = sw.resolve_sketch_frame({"ref": {"datum": "right", "offset": 0.016}})
    assert f_right["origin"] == pytest.approx([0.016, 0.0, 0.0])
    assert f_right["xdir"] == [0.0, 0.0, -1.0]
    assert f_right["ydir"] == [0.0, 1.0, 0.0]


def test_spline_points_and_up_to_surface_depth() -> None:
    sw = _load_module("stewart_ir_replayer_geom_test", _SW_PATH)
    md = _load_module("mechdog_ir_replayer_geom_test", REPO_ROOT / "examples" / "mechdog_ir_replayer.py")

    fr = sw.resolve_sketch_frame({"ref": {"datum": "top", "offset": 0.0166}})
    sf = md.project_sketch_frame(fr)
    depth_mm, direction = sw.compute_up_to_surface_depth_mm(
        sf, {"up_to": {"face": {"near": [0.0, 0.0083, 0.0], "normal": [0.0, 1.0, 0.0]}}}
    )
    assert math.isclose(depth_mm, 8.3, abs_tol=1e-4)
    assert direction in ("normal", "reverse")

    pts = sw.parse_flat_spline_points([-0.016, 0.0325, 0.0, 0.035, 0.016, 0.0325], sf)
    assert len(pts) == 3
    with pytest.raises(ValueError):
        sw.parse_flat_spline_points([0.0, 0.0, 1.0], sf)


def test_stewart_cli_info() -> None:
    proc = subprocess.run(
        [sys.executable, str(_EX_PATH), "--info"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "170 leaf instances" in proc.stdout
    assert "14,365 pairs" in proc.stdout


def test_stewart_ledger_parse_when_spec_available() -> None:
    sw = _load_module("stewart_ir_replayer_spec_test", _SW_PATH)
    spec_path = sw.find_default_spec_path()
    if spec_path is None:
        pytest.skip(f"Optional external spec not present: {sw.SPEC_FILENAME}")
    ledger = sw.parse_stewart_spec(spec_path)
    assert len(ledger["parts"]) == 11
    assert len(ledger["main_assembly"]["components"]) == 74
    pin_comps = [n for n in ledger["pin_assembly"]["nodes"] if n.get("type") == "component"]
    assert len(pin_comps) == 5
