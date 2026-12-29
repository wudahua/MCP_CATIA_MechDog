# -*- coding: utf-8 -*-
"""Unit tests for v1.13.1 Pilot #1/#2/#3 associativity, mirror fusion & chamfer propagation."""

from __future__ import annotations

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.dressup import lower_chamfer


def test_lower_chamfer_propagate_tangent_single_seed_for_mixed_planar_loop() -> None:
    node = {
        "id": "ch_bot",
        "type": "chamfer",
        "distance": 0.001,
        "angle": 0.7853981633974483,
        "propagate_tangent": True,
        "edges": [
            {"near": [0.0, -0.05, 0.0], "kind": "line", "dir": [1.0, 0.0, 0.0], "length": 0.154},
            {"near": [0.08, 0.0, 0.0], "kind": "line", "dir": [0.0, 1.0, 0.0], "length": 0.094},
            {"near": [0.079121, -0.049121, 0.0], "kind": "circle", "radius": 0.003},
        ],
    }
    steps = lower_chamfer(node, {})
    assert len(steps) == 1
    args = steps[0]["args"]
    assert args["propagation"] == "tangency"
    assert args["edge_anchors"] == [[0.0, -50.0, 0.0]]


def test_negative_feature_mirror_fuses_into_2d_rect_pattern_and_binds_top_face() -> None:
    ir = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_base",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.16, "height": 0.1}],
            },
            {"id": "pad_base", "type": "extrude", "sketch": "sk_base", "operation": "boss", "end": "blind", "depth": 0.01},
            {
                "id": "sk_hole_seed",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "circle", "cx": -0.045, "cy": 0.025, "diameter": 0.006}],
            },
            {"id": "cut_hole_seed", "type": "extrude", "sketch": "sk_hole_seed", "operation": "cut", "end": "through_all"},
            {"id": "pat_row1", "type": "linear_pattern", "feature": "cut_hole_seed", "direction": "x", "spacing": 0.025, "count": 3},
            {"id": "mir_row2", "type": "mirror", "plane": {"datum": "top"}, "features": ["cut_hole_seed", "pat_row1"]},
            {
                "id": "sk_cbore_seed",
                "type": "sketch",
                "ref": {"face": {"near": [0.0, 0.0, 0.01], "kind": "plane", "dir": [0.0, 0.0, 1.0]}},
                "frame": {"origin": [0.0, 0.0, 0.01], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "circle", "cx": -0.045, "cy": 0.025, "diameter": 0.012}],
            },
            {"id": "cut_cbore_seed", "type": "extrude", "sketch": "sk_cbore_seed", "operation": "cut", "end": "blind", "depth": 0.003, "reversed": True},
        ],
    }
    plan = compile_ir_to_plan(ir)
    assert plan.ok
    assert not any(s["tool"] == "catia_mirror" for s in plan.steps)
    pat = next(s for s in plan.steps if s["tool"] == "catia_rect_pattern")
    assert pat["args"]["dir1_axis"] == "x"
    assert pat["args"]["dir1_count"] == 3
    assert pat["args"]["dir2_axis"] == "y"
    assert pat["args"]["dir2_count"] == 2
    assert pat["args"]["dir2_spacing"] == 50.0
    assert pat["args"]["reverse_dir2"] is True
    cb_sk = next(s for s in plan.steps if s["id"] == "sk_cbore_seed_create")
    assert cb_sk["expect"]["bind_z_to_pad"] == "pad_base"


def test_whole_body_mirror_preserved_when_features_omitted() -> None:
    ir = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_base",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "rectangle", "cx": 0.02, "cy": 0.0, "width": 0.04, "height": 0.02}],
            },
            {"id": "pad_base", "type": "extrude", "sketch": "sk_base", "operation": "boss", "end": "blind", "depth": 0.01},
            {"id": "mir_all", "type": "mirror", "plane": {"datum": "right"}},
        ],
    }
    plan = compile_ir_to_plan(ir)
    assert plan.ok
    assert any(s["tool"] == "catia_mirror" and s["args"]["plane"] == "yz" for s in plan.steps)


def test_circular_surface_sweep_lowers_to_native_gsd_arc_and_sweep_circle() -> None:
    ir = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_path",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {
                        "kind": "arc_3point",
                        "x1": 0.06,
                        "y1": 0.0,
                        "xm": 0.042426406871192854,
                        "ym": 0.042426406871192854,
                        "x2": 0.0,
                        "y2": 0.06,
                    }
                ],
            },
            {
                "id": "sk_section",
                "type": "sketch",
                "frame": {"origin": [0.06, 0.0, 0.0], "xdir": [0.0, 0.0, 1.0], "ydir": [1.0, 0.0, 0.0]},
                "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.02}],
            },
            {"id": "surf_pipe", "type": "surface_sweep", "sketch": "sk_section", "path": "sk_path"},
        ],
    }
    plan = compile_ir_to_plan(ir)
    assert plan.ok
    tools = [s["tool"] for s in plan.steps]
    assert tools == ["catia_gsd_circle", "catia_gsd_sweep"]
    arc_args = plan.steps[0]["args"]
    assert arc_args["support_plane"] == "xy"
    assert arc_args["center"] == [0.0, 0.0, 0.0]
    assert arc_args["radius"] == 60.0
    assert arc_args["start_angle"] == 0.0
    assert arc_args["end_angle"] == 90.0
    sw_args = plan.steps[1]["args"]
    assert sw_args == {"guide": "sk_path", "radius": 10.0, "name": "surf_pipe"}
    warn_codes = {w["code"] for w in plan.warnings}
    assert "FEATURE_SUBSTITUTION_ARC_SKETCH_TO_GSD_CIRCLE" in warn_codes
    assert "FEATURE_SUBSTITUTION_SWEEP_TO_CIRCULAR_SWEEP" in warn_codes
