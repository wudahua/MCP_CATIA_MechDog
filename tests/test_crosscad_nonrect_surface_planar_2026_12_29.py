# -*- coding: utf-8 -*-
"""Offline tests for non-rectangular single-loop bounded surface_planar lowering."""

from __future__ import annotations

import math
import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.surface import (
    _extract_bounded_profile_2d,
    _point_in_polygon_2d,
    lower_surface_offset,
    lower_surface_planar,
)
from catia_mcp.results import ArgumentRejected


def _xy_ctx(profile: list[dict], *, frame: dict | None = None, bounded: bool = True) -> dict:
    fr = frame or {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    return {
        "sketch_frames": {"sk_sf": fr},
        "sketch_nodes": {"sk_sf": {"id": "sk_sf", "profile": profile}},
        "bounded_planar_surfaces": {"sf_1"} if bounded else set(),
    }


@pytest.mark.parametrize(
    ("name", "profile", "exp_keep_2d"),
    [
        ("circle", [{"kind": "circle", "cx": 0.01, "cy": -0.005, "diameter": 0.04}], (10.0, -5.0)),
        ("ellipse", [{"kind": "ellipse", "cx": 0.0, "cy": 0.0, "x1": 0.025, "y1": 0.0, "x2": 0.0, "y2": 0.015}], (0.0, 0.0)),
        ("slot", [{"kind": "slot", "x1": -0.02, "y1": 0.0, "x2": 0.02, "y2": 0.0, "width": 0.012}], (0.0, 0.0)),
        (
            "spline",
            [{"kind": "spline", "points": [[0.02, 0.0], [0.0, 0.015], [-0.02, 0.0], [0.0, -0.015]], "closed": True}],
            (0.0, 0.0),
        ),
        (
            "triangle",
            [
                {"kind": "line", "x1": -0.02, "y1": -0.01, "x2": 0.02, "y2": -0.01},
                {"kind": "line", "x1": 0.02, "y1": -0.01, "x2": 0.0, "y2": 0.02},
                {"kind": "line", "x1": 0.0, "y1": 0.02, "x2": -0.02, "y2": -0.01},
            ],
            None,
        ),
        (
            "d_shape_line_arc",
            [
                {"kind": "line", "x1": 0.0, "y1": -0.02, "x2": 0.0, "y2": 0.02},
                {"kind": "arc", "cx": 0.0, "cy": 0.0, "x1": 0.0, "y1": 0.02, "x2": 0.0, "y2": -0.02, "ccw": False},
            ],
            None,
        ),
    ],
)
def test_nonrect_single_loop_lowers_to_sheet_split_and_flips_offset(
    name: str,
    profile: list[dict],
    exp_keep_2d: tuple[float, float] | None,
) -> None:
    ctx = _xy_ctx(profile)
    steps = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx)
    assert [s["tool"] for s in steps] == ["catia_gsd_line", "catia_gsd_extrude", "catia_gsd_split"], name
    split_args = steps[2]["args"]
    assert split_args["element"] == "sf_1_base_sheet"
    assert split_args["cutter"] == "sk_sf"
    assert split_args["name"] == "sf_1"
    if exp_keep_2d is not None:
        assert split_args["keep_point"][0] == pytest.approx(exp_keep_2d[0])
        assert split_args["keep_point"][1] == pytest.approx(exp_keep_2d[1])
        assert split_args["keep_point"][2] == pytest.approx(0.0)
    else:
        assert split_args["keep_point"][2] == pytest.approx(0.0)
        assert split_args["keep_point"][0] > 0.0 if name == "d_shape_line_arc" else True

    # Base sheet must leave generous margin for L4 expansion
    assert steps[1]["args"]["limit1"] >= 200.0

    # Offset flips reverse=True for bounded planar sheet just like rectangular path
    off_steps = lower_surface_offset(
        {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "closed": False},
        ctx,
    )
    assert off_steps[0]["args"] == {"surface": "sf_1", "offset": 5.0, "reverse": True, "name": "sf_off"}


