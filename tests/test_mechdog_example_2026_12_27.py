# -*- coding: utf-8 -*-
"""Offline unit tests for the MechDog Appendix R IR replayer and 77-instance assembly."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "examples") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "examples"))

import mechdog_ir_replayer as md  # noqa: E402


def test_project_sketch_frame_maps_all_three_datums_and_handedness():
    f_front = md.project_sketch_frame(
        {"origin": [0.0, 0.0, 0.012], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    )
    assert f_front.plane == "xy"
    assert f_front.offset_mm == pytest.approx(12.0)
    assert f_front.same_normal is True
    assert f_front.map_dir(1) == "ccw"
    assert f_front.extrude_direction(False) == "normal"

    f_front_rev = md.project_sketch_frame(
        {"origin": [0.0, 0.0, 0.012], "xdir": [-1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    )
    assert f_front_rev.plane == "xy"
    assert f_front_rev.same_normal is False
    assert f_front_rev.map_dir(1) == "cw"
    assert f_front_rev.extrude_direction(False) == "reverse"
    assert f_front_rev.map_pt(0.01, 0.005) == pytest.approx((-10.0, 5.0))

    f_right = md.project_sketch_frame(
        {"origin": [0.04, 0.0, 0.0], "xdir": [0.0, 0.0, -1.0], "ydir": [0.0, 1.0, 0.0]}
    )
    assert f_right.plane == "yz"
    assert f_right.offset_mm == pytest.approx(40.0)
    assert f_right.same_normal is True

    f_top = md.project_sketch_frame(
        {"origin": [0.0, 0.015, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 0.0, 1.0]}
    )
    assert f_top.plane == "zx"
    assert f_top.offset_mm == pytest.approx(15.0)
    assert f_top.same_normal is False


def test_split_arc_if_needed_splits_major_arcs():
    segs = md._split_arc_if_needed((10.0, 0.0), (10.0 * math.cos(math.radians(200)), 10.0 * math.sin(math.radians(200))), (0.0, 0.0), "ccw")
    assert len(segs) == 2
    assert segs[0]["p2"] == segs[1]["p1"]
    assert segs[0]["direction"] == "ccw"
    assert segs[1]["direction"] == "ccw"

    small = md._split_arc_if_needed((10.0, 0.0), (0.0, 10.0), (0.0, 0.0), "ccw")
    assert len(small) == 1


def test_partition_loops_separates_circles_and_closed_polylines():
    sf = md.project_sketch_frame(
        {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    )
    ents = [
        {"kind": "circle", "cx": 0.01, "cy": 0.0, "diameter": 0.004},
        {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.005, "y2": 0.0},
        {"kind": "line", "x1": 0.005, "y1": 0.0, "x2": 0.005, "y2": 0.005},
        {"kind": "line", "x1": 0.005, "y1": 0.005, "x2": 0.0, "y2": 0.005},
        {"kind": "line", "x1": 0.0, "y1": 0.005, "x2": 0.0, "y2": 0.0},
        {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.02, "y2": 0.0, "construction": True},
    ]
    loops = md.partition_loops(ents, sf)
    assert len(loops) == 2
    assert sorted(len(lp) for lp in loops) == [1, 4]


def test_flatten_assembly_leaves_expands_nested_hcsr04_to_77_leaves():
    if not md.DEFAULT_SPEC_PATH.is_file():
        pytest.skip(
            f"Optional external MechDog spec file not bundled in MIT repo "
            f"(expected {md.DEFAULT_SPEC_PATH}; parser/replayer unit tests still run offline)"
        )
    spec = md.parse_mechdog_spec()
    assert len(spec["parts"]) == 21
    leaves = md.flatten_assembly_leaves(spec)
    assert len(leaves) == 77
    assert len({lf["part"] for lf in leaves}) == 21
    # Verify every composed rotation matrix is right-handed orthonormal (det ~ +1).
    for lf in leaves:
        t = lf["transform_13"]
        assert len(t) == 13
        det = (
            t[0] * (t[4] * t[8] - t[7] * t[5])
            - t[3] * (t[1] * t[8] - t[7] * t[2])
            + t[6] * (t[1] * t[5] - t[4] * t[2])
        )
        assert det == pytest.approx(1.0, abs=1e-4)


def test_mechdog_example_info_cli():
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "examples" / "08_mechdog_assembly.py"), "--info"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "21 unique parts" in proc.stdout
    assert "77 leaf instances" in proc.stdout
