"""Offline tests for NOMINAL_FIT penetration grading and Sweep-and-Prune broadphase."""

from __future__ import annotations

import math
import time

from catia_mcp.assembly_audit import (
    audit_assembly_records,
    mesh_pair_clearance,
    render_assembly_audit_markdown,
)
from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools


def _box_mesh(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> list[list[list[float]]]:
    v = [
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    return [[v[a], v[b], v[c]] for a, b, c in faces]


def _cylinder_mesh(radius: float, height: float, segments: int = 32, angle_offset: float = 0.0) -> list[list[list[float]]]:
    tris = []
    for i in range(segments):
        a0 = angle_offset + 2.0 * math.pi * i / segments
        a1 = angle_offset + 2.0 * math.pi * (i + 1) / segments
        p0 = [radius * math.cos(a0), radius * math.sin(a0), 0.0]
        p1 = [radius * math.cos(a1), radius * math.sin(a1), 0.0]
        q0 = [radius * math.cos(a0), radius * math.sin(a0), height]
        q1 = [radius * math.cos(a1), radius * math.sin(a1), height]
        tris.append([p0, p1, q1])
        tris.append([p0, q1, q0])
        tris.append([[0.0, 0.0, 0.0], p1, p0])
        tris.append([[0.0, 0.0, height], q0, q1])
    return tris


def test_nominal_fit_vs_true_interference() -> None:
    # Micro-overlap of 0.03 mm (typical STL chordal sagitta on same-diameter shaft/bore)
    a = _box_mesh(0.0, 0.0, 0.0, 10.0, 10.0, 10.0)
    b_nominal = _box_mesh(9.97, 0.0, 0.0, 20.0, 10.0, 10.0)
    res_nom = mesh_pair_clearance(a, b_nominal, interference_tol_mm=0.05)
    assert res_nom["status"] == "nominal_fit"
    assert res_nom["penetrating"] is False
    assert 0.0 < res_nom["penetration_depth_mm"] <= 0.05

    # Same pair with strict zero tolerance becomes true_interference
    res_strict = mesh_pair_clearance(a, b_nominal, interference_tol_mm=0.0)
    assert res_strict["status"] == "true_interference"
    assert res_strict["penetrating"] is True

    # Audit record verdict reflects NOMINAL_FIT and Markdown includes Penetration column
    rep = audit_assembly_records(
        [
            {"name": "A.1", "part_number": "A", "volume_mm3": 1000.0, "bbox": {"min": [0, 0, 0], "max": [10, 10, 10]}, "mesh_triangles": a},
            {"name": "B.1", "part_number": "B", "volume_mm3": 1000.0, "bbox": {"min": [9.97, 0, 0], "max": [20, 10, 10]}, "mesh_triangles": b_nominal},
        ],
        interference_tol_mm=0.05,
    )
    assert rep["verdict"] == "NOMINAL_FIT"
    assert rep["clearance_summary"]["nominal_fits"] == 1
    assert rep["clearance_summary"]["true_interferences"] == 0
    md = render_assembly_audit_markdown(rep)
    assert "nominal_fits=1" in md
    assert "Penetration (mm)" in md

    # Deep clash (2.0 mm) is always TRUE_INTERFERENCE with realistic depth
    b_deep = _box_mesh(8.0, 2.0, 2.0, 18.0, 8.0, 8.0)
    res_deep = mesh_pair_clearance(a, b_deep, interference_tol_mm=0.05)
    assert res_deep["status"] == "true_interference"
    assert res_deep["penetrating"] is True
    assert res_deep["penetration_depth_mm"] >= 1.5

    # Thin crossed slabs (no vertex inside opposing box) still report penetration_depth > 0
    slab_x = _box_mesh(-10.0, -1.0, -1.0, 10.0, 1.0, 1.0)
    slab_y = _box_mesh(-1.0, -10.0, -1.0, 1.0, 10.0, 1.0)
    res_cross = mesh_pair_clearance(slab_x, slab_y, interference_tol_mm=0.05)
    assert res_cross["status"] == "true_interference"
    assert res_cross["penetration_depth_mm"] > 0.1

    # Coaxial rotated cylinders with slight chordal crossing
    c1 = _cylinder_mesh(10.0, 20.0, segments=48, angle_offset=0.0)
    c2 = _cylinder_mesh(10.02, 20.0, segments=48, angle_offset=math.pi / 48.0)
    res_cyl = mesh_pair_clearance(c1, c2, interference_tol_mm=0.1)
    assert res_cyl["status"] in ("nominal_fit", "true_interference")
    assert res_cyl["penetration_depth_mm"] >= 0.0


def test_sweep_and_prune_100_instances_fast_and_exact() -> None:
    comps = []
    # 97 well-separated boxes spaced 20 mm apart along X
    for i in range(97):
        x0 = i * 20.0
        comps.append({
            "name": f"Sep.{i}",
            "part_number": "SEP",
            "volume_mm3": 1000.0,
            "bbox": {"min": [x0, 0.0, 0.0], "max": [x0 + 10.0, 10.0, 10.0]},
            "mesh_triangles": _box_mesh(x0, 0.0, 0.0, x0 + 10.0, 10.0, 10.0),
        })
    # Add 3 intentional clashes at known indices
    for idx, base_x in enumerate((200.0, 600.0, 1200.0)):
        comps.append({
            "name": f"Clash.{idx}",
            "part_number": "CLASH",
            "volume_mm3": 1000.0,
            "bbox": {"min": [base_x + 5.0, 0.0, 0.0], "max": [base_x + 15.0, 10.0, 10.0]},
            "mesh_triangles": _box_mesh(base_x + 5.0, 0.0, 0.0, base_x + 15.0, 10.0, 10.0),
        })

    t0 = time.perf_counter()
    rep = audit_assembly_records(comps, max_pairs=500, interference_tol_mm=0.05)
    dt = time.perf_counter() - t0
    cs = rep["clearance_summary"]
    assert dt < 0.5
    assert cs["broadphase_algorithm"] == "sweep_and_prune"
    assert cs["pairs_checked"] == 100 * 99 // 2
    assert cs["candidate_pairs_evaluated"] < 20
    assert cs["pairs_truncated"] is False
    assert cs["true_interferences"] == 3
    assert rep["verdict"] == "TRUE_INTERFERENCE"


def test_zero_baseline_ast_gates_intact() -> None:
    from pathlib import Path

    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    assert bare_tools(tools_dir) == set()
    assert scan_bare_raises() == []
