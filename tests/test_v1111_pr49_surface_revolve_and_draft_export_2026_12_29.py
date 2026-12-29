# -*- coding: utf-8 -*-
"""Offline unit tests for CrossCAD-IR PR #49 alignment (v1.11.1).

Covers:
  * ``lower_surface_revolve`` with mandatory ``crosscad-ir/1.3`` ``axis`` dict
    ``{x1, y1, x2, y2}`` (canonical origin axes, reversed partial-turn axis,
    off-origin & rotated sketch frame axes emitting ``catia_gsd_line``),
    degenerate/invalid axis rejection, and legacy ``1.1``/``1.2`` compatibility.
  * ``_build_draft_node`` normalization (positive angle in rad, negative angle
    flipping ``pull_direction``, angle range & empty faces validation).
  * Optional live CrossCAD-IR Profile 1.3 schema/adapter checks when
    ``crosscad_ir`` supports Profile 1.3 (e.g. ``PYTHONPATH`` pointing to a
    CrossCAD-IR checkout at PR #49 / ``b747a96`` or newer).
"""

from __future__ import annotations

import math

import pytest

from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.exporter import (
    SUPPORTED_EXPORT_SCHEMA_VERSIONS,
    _build_draft_node,
    _bump_schema_version,
    _extract_brp_key,
    _supports_profile_13,
)
from catia_mcp.crosscad.lowering.surface import lower_surface_revolve
from catia_mcp.results import ArgumentRejected, CodedError


def test_lower_surface_revolve_canonical_origin_axes() -> None:
    ctx_xy = {
        "sketch_frames": {
            "sk": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        }
    }
    # +Y origin axis -> shorthand 'y', no extra line step
    steps_y = lower_surface_revolve(
        {
            "id": "sr_y",
            "type": "surface_revolve",
            "sketch": "sk",
            "axis": {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.05},
            "angle": 2.0 * math.pi,
        },
        ctx_xy,
    )
    assert len(steps_y) == 1
    assert steps_y[0]["tool"] == "catia_gsd_revolve"
    assert steps_y[0]["args"]["axis"] == "y"
    assert steps_y[0]["args"]["angle1"] == pytest.approx(360.0)

    # +X origin axis -> shorthand 'x'
    steps_x = lower_surface_revolve(
        {
            "id": "sr_x",
            "type": "surface_revolve",
            "sketch": "sk",
            "axis": {"x1": -0.02, "y1": 0.0, "x2": 0.03, "y2": 0.0},
            "angle": math.pi * 0.5,
        },
        ctx_xy,
    )
    assert len(steps_x) == 1
    assert steps_x[0]["args"]["axis"] == "x"
    assert steps_x[0]["args"]["angle1"] == pytest.approx(90.0)

    # +Z origin axis via YZ sketch frame -> shorthand 'z'
    ctx_yz = {
        "sketch_frames": {
            "sk_yz": {"origin": [0.0, 0.0, 0.0], "xdir": [0.0, 1.0, 0.0], "ydir": [0.0, 0.0, 1.0]},
        }
    }
    steps_z = lower_surface_revolve(
        {
            "id": "sr_z",
            "type": "surface_revolve",
            "sketch": "sk_yz",
            "axis": {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.04},
        },
        ctx_yz,
    )
    assert len(steps_z) == 1
    assert steps_z[0]["args"]["axis"] == "z"


