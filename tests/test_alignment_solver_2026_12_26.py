# -*- coding: utf-8 -*-
"""Offline tests for the pure-math geometric alignment pose solver."""
from __future__ import annotations

import math

import pytest

from catia_mcp.alignment import solve_alignment
from catia_mcp.relative import mat_vec
from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer


def _world(pose, local_pt):
    v = mat_vec(pose["rotation_rows"], local_pt)
    return [v[i] + pose["translation"][i] for i in range(3)]


def test_mate_mode_makes_normals_anti_parallel_with_offset():
    res = solve_alignment(
        source_origin=[0, 0, 10],
        source_axis=[0, 0, 1],
        target_origin=[20, 30, 50],
        target_axis=[0, 0, 1],
        mode="mate",
        offset_mm=5.0,
    )
    assert res["determinant"] == pytest.approx(1.0, abs=1e-9)
    assert res["orthogonality_error"] < 1e-12
    assert res["axis_alignment_error_deg"] < 1e-9
    assert res["origin_residual_mm"] < 1e-9
    # source_axis [0,0,1] maps to -target_axis [0,0,-1]
    assert mat_vec(res["rotation_rows"], [0, 0, 1]) == pytest.approx([0, 0, -1], abs=1e-9)
    # source_origin [0,0,10] lands at [20, 30, 55]
    assert _world(res, [0, 0, 10]) == pytest.approx([20, 30, 55], abs=1e-9)
    # position_components stores column-major rotation + translation
    pc = res["position_components"]
    assert len(pc) == 12
    assert pc[9:12] == pytest.approx(res["translation"], abs=1e-9)


def test_align_and_coaxial_with_spin_and_secondary_roll_lock():
    res = solve_alignment(
        source_origin=[0, 0, 0],
        source_axis=[1, 0, 0],
        target_origin=[10, 0, 0],
        target_axis=[0, 0, 1],
        mode="coaxial",
        source_secondary=[0, 1, 0],
        target_secondary=[1, 0, 0],
        spin_deg=90.0,
    )
    assert mat_vec(res["rotation_rows"], [1, 0, 0]) == pytest.approx([0, 0, 1], abs=1e-9)
    # Secondary [0,1,0] locked to [1,0,0], then spun +90 deg around +Z -> [0,1,0]
    assert mat_vec(res["rotation_rows"], [0, 1, 0]) == pytest.approx([0, 1, 0], abs=1e-9)
    assert res["roll_locked"] is True
    assert _world(res, [0, 0, 0]) == pytest.approx([10, 0, 0], abs=1e-9)


def test_180_degree_flip_produces_proper_rotation():
    res = solve_alignment(
        source_origin=[0, 0, 0],
        source_axis=[0, 0, 1],
        target_origin=[0, 0, 0],
        target_axis=[0, 0, -1],
        mode="align",
    )
    assert res["determinant"] == pytest.approx(1.0, abs=1e-9)
    assert mat_vec(res["rotation_rows"], [0, 0, 1]) == pytest.approx([0, 0, -1], abs=1e-9)


def test_target_pose_transforms_local_target_into_world():
    # Reference rotated +90 deg around Z and shifted by (100, 0, 20)
    ref_pose = {
        "rotation_rows": [[0, -1, 0], [1, 0, 0], [0, 0, 1]],
        "translation": [100, 0, 20],
        "translation_unit": "mm",
    }
    res = solve_alignment(
        source_origin=[0, 0, 0],
        source_axis=[0, 0, 1],
        target_origin=[10, 0, 5],   # in world: (100, 10, 25)
        target_axis=[1, 0, 0],      # in world: (0, 1, 0)
        mode="align",
        offset_mm=3.0,              # in world: (100, 13, 25)
        target_pose=ref_pose,
    )
    assert res["target_axis_world"] == pytest.approx([0, 1, 0], abs=1e-9)
    assert _world(res, [0, 0, 0]) == pytest.approx([100, 13, 25], abs=1e-9)
    assert mat_vec(res["rotation_rows"], [0, 0, 1]) == pytest.approx([0, 1, 0], abs=1e-9)


def test_zero_axis_and_partial_secondary_are_rejected():
    with pytest.raises(ArgumentRejected):
        solve_alignment(
            source_origin=[0, 0, 0],
            source_axis=[0, 0, 0],
            target_origin=[0, 0, 0],
            target_axis=[0, 0, 1],
        )
    with pytest.raises(ArgumentRejected):
        solve_alignment(
            source_origin=[0, 0, 0],
            source_axis=[0, 0, 1],
            target_origin=[0, 0, 0],
            target_axis=[0, 0, 1],
            source_secondary=[1, 0, 0],
        )


def test_solve_alignment_runs_offline_through_server_gate():
    class _Refuse:
        def __init__(self):
            self.asked = 0

        def ensure_connected(self):
            self.asked += 1
            raise RuntimeError("MUST_NOT_CONNECT")

    srv = CATIAMCPServer()
    refuse = _Refuse()
    srv.connection = refuse
    srv.assembly_tools.conn = refuse

    result = srv._execute_tool("catia_solve_alignment", {
        "source_origin": [0, 0, 0],
        "source_axis": [0, 0, 1],
        "target_origin": [0, 0, 10],
        "target_axis": [0, 0, 1],
        "mode": "mate",
        "offset_mm": 2.0,
    })
    assert refuse.asked == 0
    assert result.isError is not True
    sc = result.structuredContent
    assert sc["ok"] is True
    assert sc["effects"]["modified"] is False
    assert sc["data"]["translation"] == pytest.approx([0, 0, 12], abs=1e-9)
