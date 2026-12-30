# -*- coding: utf-8 -*-
"""Offline tests for v1.19.2: solid limit-face anchor, through thread export, visibility split, golden 32."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import crosscad_ir as cx
import pytest

from catia_mcp.crosscad.v14_export import (
    build_cosmetic_thread_node,
    choose_solid_limit_face_point_mm,
)
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.part_design import PartDesignTools

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_choose_solid_limit_face_point_mm_all_geometries() -> None:
    # 1. Solid disk (external): centroid [0,0,36] shifts to r = 0.5*R = 6 mm
    p1 = choose_solid_limit_face_point_mm(
        [0.0, 0.0, 36.0], [0.0, 0.0, 1.0],
        [0.0, 0.0, 24.0], 12.0, [0.0, 0.0, 1.0],
        placement="external", limit_area_mm2=math.pi * 12.0**2,
    )
    assert abs(math.hypot(p1[0], p1[1]) - 6.0) < 1e-6 and abs(p1[2] - 36.0) < 1e-6

    # 2. Annular end face with central bore (R=12, r_in=4.25): centroid in bore shifts to midpoint ~8.125 mm
    ann_area = math.pi * (12.0**2 - 4.25**2)
    p2 = choose_solid_limit_face_point_mm(
        [0.0, 0.0, 36.0], [0.0, 0.0, 1.0],
        [0.0, 0.0, 24.0], 12.0, [0.0, 0.0, 1.0],
        placement="external", limit_area_mm2=ann_area,
    )
    r2 = math.hypot(p2[0], p2[1])
    assert 4.45 < r2 < 11.8 and abs(r2 - 0.5 * (4.25 + 12.0)) < 1e-4

    # 3. Outer flange shoulder face (area > 1.05 * pi * R^2): shifts outside R
    flange_area = math.pi * (25.0**2 - 12.0**2)
    p3 = choose_solid_limit_face_point_mm(
        [0.0, 0.0, 10.0], [0.0, 0.0, 1.0],
        [0.0, 0.0, 20.0], 12.0, [0.0, 0.0, 1.0],
        placement="external", limit_area_mm2=flange_area,
    )
    assert math.hypot(p3[0], p3[1]) > 12.5

    # 4. Internal bore end face: shifts outside bore radius R=5
    p4 = choose_solid_limit_face_point_mm(
        [0.0, 0.0, 20.0], [0.0, 0.0, 1.0],
        [0.0, 0.0, 10.0], 5.0, [0.0, 0.0, 1.0],
        placement="internal", limit_area_mm2=None,
    )
    assert math.hypot(p4[0], p4[1]) > 5.5

    # 5. Off-center valid solid point preserved verbatim
    p5 = choose_solid_limit_face_point_mm(
        [8.0, 0.0, 36.0], [0.0, 0.0, 1.0],
        [0.0, 0.0, 24.0], 12.0, [0.0, 0.0, 1.0],
        placement="external", limit_area_mm2=ann_area,
    )
    assert p5 == pytest.approx([8.0, 0.0, 36.0])


def test_build_cosmetic_thread_node_emits_through_when_full_span() -> None:
    th = build_cosmetic_thread_node(
        "th_full",
        major_diameter_mm=16.0,
        pitch_mm=2.0,
        depth_mm=20.0,
        side_code=0,
        cyl_cog_mm=[0.0, 0.0, 20.0],
        cyl_radius_mm=8.0,
        cyl_axis=[0.0, 0.0, 1.0],
        limit_pt_mm=[0.0, 0.0, 30.0],
        limit_normal=[0.0, 0.0, 1.0],
        limit_area_mm2=math.pi * 8.0**2,
        cyl_span_mm=20.0,
    )
    assert th.get("through") is True
    assert "depth" not in th
    assert math.hypot(th["start_face"]["near"][0], th["start_face"]["near"][1]) == pytest.approx(0.004)
    g = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "sk1", "type": "sketch", "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}, "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.016}]},
            {"id": "p1", "type": "extrude", "sketch": "sk1", "operation": "boss", "end": "blind", "depth": 0.02},
            th,
        ],
    }
    rep = cx.validate(g, profile="1.4")
    assert rep.ok and rep.warnings == [], rep.to_dict()


def test_visibility_split_and_line_limits() -> None:
    pd_dir = REPO_ROOT / "catia_mcp" / "tools" / "part_design"
    vis_file = pd_dir / "visibility.py"
    bb_file = pd_dir / "bodies_and_booleans.py"
    assert vis_file.is_file()
    bb_lines = sum(1 for _ in bb_file.open(encoding="utf-8"))
    assert bb_lines < 2300, f"bodies_and_booleans.py still too large: {bb_lines}"
    offenders = [
        (sum(1 for _ in p.open(encoding="utf-8", errors="ignore")), str(p.relative_to(REPO_ROOT)))
        for p in sorted((REPO_ROOT / "catia_mcp").rglob("*.py"))
    ]
    offenders = [(n, rel) for n, rel in offenders if n >= 2900]
    assert offenders == [], offenders
    srv = CATIAMCPServer(profile="full")
    assert len(srv._tool_router) == 177
    for m in ("_visibility_parts", "_set_visibility", "_set_visibility_kind", "_boolean", "_split_solid"):
        assert hasattr(PartDesignTools, m), m


def test_golden_suite_has_32_scenarios() -> None:
    spec = importlib.util.spec_from_file_location("golden_suite_32", REPO_ROOT / "scripts" / "golden_suite.py")
    assert spec and spec.loader
    gs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gs)
    assert len(gs.SCENARIOS) == 32
    names = [nm for nm, _fn in gs.SCENARIOS]
    assert names[-4:] == [
        "29_v14_multiaxis_threaded_hole_and_external_thread_roundtrip",
        "30_v14_through_cosmetic_thread_and_hole_user_pattern_export",
        "31_v14_associative_visor_export_mirror_body_and_l4_radius_edit",
        "32_v14_assembly_with_threaded_part_export_and_roundtrip",
    ]


def test_face_anchor_radius_disambiguates_coaxial_cylinders() -> None:
    from catia_mcp.assembly_refs import match_face_anchor
    from catia_mcp.crosscad.lowering.assembly import lower_mate

    faces = [
        {"nls": "bore", "geometry_name": 4, "cog_mm": [0.0, 0.0, 4.0], "area_mm2": 502.65, "radius_mm": 10.0},
        {"nls": "od", "geometry_name": 4, "cog_mm": [0.0, 0.0, 4.0], "area_mm2": 904.78, "radius_mm": 18.0},
    ]
    picked = match_face_anchor(
        faces,
        {"near": [0.0, 0.0, 4.0], "geometry_name": 4, "radius_mm": 10.0, "tol_mm": 5.0},
        require_cylinder=True,
    )
    assert picked["nls"] == "bore"

    steps = lower_mate(
        {
            "id": "m_conc",
            "type": "mate",
            "mate_type": "concentric",
            "sides": [
                {"component": "c1", "kind": "axis", "anchor": {"kind": "cylinder", "near": [0.0, 0.0, 0.02], "radius": 0.01}},
                {"component": "c2", "kind": "axis", "anchor": {"kind": "cylinder", "near": [0.0, 0.0, 0.004], "radius": 0.01}},
            ],
        },
        {"component_ids": {"c1", "c2"}},
    )
    assert steps[0]["args"]["element1"]["anchor"]["radius_mm"] == pytest.approx(10.0)
    assert steps[0]["args"]["element2"]["anchor"]["radius_mm"] == pytest.approx(10.0)