def test_lower_surface_revolve_reversed_axis_full_vs_partial() -> None:
    ctx_xy = {
        "sketch_frames": {
            "sk": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        }
    }
    # Full 360 deg around -Y still maps cleanly to canonical 'y'
    full_neg = lower_surface_revolve(
        {
            "id": "sr_neg_full",
            "type": "surface_revolve",
            "sketch": "sk",
            "axis": {"x1": 0.0, "y1": 0.05, "x2": 0.0, "y2": 0.0},
            "angle": 2.0 * math.pi,
        },
        ctx_xy,
    )
    assert len(full_neg) == 1
    assert full_neg[0]["args"]["axis"] == "y"

    # Partial 90 deg around -Y emits catia_gsd_line to preserve direction
    part_neg = lower_surface_revolve(
        {
            "id": "sr_neg_part",
            "type": "surface_revolve",
            "sketch": "sk",
            "axis": {"x1": 0.0, "y1": 0.05, "x2": 0.0, "y2": 0.0},
            "angle": math.pi * 0.5,
        },
        ctx_xy,
    )
    assert [s["tool"] for s in part_neg] == ["catia_gsd_line", "catia_gsd_revolve"]
    assert part_neg[0]["args"]["point1"] == pytest.approx([0.0, 50.0, 0.0])
    assert part_neg[0]["args"]["point2"] == pytest.approx([0.0, 0.0, 0.0])
    assert part_neg[1]["args"]["axis"] == "sr_neg_part_axis"


def test_lower_surface_revolve_off_origin_and_rotated_frame() -> None:
    ctx_rot = {
        "sketch_frames": {
            "sk": {
                "origin": [0.005, 0.01, 0.0],
                "xdir": [0.0, 1.0, 0.0],
                "ydir": [-1.0, 0.0, 0.0],
            }
        }
    }
    steps = lower_surface_revolve(
        {
            "id": "sr_off",
            "type": "surface_revolve",
            "sketch": "sk",
            "axis": {"x1": 0.01, "y1": 0.0, "x2": 0.01, "y2": 0.05},
            "angle": math.pi,
        },
        ctx_rot,
    )
    assert [s["tool"] for s in steps] == ["catia_gsd_line", "catia_gsd_revolve"]
    # p1 = [5, 10, 0] + 10*[0,1,0] + 0*[-1,0,0] = [5, 20, 0]
    # p2 = [5, 10, 0] + 10*[0,1,0] + 50*[-1,0,0] = [-45, 20, 0]
    assert steps[0]["args"]["point1"] == pytest.approx([5.0, 20.0, 0.0])
    assert steps[0]["args"]["point2"] == pytest.approx([-45.0, 20.0, 0.0])
    assert steps[0]["args"]["name"] == "sr_off_axis"
    assert steps[1]["args"]["axis"] == "sr_off_axis"
    assert steps[1]["args"]["angle1"] == pytest.approx(180.0)


def test_lower_surface_revolve_validation_and_legacy_strings() -> None:
    # Degenerate zero-length segment
    with pytest.raises(ArgumentRejected) as exc:
        lower_surface_revolve(
            {
                "id": "sr_deg",
                "type": "surface_revolve",
                "sketch": "sk",
                "axis": {"x1": 0.01, "y1": 0.02, "x2": 0.01, "y2": 0.02},
            },
            {},
        )
    assert exc.value.code == "BAD_ARGUMENT"

    # Missing keys in dict
    with pytest.raises(ArgumentRejected):
        lower_surface_revolve(
            {
                "id": "sr_bad_dict",
                "type": "surface_revolve",
                "sketch": "sk",
                "axis": {"x1": 0.0, "y1": 0.0},
            },
            {},
        )

    # Unsupported type
    with pytest.raises(ArgumentRejected):
        lower_surface_revolve(
            {"id": "sr_bad_type", "type": "surface_revolve", "sketch": "sk", "axis": 123},
            {},
        )

    # Legacy omitted axis & string axis
    s_omit = lower_surface_revolve({"id": "sr_omit", "type": "surface_revolve", "sketch": "sk"}, {})
    assert len(s_omit) == 1 and s_omit[0]["args"]["axis"] == "y"
    s_str = lower_surface_revolve(
        {"id": "sr_str", "type": "surface_revolve", "sketch": "sk", "axis": "z"}, {}
    )
    assert len(s_str) == 1 and s_str[0]["args"]["axis"] == "z"