def test_concave_l_shape_keep_point_is_strictly_interior_and_respects_frame() -> None:
    pts = [(0.0, 0.0), (0.04, 0.0), (0.04, 0.015), (0.015, 0.015), (0.015, 0.04), (0.0, 0.04)]
    profile = [
        {"kind": "line", "x1": pts[i][0], "y1": pts[i][1], "x2": pts[(i + 1) % len(pts)][0], "y2": pts[(i + 1) % len(pts)][1]}
        for i in range(len(pts))
    ]
    kind, bbox, keep_2d = _extract_bounded_profile_2d(profile)
    assert kind == "single_loop"
    assert bbox == pytest.approx((0.0, 0.0, 40.0, 40.0))
    assert keep_2d is not None
    # Bbox centroid (20, 20) lies OUTSIDE the L-shape; chosen point must be strictly inside.
    poly_mm = [(x * 1000.0, y * 1000.0) for x, y in pts]
    assert not _point_in_polygon_2d(20.0, 20.0, poly_mm)
    assert _point_in_polygon_2d(keep_2d[0], keep_2d[1], poly_mm)

    # Check rotated + offset 3D frame transform (u along +Y, v along -X, origin z=10mm)
    frame = {"origin": [0.005, -0.002, 0.010], "xdir": [0.0, 1.0, 0.0], "ydir": [-1.0, 0.0, 0.0]}
    ctx = _xy_ctx(profile, frame=frame)
    steps = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx)
    kp = steps[2]["args"]["keep_point"]
    assert kp[0] == pytest.approx(5.0 - keep_2d[1])
    assert kp[1] == pytest.approx(-2.0 + keep_2d[0])
    assert kp[2] == pytest.approx(10.0)


def test_single_rectangle_preserves_existing_5_step_extrude_path() -> None:
    ctx = _xy_ctx([{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.04}])
    steps = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx)
    assert [s["tool"] for s in steps] == [
        "catia_create_sketch",
        "catia_sketch_line",
        "catia_sketch_constraint",
        "catia_close_sketch",
        "catia_gsd_extrude",
    ]
    assert steps[2]["args"]["value"] == pytest.approx(40.0)

    # corner1 / corner2 rectangle also preserves the 5-step path
    ctx2 = _xy_ctx([{"kind": "rectangle", "corner1": [-0.01, -0.02], "corner2": [0.03, 0.02]}])
    steps2 = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, ctx2)
    assert len(steps2) == 5
    assert steps2[2]["args"]["value"] == pytest.approx(40.0)
    assert steps2[4]["args"]["limit1"] == pytest.approx(40.0)


def test_multi_loop_and_open_profiles_fail_closed_for_surface_offset_only() -> None:
    ring = [
        {"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.025},
        {"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.010},
    ]
    open_wire = [
        {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.02, "y2": 0.0},
        {"kind": "line", "x1": 0.02, "y1": 0.0, "x2": 0.02, "y2": 0.02},
    ]
    for bad_prof in (ring, open_wire):
        with pytest.raises(ArgumentRejected) as exc:
            lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, _xy_ctx(bad_prof, bounded=True))
        assert exc.value.code == "GAP_UNSUPPORTED_BOUNDED_PLANAR_PROFILE"

    # When NOT consumed by surface_offset (e.g., surface_cut), still uses infinite datum plane cleanly
    steps = lower_surface_planar({"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"}, _xy_ctx(ring, bounded=False))
    assert [s["tool"] for s in steps] == ["catia_gsd_plane_offset"]


def test_compile_ir_ignores_construction_entities_for_bounded_surface_planar() -> None:
    doc = {
        "schema_version": "crosscad-ir/1.3",
        "profile_version": "1.3.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_sf",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {"kind": "line", "x1": -0.03, "y1": 0.0, "x2": 0.03, "y2": 0.0, "construction": True},
                    {"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.04},
                ],
            },
            {"id": "sf_1", "type": "surface_planar", "sketch": "sk_sf"},
            {"id": "sf_off", "type": "surface_offset", "surface": "sf_1", "distance": 0.005, "closed": False},
        ],
    }
    plan = compile_ir_to_plan(doc)
    assert plan.ok is True, f"errors={plan.errors} gaps={plan.gaps}"
    assert any(s["tool"] == "catia_gsd_split" and s["node_id"] == "sf_1" for s in plan.steps)
    off = next(s for s in plan.steps if s["tool"] == "catia_gsd_offset_surface")
    assert off["args"]["reverse"] is True
    assert math.isclose(off["args"]["offset"], 5.0)
