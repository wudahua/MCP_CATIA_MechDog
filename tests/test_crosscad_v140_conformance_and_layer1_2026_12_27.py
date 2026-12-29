# -*- coding: utf-8 -*-
"""Regression tests for MCP_CATIA_MechDog v1.4.0 CrossCAD-IR alignment.

Covers:
1. Pure Layer-1 SI assembly ``mate.sides[]`` lowering (component ID resolution,
   m -> mm anchor conversion, portable ``kind`` -> CATIA ``geometry_name``,
   ``tol`` -> ``tol_mm``, SI ``value`` in m / rad, backward compat with legacy
   ``element1`` / ``element2`` + ``geometry_name`` / ``tol_mm``).
2. PR #16 ``spec/EXCHANGE_PROFILE.md §5.5`` ``region_anchors[]`` 2D alias pairs
   (``point_2d`` <-> ``interior_point``, ``excluded_regions`` <-> ``exclude_points``).
3. Black-box L1/L2 offline adapter (``catia_mcp.crosscad.adapter.evaluate_fixture``)
   across Profile 1.0/1.1/1.2 valid and invalid cases (``native_called: false``).
4. Pure Layer-1 ``catia_block_pin_assembly/assembly.ir.json`` validation & offline
   compilation (no ``$..._add.data.component`` or CATIA ``geometry_name`` leakage).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import crosscad_ir

from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.assembly import lower_component, lower_mate
from catia_mcp.crosscad.lowering.extrude import lower_extrude
from catia_mcp.crosscad.lowering.pattern import lower_circular_pattern

REPO_ROOT = Path(__file__).resolve().parent.parent

_FRAME_XY = {
    "origin": [0.0, 0.0, 0.0],
    "xdir": [1.0, 0.0, 0.0],
    "ydir": [0.0, 1.0, 0.0],
}


def test_lower_mate_supports_pure_layer1_sides_and_si_anchors() -> None:
    ctx: dict = {}
    lower_component(
        {
            "id": "block_inst",
            "type": "component",
            "source": {"path": "parts/block.ir.json"},
            "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
        },
        ctx,
    )
    lower_component(
        {
            "id": "pin_inst",
            "type": "component",
            "source": {"path": "parts/pin.ir.json"},
            "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0.025, 1],
        },
        ctx,
    )

    # Lock (fix) with 1 side and omitted kind
    fix_steps = lower_mate(
        {
            "id": "mate_fix",
            "type": "mate",
            "mate_type": "lock",
            "sides": [{"component": "block_inst"}],
        },
        ctx,
    )
    assert fix_steps[0]["mate_stage"] == 0
    assert fix_steps[0]["args"]["type"] == "fix"
    assert fix_steps[0]["args"]["element1"] == {
        "component": "$block_inst_add.data.component",
        "kind": "component",
    }
    assert "element2" not in fix_steps[0]["args"]

    # Concentric with SI meter anchor & portable kind="cylinder" + tol (m)
    conc_steps = lower_mate(
        {
            "id": "mate_conc",
            "type": "mate",
            "mate_type": "concentric",
            "sides": [
                {
                    "component": "block_inst",
                    "anchor": {"near": [0.0, 0.0, 0.01], "kind": "cylinder", "tol": 0.002},
                },
                {
                    "component": "pin_inst",
                    "kind": "face",
                    "anchor": {
                        "near": [0.0, 0.0, 0.02],
                        "kind": "cylinder",
                        "origin_anchor_verified": True,
                    },
                },
            ],
        },
        ctx,
    )
    args = conc_steps[0]["args"]
    assert args["type"] == "concentric"
    assert args["element1"]["component"] == "$block_inst_add.data.component"
    assert args["element1"]["kind"] == "axis"
    assert args["element1"]["anchor"] == {
        "near": [0.0, 0.0, 10.0],
        "geometry_name": 4,
        "tol_mm": 2.0,
    }
    assert args["element2"]["kind"] == "axis"
    assert args["element2"]["anchor"] == {
        "near": [0.0, 0.0, 20.0],
        "geometry_name": 4,
        "tol_mm": 5.0,
        "origin_anchor_verified": True,
    }

    # Distance with SI ``value`` in meters
    dist_steps = lower_mate(
        {
            "id": "mate_dist",
            "type": "mate",
            "mate_type": "distance",
            "value": 0.015,
            "alignment": "anti_aligned",
            "sides": [
                {"component": "block_inst", "anchor": {"near": [0.0, 0.0, 0.02], "kind": "plane"}},
                {"component": "pin_inst", "anchor": {"near": [0.0, 0.0, 0.0], "kind": "plane"}},
            ],
        },
        ctx,
    )
    dargs = dist_steps[0]["args"]
    assert dargs["type"] == "offset"
    assert math.isclose(dargs["value"], 15.0, rel_tol=1e-9)
    assert dargs["orientation"] == "anti_aligned"
    assert dargs["element1"]["kind"] == "face"
    assert dargs["element1"]["anchor"]["geometry_name"] == 7
    assert dargs["element1"]["anchor"]["near"] == [0.0, 0.0, 20.0]

    # Angle with SI ``value`` in radians
    ang_steps = lower_mate(
        {
            "id": "mate_ang",
            "type": "mate",
            "mate_type": "angle",
            "value": math.pi / 6.0,
            "sides": [
                {"component": "block_inst", "kind": "face"},
                {"component": "pin_inst", "kind": "face"},
            ],
        },
        ctx,
    )
    assert math.isclose(ang_steps[0]["args"]["value"], 30.0, rel_tol=1e-9)


def test_lower_mate_keeps_legacy_mm_element_compatibility() -> None:
    steps = lower_mate(
        {
            "id": "mate_legacy",
            "type": "mate",
            "mate_type": "coincident",
            "element1": {
                "component": "$block_inst_add.data.component",
                "kind": "face",
                "anchor": {"near": [0.0, 0.0, 20.0], "geometry_name": 7, "tol_mm": 3.5},
            },
            "element2": {
                "component": "$pin_inst_add.data.component",
                "kind": "face",
                "anchor": {"near": [0.0, 0.0, 0.0], "geometry_name": 7, "tol_mm": 3.5},
            },
        },
        {"component_ids": {"block_inst", "pin_inst"}},
    )
    assert steps[0]["args"]["element1"]["anchor"] == {
        "near": [0.0, 0.0, 20.0],
        "geometry_name": 7,
        "tol_mm": 3.5,
    }


def test_lower_extrude_supports_region_anchors_2d_aliases() -> None:
    ctx = {
        "sketch_frames": {"sk1": _FRAME_XY},
        "sketch_datum_hints": {"sk1": "front"},
        "sketch_offsets": {"sk1": 0.0},
        "warnings": [],
    }
    steps_a = lower_extrude(
        {
            "id": "ex1",
            "type": "extrude",
            "sketch": "sk1",
            "operation": "boss",
            "depth": 0.01,
            "region_anchors": [
                {
                    "point_2d": [0.01, -0.005],
                    "excluded_regions": [[0.002, 0.003]],
                    "center": [0.01, -0.005, 0.0],
                }
            ],
        },
        ctx,
    )
    ra_a = steps_a[0]["expect"]["region_anchors_mm"]
    assert ra_a == [
        {
            "point_2d_mm": [10.0, -5.0],
            "selection_basis": "sketch_2d",
            "excluded_points_2d_mm": [[2.0, 3.0]],
            "fallback_3d_mm": [10.0, -5.0, 0.0],
        }
    ]
    assert any(w["code"] == "REGION_ANCHORS_2D_NORMALIZED" for w in ctx["warnings"])

    ctx_b = {
        "sketch_frames": {"sk1": _FRAME_XY},
        "sketch_datum_hints": {"sk1": "front"},
        "sketch_offsets": {"sk1": 0.0},
        "warnings": [],
    }
    steps_b = lower_extrude(
        {
            "id": "ex2",
            "type": "extrude",
            "sketch": "sk1",
            "operation": "cut",
            "depth": 0.005,
            "region_anchors": [
                {
                    "interior_point": [0.02, 0.01],
                    "exclude_points": [{"interior_point": [0.004, 0.004]}],
                    "near": [0.02, 0.01, 0.0],
                },
                {"near": [0.03, 0.0, 0.0]},
            ],
        },
        ctx_b,
    )
    ra_b = steps_b[0]["expect"]["region_anchors_mm"]
    assert ra_b[0]["point_2d_mm"] == [20.0, 10.0]
    assert ra_b[0]["selection_basis"] == "sketch_2d"
    assert ra_b[0]["excluded_points_2d_mm"] == [[4.0, 4.0]]
    assert ra_b[1]["selection_basis"] == "3d_fallback"
    assert ra_b[1]["fallback_3d_mm"] == [30.0, 0.0, 0.0]


def test_adapter_l1_l2_valid_and_invalid_matrix() -> None:
    valid_v12 = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02},
            {
                "id": "s1",
                "type": "sketch",
                "frame": {
                    "origin": [0.0, 0.0, 0.015],
                    "xdir": [1.0, 0.0, 0.0],
                    "ydir": [0.0, 1.0, 0.0],
                },
                "profile": [
                    {"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.1, "height": 0.1}
                ],
            },
            {"id": "p1", "type": "surface_planar", "sketch": "s1"},
            {"id": "c1", "type": "surface_cut", "surface": "p1", "side": "positive"},
            {
                "id": "f1",
                "type": "var_fillet",
                "edges": [{"near": [0.04, 0.03, 0.0075], "length": 0.015}],
                "start_radius": 0.001,
                "end_radius": 0.002,
            },
        ],
    }
    r1 = evaluate_fixture(valid_v12, level="L1")
    r2 = evaluate_fixture(valid_v12, level="L2")
    assert r1["accepted"] is True and r1["compiled"] is False and r1["native_called"] is False
    assert r2["accepted"] is True and r2["compiled"] is True and r2["native_called"] is False

    invalids = [
        (
            "UNSUPPORTED_SCHEMA_VERSION",
            {"schema_version": "crosscad-ir/9.9", "units": "meters", "nodes": []},
        ),
        (
            "MISSING_SKETCH_FRAME",
            {
                "schema_version": "crosscad-ir/1.2",
                "units": "meters",
                "extrude_direction_basis": "sketch_frame",
                "nodes": [
                    {
                        "id": "s1",
                        "type": "sketch",
                        "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.01}],
                    }
                ],
            },
        ),
        (
            "FAKE_ZERO_ANCHOR",
            {
                "schema_version": "crosscad-ir/1.2",
                "units": "meters",
                "extrude_direction_basis": "sketch_frame",
                "nodes": [
                    {"id": "b1", "type": "box", "width": 0.04, "depth": 0.04, "height": 0.02},
                    {"id": "f1", "type": "fillet", "radius": 0.002, "edges": [{"near": [0.0, 0.0, 0.0]}]},
                ],
            },
        ),
        (
            "CROSSCAD_PROFILE_INVALID",
            {
                "schema_version": "crosscad-ir/1.2",
                "units": "meters",
                "extrude_direction_basis": "sketch_frame",
                "nodes": [
                    {"id": "b1", "type": "box", "width": 0.04, "depth": 0.04, "height": 0.02},
                    {
                        "id": "s1",
                        "type": "sketch",
                        "frame": _FRAME_XY,
                        "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.1, "height": 0.1}],
                    },
                    {"id": "p1", "type": "surface_planar", "sketch": "s1"},
                    {"id": "c1", "type": "surface_cut", "surface": "p1", "flip": True},
                ],
            },
        ),
    ]
    for want_code, doc in invalids:
        a1 = evaluate_fixture(doc, level="L1")
        a2 = evaluate_fixture(doc, level="L2")
        assert a1["accepted"] is False and a1["compiled"] is False and a1["native_called"] is False
        assert a2["accepted"] is False and a2["compiled"] is False and a2["native_called"] is False
        assert want_code in a1["codes"], f"Expected {want_code} in {a1['codes']}"


def test_catia_block_pin_assembly_bundle_is_pure_layer1() -> None:
    asm_path = REPO_ROOT / "benchmarks" / "crosscad_exports" / "catia_block_pin_assembly" / "assembly.ir.json"
    doc = json.loads(asm_path.read_text(encoding="utf-8-sig"))
    raw = json.dumps(doc)
    assert "$block_inst_add" not in raw
    assert "$pin_inst_add" not in raw
    assert "geometry_name" not in raw
    assert "tol_mm" not in raw
    assert "element1" not in raw

    rep = crosscad_ir.validate(doc)
    assert rep.errors == [], rep.errors

    for n in doc["nodes"]:
        if n["type"] == "mate":
            assert isinstance(n.get("sides"), list) and len(n["sides"]) >= 1

    plan = compile_ir_to_plan(doc, allow_partial=False)
    assert plan.ok is True and plan.accepted is True, plan.errors or plan.gaps
    mate_steps = [s for s in plan.steps if s["tool"] == "catia_add_assembly_constraint"]
    assert [s["mate_stage"] for s in mate_steps] == [0, 1, 2]
    assert mate_steps[0]["args"]["element1"]["component"] == "$block_inst_add.data.component"
    assert mate_steps[1]["args"]["element1"]["anchor"]["near"] == [0.0, 0.0, 10.0]
    assert mate_steps[1]["args"]["element1"]["anchor"]["geometry_name"] == 4
    assert mate_steps[2]["args"]["element1"]["anchor"]["near"] == [0.0, 0.0, 20.0]
    assert mate_steps[2]["args"]["element1"]["anchor"]["geometry_name"] == 7


def test_lower_circular_pattern_equal_spacing_semantics() -> None:
    s_default = lower_circular_pattern(
        {"id": "cp1", "type": "circular_pattern", "feature": "h1", "axis": {"datums": ["top", "right"]}, "count": 4, "angle_deg": 360.0},
        {},
    )
    assert math.isclose(s_default[0]["args"]["angular_spacing"], 90.0, rel_tol=1e-9)

    s_true_partial = lower_circular_pattern(
        {"id": "cp2", "type": "circular_pattern", "feature": "h1", "axis": {"datums": ["top", "right"]}, "count": 4, "angle_deg": 180.0, "equal_spacing": True},
        {},
    )
    assert math.isclose(s_true_partial[0]["args"]["angular_spacing"], 60.0, rel_tol=1e-9)

    s_false_step = lower_circular_pattern(
        {"id": "cp3", "type": "circular_pattern", "feature": "h1", "axis": {"datums": ["top", "right"]}, "count": 4, "angle_deg": 45.0, "equal_spacing": False},
        {},
    )
    assert math.isclose(s_false_step[0]["args"]["angular_spacing"], 45.0, rel_tol=1e-9)


def test_var_fillet_canonicalizes_edge_endpoints_lexicographically() -> None:
    from catia_mcp.tools.part_design.dressup import _canonicalize_edge_endpoints

    s, e, rev = _canonicalize_edge_endpoints([40.0, 30.0, 0.0], [40.0, 30.0, 16.0])
    assert (s, e, rev) == ([40.0, 30.0, 0.0], [40.0, 30.0, 16.0], False)

    s, e, rev = _canonicalize_edge_endpoints([40.0, 30.0, 16.0], [40.0, 30.0, 0.0])
    assert (s, e, rev) == ([40.0, 30.0, 0.0], [40.0, 30.0, 16.0], True)

    s, e, rev = _canonicalize_edge_endpoints([40.0, 30.0 + 1e-7, 16.0], [40.0, 30.0, 0.0])
    assert (s, e, rev) == ([40.0, 30.0, 0.0], [40.0, 30.0 + 1e-7, 16.0], True)

    s, e, rev = _canonicalize_edge_endpoints([40.0 + 1e-7, 30.0, 0.0], [40.0, 30.0, 16.0])
    assert rev is False
    assert s[2] == 0.0 and e[2] == 16.0


def test_lower_revolve_supports_2d_axis_dict() -> None:
    from catia_mcp.crosscad.lowering.revolve import lower_revolve

    v_steps = lower_revolve(
        {
            "id": "rev_v",
            "type": "revolve",
            "sketch": "sk1",
            "operation": "boss",
            "angle": 2.0 * math.pi,
            "axis": {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.05},
        },
        {},
    )
    assert v_steps[0]["args"]["axis"] == "vertical"
    assert "axis_point" not in v_steps[0]["args"]

    h_steps = lower_revolve(
        {
            "id": "rev_h",
            "type": "revolve",
            "sketch": "sk1",
            "operation": "boss",
            "angle": math.pi,
            "axis": {"x1": 0.0, "y1": 0.0, "x2": 0.05, "y2": 0.0},
        },
        {},
    )
    assert h_steps[0]["args"]["axis"] == "horizontal"
    assert math.isclose(h_steps[0]["args"]["angle"], 180.0, rel_tol=1e-9)

    off_steps = lower_revolve(
        {
            "id": "rev_off",
            "type": "revolve",
            "sketch": "sk_xz",
            "operation": "boss",
            "angle": 2.0 * math.pi,
            "axis": {"x1": 0.01, "y1": 0.0, "x2": 0.01, "y2": 0.05},
        },
        {
            "sketch_frames": {
                "sk_xz": {
                    "origin": [0.0, 0.0, 0.0],
                    "xdir": [1.0, 0.0, 0.0],
                    "ydir": [0.0, 0.0, 1.0],
                }
            }
        },
    )
    assert "axis" not in off_steps[0]["args"]
    assert off_steps[0]["args"]["axis_point"] == [10.0, 0.0, 0.0]
    assert off_steps[0]["args"]["axis_vector"] == [0.0, 0.0, 1.0]