def test_build_draft_node_normalization_and_validation() -> None:
    faces = [{"kind": "plane", "near": [0.02, 0.0, 0.015], "dir": [1.0, 0.0, 0.0]}]
    node = _build_draft_node(
        "draft_1",
        5.0,
        [0.0, 0.0, 2.0],
        {"datum": "front"},
        faces,
    )
    assert node["type"] == "draft"
    assert node["pull_direction"] == pytest.approx([0.0, 0.0, 1.0])
    assert node["angle"] == pytest.approx(math.radians(5.0), abs=1e-9)
    assert node["neutral_plane"] == {"datum": "front"}
    assert node["faces"] == faces

    # Negative angle flips pull_direction so angle stays strictly positive
    neg_node = _build_draft_node("draft_2", -7.5, [0.0, 0.0, 1.0], {"datum": "front"}, faces)
    assert neg_node["pull_direction"] == pytest.approx([0.0, 0.0, -1.0])
    assert neg_node["angle"] == pytest.approx(math.radians(7.5), abs=1e-9)

    for bad_angle in (0.0, 90.0, 120.0):
        with pytest.raises(CodedError) as exc:
            _build_draft_node("draft_bad", bad_angle, [0.0, 0.0, 1.0], {"datum": "front"}, faces)
        assert exc.value.code == "DRAFT_INVALID_ANGLE"

    with pytest.raises(CodedError) as exc_faces:
        _build_draft_node("draft_nf", 5.0, [0.0, 0.0, 1.0], {"datum": "front"}, [])
    assert exc_faces.value.code == "DRAFT_NO_FACES"

    with pytest.raises(CodedError) as exc_pull:
        _build_draft_node("draft_np", 5.0, [0.0, 0.0, 0.0], {"datum": "front"}, faces)
    assert exc_pull.value.code == "DRAFT_INVALID_PULL_DIR"


def test_extract_brp_key_nested_and_simple() -> None:
    nested = (
        "RSur:(Face:(Brp:(Pad.1;0:(Brp:(Sketch.1;2)));None:();Cf12:());"
        "WithTemporaryBody;WithoutBuildError;WithSelectingFeatureSupport;MFBRepVersion_CXR29)"
    )
    assert _extract_brp_key(nested) == "Brp:(Pad.1;0:(Brp:(Sketch.1;2)))"
    simple = "Selection_RSur:(Face:(Brp:(Pad.1;1);None:();Cf12:());Draft.1_ResultOUT;Z0;G8782)"
    assert _extract_brp_key(simple) == "Brp:(Pad.1;1)"
    assert _extract_brp_key("NoBrpHere") is None


def test_pr49_profile_13_validation_and_adapter() -> None:
    assert _supports_profile_13(), "pyproject.toml locks crosscad-ir@v1.3.0; Profile 1.3 must be available."

    from crosscad_ir import validate as cx_validate

    # Valid Profile 1.3 surface_revolve with mandatory {x1,y1,x2,y2} axis
    sr_graph = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_prof",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "line", "x1": 0.03, "y1": 0.0, "x2": 0.03, "y2": 0.04}],
            },
            {
                "id": "srev_1",
                "type": "surface_revolve",
                "sketch": "sk_prof",
                "axis": {"x1": 0.01, "y1": 0.0, "x2": 0.01, "y2": 0.05},
                "angle": 2.0 * math.pi,
            },
        ],
    }
    assert cx_validate(sr_graph).errors == []
    assert evaluate_fixture(sr_graph, level="L1")["accepted"] is True
    l2 = evaluate_fixture(sr_graph, level="L2")
    assert l2["accepted"] is True and l2["compiled"] is True
    plan = compile_ir_to_plan(sr_graph)
    assert plan.ok is True
    assert [s["tool"] for s in plan.steps if s["node_id"] == "srev_1"] == [
        "catia_gsd_line",
        "catia_gsd_revolve",
    ]

    # Complete part graph containing a _build_draft_node output validates cleanly
    draft_node = _build_draft_node(
        "draft_1",
        5.0,
        [0.0, 0.0, 1.0],
        {"datum": "front"},
        [{"kind": "plane", "near": [0.02, 0.0, 0.015], "dir": [1.0, 0.0, 0.0]}],
    )
    draft_graph = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_base",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.04}],
            },
            {"id": "pad_1", "type": "extrude", "sketch": "sk_base", "operation": "boss", "depth": 0.03},
            draft_node,
        ],
    }
    assert cx_validate(draft_graph).errors == []


