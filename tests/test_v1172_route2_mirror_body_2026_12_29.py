# -*- coding: utf-8 -*-
"""Offline unit tests for Profile 1.3 ``mirror_body`` lowering (no F-drive paths)."""

from __future__ import annotations

import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.pattern import lower_mirror_body
from catia_mcp.results import ArgumentRejected


def test_mirror_body_canonical_top_plane_compiles_with_allow_body_mirror():
    steps = lower_mirror_body(
        {
            "id": "mb_1",
            "type": "mirror_body",
            "plane": {"datum": "top"},
            "bodies": ["solid_half"],
            "merge_solids": True,
        },
        {},
    )
    assert steps == [
        {
            "id": "mb_1",
            "node_id": "mb_1",
            "tool": "catia_mirror",
            "args": {"plane": "zx", "allow_body_mirror": True},
            "expect": {},
        }
    ]


def test_mirror_body_rejects_unmerged_and_offset_plane():
    with pytest.raises(ArgumentRejected) as exc_unmerged:
        lower_mirror_body(
            {
                "id": "mb_unmerged",
                "type": "mirror_body",
                "plane": {"datum": "right"},
                "bodies": ["b1"],
                "merge_solids": False,
            },
            {},
        )
    assert exc_unmerged.value.code == "GAP_MIRROR_BODY_UNMERGED_UNSUPPORTED"

    with pytest.raises(ArgumentRejected) as exc_offset:
        lower_mirror_body(
            {
                "id": "mb_offset",
                "type": "mirror_body",
                "plane": {"datum": "front", "offset": 0.01},
                "bodies": ["b1"],
                "merge_solids": True,
            },
            {},
        )
    assert exc_offset.value.code == "GAP_MIRROR_BODY_OFFSET_PLANE_UNSUPPORTED"


def test_r2_04_equivalent_graph_compiles_without_gaps():
    graph = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_sweep_path",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {
                        "kind": "arc_3point",
                        "x1": 0.08,
                        "y1": 0.0,
                        "xm": 0.06928203230275509,
                        "ym": 0.04,
                        "x2": 0.04,
                        "y2": 0.06928203230275509,
                    }
                ],
            },
            {
                "id": "sk_sweep_prof",
                "type": "sketch",
                "frame": {"origin": [0.08, 0.0, 0.0], "xdir": [0.0, 0.0, 1.0], "ydir": [1.0, 0.0, 0.0]},
                "profile": [
                    {
                        "kind": "arc_3point",
                        "x1": -0.015,
                        "y1": 0.0,
                        "xm": 0.0,
                        "ym": 0.002,
                        "x2": 0.015,
                        "y2": 0.0,
                    }
                ],
            },
            {"id": "surf_visor", "type": "surface_sweep", "sketch": "sk_sweep_prof", "path": "sk_sweep_path"},
            {
                "id": "sk_trim_plane",
                "type": "sketch",
                "frame": {
                    "origin": [0.0, 0.0, 0.0],
                    "xdir": [0.7071067811865476, 0.7071067811865476, 0.0],
                    "ydir": [0.0, 0.0, 1.0],
                },
                "profile": [{"kind": "rectangle", "cx": 0.08, "cy": 0.0, "width": 0.05, "height": 0.05}],
            },
            {"id": "surf_trim_plane", "type": "surface_planar", "sketch": "sk_trim_plane"},
            {
                "id": "surf_visor_trim",
                "type": "trim_surface",
                "surface_bodies": ["surf_visor"],
                "trim_tool": "surf_trim_plane",
                "keep": True,
                "keep_or_remove": "keep",
                "mutual": False,
                "pick_points": [[0.07575812166592552, 0.031380041453937364, 0.0]],
            },
            {
                "id": "solid_visor_half",
                "type": "thicken",
                "surface": "surf_visor_trim",
                "thickness": 0.002,
                "side": "both",
            },
            {
                "id": "sk_window_cut",
                "type": "sketch",
                "frame": {
                    "origin": [0.08776855558857224, 0.03635492607468353, 0.0],
                    "xdir": [-0.3826834323650898, 0.9238795325112867, 0.0],
                    "ydir": [0.0, 0.0, 1.0],
                },
                "profile": [
                    {
                        "kind": "spline",
                        "closed": True,
                        "points": [0.008, 0.0, 0.005, 0.005, -0.005, 0.005, -0.008, 0.0, -0.005, -0.005, 0.005, -0.005],
                    }
                ],
            },
            {
                "id": "cut_window",
                "type": "extrude",
                "sketch": "sk_window_cut",
                "operation": "cut",
                "end": "blind",
                "depth": 0.03,
                "reversed": True,
            },
            {
                "id": "sk_arm_boss",
                "type": "sketch",
                "frame": {
                    "origin": [0.06010407640085655, 0.05656854249492381, 0.0],
                    "xdir": [0.0, 1.0, 0.0],
                    "ydir": [0.0, 0.0, 1.0],
                },
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.004, "height": 0.008}],
            },
            {
                "id": "solid_arm_body",
                "type": "extrude",
                "sketch": "sk_arm_boss",
                "operation": "boss",
                "end": "blind",
                "depth": 0.044,
                "reversed": True,
                "merge_result": False,
            },
            {
                "id": "solid_half_union",
                "type": "combine",
                "combine_type": "add",
                "main_body": "solid_visor_half",
                "tool_bodies": ["solid_arm_body"],
            },
            {
                "id": "solid_full_frame",
                "type": "mirror_body",
                "plane": {"datum": "top"},
                "bodies": ["solid_half_union"],
                "merge_solids": True,
            },
        ],
    }
    plan = compile_ir_to_plan(graph)
    assert plan.ok is True
    assert plan.gaps == []
    assert plan.errors == []
    assert plan.steps[-1]["tool"] == "catia_mirror"
    assert plan.steps[-1]["args"] == {"plane": "zx", "allow_body_mirror": True}


def test_server_info_distinguishes_runtime_capability_and_offline_adapter():
    from catia_mcp.tools.diagnostics import DiagnosticsTools

    diag = DiagnosticsTools(connection=None)
    diag.tool_count = 177
    res = diag._server_info_tool()
    assert res["ok"] is True
    cx = res["data"]["crosscad"]
    assert cx["conformance_level_source"] == "runtime_package_version_capability"
    assert cx["offline_adapter_levels"] == ["L1", "L2"]

