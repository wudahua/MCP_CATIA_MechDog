# -*- coding: utf-8 -*-
"""Offline tests for Phase 6.5 (surface_extrude, knit_surface, bounded planar, STL topology)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.surface import (
    lower_knit_surface,
    lower_surface_extrude,
    lower_trim_surface,
)
from catia_mcp.crosscad.open_sheet import (
    analyze_stl_open_sheet_topology,
    build_open_sheet_baseline,
    build_open_sheet_metrics,
)
from catia_mcp.results import ArgumentRejected

from tests._crosscad_paths import require_crosscad_ir_repo


def test_lower_surface_extrude_modes_and_validation() -> None:
    ctx = {
        "sketch_frames": {
            "sk_1": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        },
        "sketch_datum_hints": {"sk_1": "front"},
        "sketch_offsets": {"sk_1": 0.0},
        "extrude_direction_basis": "sketch_frame",
    }
    st_blind = lower_surface_extrude({"id": "sf_ext", "sketch": "sk_1", "depth": 0.02}, ctx)
    assert len(st_blind) == 1
    assert st_blind[0]["tool"] == "catia_gsd_extrude"
    assert st_blind[0]["args"] == {
        "profile": "sk_1",
        "direction": [0.0, 0.0, 1.0],
        "limit1": pytest.approx(20.0),
        "limit2": 0.0,
        "name": "sf_ext",
    }

    st_mid = lower_surface_extrude({"id": "sf_mid", "sketch": "sk_1", "depth": 0.02, "end": "mid_plane"}, ctx)
    assert st_mid[0]["args"]["limit1"] == pytest.approx(10.0)
    assert st_mid[0]["args"]["limit2"] == pytest.approx(10.0)

    st_rev = lower_surface_extrude({"id": "sf_rev", "sketch": "sk_1", "depth": 0.02, "reversed": True}, ctx)
    assert st_rev[0]["args"]["direction"] == pytest.approx([0.0, 0.0, -1.0])

    with pytest.raises(ArgumentRejected):
        lower_surface_extrude({"id": "sf_bad", "sketch": "sk_1", "depth": 0.0}, ctx)


def test_lower_knit_surface_exact_tolerance_and_solid_option() -> None:
    st = lower_knit_surface(
        {"id": "sf_k", "surfaces": ["s1", "s2"], "knit_tolerance": 1e-5},
        {},
    )
    assert len(st) == 1
    assert st[0]["tool"] == "catia_gsd_join"
    assert st[0]["args"] == {
        "elements": ["s1", "s2"],
        "name": "sf_k",
        "check_connexity": False,
        "merging_distance": pytest.approx(0.01),
    }

    st_solid = lower_knit_surface(
        {"id": "sf_ks", "surfaces": ["s1", "s2"], "try_form_solid": True},
        {},
    )
    assert [s["tool"] for s in st_solid] == ["catia_gsd_join", "catia_gsd_close_surface"]

    with pytest.raises(ArgumentRejected):
        lower_knit_surface({"id": "sf_1", "surfaces": ["s1"]}, {})

    with pytest.raises(ArgumentRejected):
        lower_knit_surface({"id": "sf_badtol", "surfaces": ["s1", "s2"], "knit_tolerance": 0.0}, {})


def test_lower_trim_surface_mutual_body_limit_and_reverse_flags() -> None:
    st = lower_trim_surface(
        {
            "id": "tr_1",
            "mutual": True,
            "surface_bodies": ["s1", "s2"],
            "pick_points": [[0.0, 0.0, 0.0]],
            "reverse1": True,
            "reverse2": False,
        },
        {},
    )
    assert st[0]["tool"] == "catia_gsd_trim"
    assert st[0]["args"]["reverse1"] is True
    assert st[0]["args"]["reverse2"] is False

    with pytest.raises(ArgumentRejected):
        lower_trim_surface(
            {
                "id": "tr_3",
                "mutual": True,
                "surface_bodies": ["s1", "s2", "s3"],
                "pick_points": [[0.0, 0.0, 0.0]],
            },
            {},
        )


def _quad_tris(x0: float, y0: float, x1: float, y1: float, z: float = 0.0) -> list:
    n = (0.0, 0.0, 1.0)
    return [
        (n, [(x0, y0, z), (x1, y0, z), (x1, y1, z)]),
        (n, [(x0, y0, z), (x1, y1, z), (x0, y1, z)]),
    ]


def test_analyze_stl_open_sheet_topology_cases() -> None:
    # Single quad: 1 loop, 1 component
    assert analyze_stl_open_sheet_topology(_quad_tris(-20, -10, 20, 10)) == {
        "boundary_loops": 1,
        "connected_components": 1,
    }
    # Two adjacent zero-gap quads: merged to 1 loop, 1 component
    tris_zero = _quad_tris(-20, -10, 0, 10) + _quad_tris(0, -10, 20, 10)
    assert analyze_stl_open_sheet_topology(tris_zero) == {
        "boundary_loops": 1,
        "connected_components": 1,
    }
    # Two quads separated by 0.02 mm gap: MUST stay 2 loops, 2 components
    tris_gap = _quad_tris(-20.01, -10, -0.01, 10) + _quad_tris(0.01, -10, 20.01, 10)
    assert analyze_stl_open_sheet_topology(tris_gap, weld_tol_mm=1e-4) == {
        "boundary_loops": 2,
        "connected_components": 2,
    }
    # Conformal frame (8 quads around a square hole, no T-junctions): 2 boundary loops, 1 component
    tris_hole = (
        _quad_tris(-20, -20, -10, -10)
        + _quad_tris(-10, -20, 10, -10)
        + _quad_tris(10, -20, 20, -10)
        + _quad_tris(-20, 10, -10, 20)
        + _quad_tris(-10, 10, 10, 20)
        + _quad_tris(10, 10, 20, 20)
        + _quad_tris(-20, -10, -10, 10)
        + _quad_tris(10, -10, 20, 10)
    )
    assert analyze_stl_open_sheet_topology(tris_hole) == {
        "boundary_loops": 2,
        "connected_components": 1,
    }

    bl = build_open_sheet_baseline(
        0.0008, [0.0, 0.0, 0.0], solid_count=0, boundary_loops=2, connected_components=2
    )
    osm = build_open_sheet_metrics(bl)
    assert osm == {"solid_count": 0, "boundary_loops": 2, "connected_components": 2}


def test_compile_all_six_phase65_pilot_cases_and_keep_surface_cut_infinite() -> None:
    cx_repo = require_crosscad_ir_repo("Phase 6.5 open-sheet pilot cases")
    pilot_cases_dir = cx_repo / "trials" / "surface_open_sheet_pilot" / "cases"
    if not pilot_cases_dir.is_dir():
        pytest.skip(f"Pilot cases directory missing in {cx_repo}")
    slugs = [
        "s01_planar_sheet",
        "s02a_offset_pos5",
        "s02b_offset_neg5",
        "s03_open_extrude_sheet",
        "s06a_knit_two_sheets_zero_gap",
        "s06b_knit_gap_0p02_fail_closed",
    ]
    for slug in slugs:
        ir = json.loads((pilot_cases_dir / f"{slug}.ir.json").read_text(encoding="utf-8"))
        plan = compile_ir_to_plan(ir)
        assert plan.ok is True, (slug, plan.errors, plan.gaps)
        assert plan.errors == [], slug
        assert plan.gaps == [], slug
        tools = [s["tool"] for s in plan.steps]
        if slug in ("s01_planar_sheet", "s06a_knit_two_sheets_zero_gap", "s06b_knit_gap_0p02_fail_closed"):
            # Bounded planar sheets MUST lower via catia_gsd_extrude (never infinite plane_offset)
            assert "catia_gsd_extrude" in tools, (slug, tools)
            assert "catia_gsd_plane_offset" not in tools, (slug, tools)
        if slug in ("s06a_knit_two_sheets_zero_gap", "s06b_knit_gap_0p02_fail_closed"):
            join_steps = [s for s in plan.steps if s["tool"] == "catia_gsd_join"]
            assert len(join_steps) == 1
            assert join_steps[0]["args"]["merging_distance"] == pytest.approx(0.01)
            assert join_steps[0]["args"]["check_connexity"] is False

    # surface_cut_var_fillet.json MUST still use infinite datum plane for surface_cut
    sc_path = cx_repo / "conformance" / "valid" / "core" / "surface_cut_var_fillet.json"
    sc_ir = json.loads(sc_path.read_text(encoding="utf-8"))
    sc_plan = compile_ir_to_plan(sc_ir)
    assert sc_plan.ok is True
    assert "catia_gsd_plane_offset" in [s["tool"] for s in sc_plan.steps]