def test_pr50_profile_13_strict_rules() -> None:
    """Verify PR #50 rules enforced by frozen crosscad-ir v1.3.0 (no PYTHONPATH)."""
    assert _supports_profile_13(), "pyproject.toml locks crosscad-ir@v1.3.0; Profile 1.3 must be available."

    base_sk = {
        "id": "sk_base",
        "type": "sketch",
        "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.04}],
    }

    # 1. Profile 1.3 forbids extrude.end_condition (must use 'end')
    bad_end_cond = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            base_sk,
            {
                "id": "pad_1",
                "type": "extrude",
                "sketch": "sk_base",
                "operation": "boss",
                "end_condition": "blind",
                "depth": 0.02,
            },
        ],
    }
    assert evaluate_fixture(bad_end_cond, level="L1")["accepted"] is False
    assert evaluate_fixture(bad_end_cond, level="L2")["accepted"] is False

    # 2. Node top-level anchor_unresolved: true must be rejected with ANCHOR_UNRESOLVED
    bad_unresolved = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            base_sk,
            {
                "id": "pad_1",
                "type": "extrude",
                "sketch": "sk_base",
                "operation": "boss",
                "end": "blind",
                "depth": 0.02,
            },
            {
                "id": "fil_1",
                "type": "fillet",
                "radius": 0.002,
                "anchor_unresolved": True,
                "edges": [{"kind": "line", "near": [0.02, 0.0, 0.01]}],
            },
        ],
    }
    l1_unres = evaluate_fixture(bad_unresolved, level="L1")
    l2_unres = evaluate_fixture(bad_unresolved, level="L2")
    assert any(g.get("code") == "ANCHOR_UNRESOLVED" for g in l1_unres["gaps"])
    assert l2_unres["compiled"] is False
    assert any(g.get("code") == "ANCHOR_UNRESOLVED" for g in l2_unres["gaps"])


def test_export_ir_mcp_schema_lockstep_and_monotonic_version() -> None:
    """Guard against MCP schema enum drift and 1.3 -> 1.2 export downgrades."""
    import jsonschema

    from catia_mcp.server import CATIAMCPServer

    srv = CATIAMCPServer()
    schema = srv._schemas["catia_export_ir"]
    enum = schema["properties"]["schema_version"]["enum"]
    assert enum == list(SUPPORTED_EXPORT_SCHEMA_VERSIONS)
    assert "crosscad-ir/1.3" in enum
    jsonschema.validate({"schema_version": "crosscad-ir/1.3"}, schema)

    assert _bump_schema_version({"schema_version": "crosscad-ir/1.3"}, "crosscad-ir/1.2") == "crosscad-ir/1.3"
    assert _bump_schema_version({"schema_version": "crosscad-ir/1.1"}, "crosscad-ir/1.3") == "crosscad-ir/1.3"
    assert _bump_schema_version({"schema_version": "crosscad-ir/1.0"}, "crosscad-ir/1.2") == "crosscad-ir/1.2"

    # 3. Profile 1.3 requires surface_revolve.axis
    bad_srev = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_ln",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "line", "x1": 0.02, "y1": 0.0, "x2": 0.02, "y2": 0.04}],
            },
            {"id": "sr_1", "type": "surface_revolve", "sketch": "sk_ln"},
        ],
    }
    assert evaluate_fixture(bad_srev, level="L1")["accepted"] is False
    assert evaluate_fixture(bad_srev, level="L2")["accepted"] is False
