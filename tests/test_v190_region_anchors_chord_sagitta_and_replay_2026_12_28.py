# -*- coding: utf-8 -*-
"""Offline unit tests for v1.9.0: region_anchors 2D filter, chord-sagitta audit,
handoff assembly replay detection, and golden suite scenario count."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
from pathlib import Path

from catia_mcp.assembly_audit import audit_assembly_records, mesh_pair_clearance
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.region_filter import filter_sketch_for_region_anchors

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, _REPO_ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


crosscad_replay_handoff = _load_script_module(
    "crosscad_replay_handoff_test", "scripts/crosscad_replay_handoff.py"
)
golden_suite = _load_script_module("golden_suite_test", "scripts/golden_suite.py")


def _cyl_tris(
    radius: float,
    height: float,
    sides: int,
    phase_rad: float = 0.0,
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> list[list[list[float]]]:
    ox, oy, oz = offset
    tris: list[list[list[float]]] = []
    top_c = [ox, oy, oz + height]
    bot_c = [ox, oy, oz]
    ring_b = [
        [ox + radius * math.cos(phase_rad + 2.0 * math.pi * k / sides),
         oy + radius * math.sin(phase_rad + 2.0 * math.pi * k / sides),
         oz]
        for k in range(sides)
    ]
    ring_t = [[p[0], p[1], oz + height] for p in ring_b]
    for k in range(sides):
        kn = (k + 1) % sides
        tris.append([ring_b[k], ring_b[kn], ring_t[kn]])
        tris.append([ring_b[k], ring_t[kn], ring_t[k]])
        tris.append([top_c, ring_t[k], ring_t[kn]])
        tris.append([bot_c, ring_b[kn], ring_b[k]])
    return tris


def _box_tris(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float
) -> list[list[list[float]]]:
    v = [
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],
    ]
    quads = [
        (0, 3, 2, 1), (4, 5, 6, 7),
        (0, 1, 5, 4), (2, 3, 7, 6),
        (0, 4, 7, 3), (1, 2, 6, 5),
    ]
    tris: list[list[list[float]]] = []
    for a, b, c, d in quads:
        tris.append([v[a], v[b], v[c]])
        tris.append([v[a], v[c], v[d]])
    return tris


def test_region_filter_single_loop_passthrough() -> None:
    sk = {
        "id": "sk1",
        "type": "sketch",
        "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "profile": {"entities": [{"kind": "rectangle", "corner1": [0.0, 0.0], "corner2": [0.01, 0.01]}]},
    }
    out, meta = filter_sketch_for_region_anchors(sk, [{"point_2d": [0.005, 0.005]}])
    assert meta["applied"] is False
    assert meta["reason"] == "single_or_no_loop"
    assert len(out["profile"]["entities"]) == 1


def test_region_filter_disjoint_loops_and_construction_preserved() -> None:
    sk = {
        "id": "sk_multi",
        "type": "sketch",
        "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "profile": {
            "entities": [
                {"kind": "line", "x1": -0.01, "y1": 0.0, "x2": 0.06, "y2": 0.0, "construction": True},
                {"kind": "rectangle", "corner1": [0.0, 0.0], "corner2": [0.02, 0.01]},
                {"kind": "rectangle", "corner1": [0.03, 0.0], "corner2": [0.05, 0.01]},
            ]
        },
    }
    orig = copy.deepcopy(sk)
    out, meta = filter_sketch_for_region_anchors(sk, [{"point_2d": [0.01, 0.005]}])
    assert sk == orig, "input sketch must not be mutated"
    assert meta["applied"] is True
    assert meta["loop_count"] == 2
    assert meta["dropped_entity_count"] == 1
    ents = out["profile"]["entities"]
    assert len(ents) == 2
    assert ents[0]["construction"] is True
    assert ents[1]["corner2"] == [0.02, 0.01]


def test_region_filter_nested_ring_with_excluded_point_and_alias() -> None:
    sk = {
        "id": "sk_ring",
        "type": "sketch",
        "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "profile": {
            "entities": [
                {"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.02},
                {"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.01},
                {"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.004},
            ]
        },
    }
    # Select outer ring using alias interior_point / exclude_points; depth-2 core circle dropped!
    out, meta = filter_sketch_for_region_anchors(
        sk, [{"interior_point": [0.015, 0.0], "exclude_points": [[0.007, 0.0]]}]
    )
    assert meta["applied"] is True
    assert meta["loop_count"] == 3
    radii = sorted(e["radius"] for e in out["profile"]["entities"])
    assert radii == [0.01, 0.02]


def test_region_filter_stitched_lines_and_3d_fallback_in_compiler() -> None:
    graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_s",
                "type": "sketch",
                "frame": {"origin": [0.0, 0.0, 0.01], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [
                    {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.01, "y2": 0.0},
                    {"kind": "line", "x1": 0.01, "y1": 0.0, "x2": 0.01, "y2": 0.01},
                    {"kind": "line", "x1": 0.01, "y1": 0.01, "x2": 0.0, "y2": 0.01},
                    {"kind": "line", "x1": 0.0, "y1": 0.01, "x2": 0.0, "y2": 0.0},
                    {"kind": "circle", "cx": 0.035, "cy": 0.005, "radius": 0.005},
                ],
            },
            {
                "id": "pad_s",
                "type": "extrude",
                "sketch": "sk_s",
                "operation": "boss",
                "depth": 0.005,
                "region_anchors": [{"center": [0.035, 0.005, 0.01]}],
            },
        ],
    }
    orig = copy.deepcopy(graph)
    plan = compile_ir_to_plan(graph)
    assert graph == orig
    assert plan.ok is True, plan.errors
    warn_codes = [w["code"] for w in plan.warnings]
    assert "REGION_ANCHORS_SKETCH_FILTERED" in warn_codes
    circ_steps = [s for s in plan.steps if s["tool"] == "catia_sketch_circle"]
    line_steps = [s for s in plan.steps if s["tool"] == "catia_sketch_line"]
    assert len(circ_steps) == 1
    assert len(line_steps) == 0


def test_chord_sagitta_nominal_fit_and_disabled_flag() -> None:
    cyl_a = _cyl_tris(6.0, 12.0, 12, phase_rad=0.0)
    cyl_b = _cyl_tris(6.0, 12.0, 12, phase_rad=math.pi / 12.0)
    res_on = mesh_pair_clearance(cyl_a, cyl_b, interference_tol_mm=0.05, chord_sagitta_compensation=True)
    assert res_on["status"] == "nominal_fit"
    assert res_on["penetrating"] is False
    assert res_on["reason"] == "nominal_fit_curved_chord_sagitta"
    assert res_on["estimated_chord_sagitta_mm"] > 0.05

    res_off = mesh_pair_clearance(cyl_a, cyl_b, interference_tol_mm=0.05, chord_sagitta_compensation=False)
    assert res_off["status"] == "true_interference"
    assert res_off["penetrating"] is True


def test_chord_sagitta_preserves_genuine_and_flat_box_interferences() -> None:
    # Genuine 0.6 mm radial interference between two curved cylinders -> MUST remain true_interference
    cyl_a = _cyl_tris(6.0, 12.0, 24, phase_rad=0.0, offset=(0.0, 0.0, 0.0))
    cyl_b = _cyl_tris(6.0, 12.0, 24, phase_rad=math.pi / 24.0, offset=(0.6, 0.0, 0.0))
    res_gen = mesh_pair_clearance(cyl_a, cyl_b, interference_tol_mm=0.05, chord_sagitta_compensation=True)
    assert res_gen["status"] == "true_interference"
    assert res_gen["penetrating"] is True

    # Flat box 0.08 mm interference -> MUST remain true_interference (sharp edges excluded)
    box_a = _box_tris(0.0, 0.0, 0.0, 10.0, 10.0, 10.0)
    box_b = _box_tris(9.92, 0.0, 0.0, 20.0, 10.0, 10.0)
    res_box = mesh_pair_clearance(box_a, box_b, interference_tol_mm=0.05, chord_sagitta_compensation=True)
    assert res_box["status"] == "true_interference"
    assert res_box["penetrating"] is True

    rep = audit_assembly_records(
        [
            {"name": "A", "bbox": {"min": [0, 0, 0], "max": [10, 10, 10]}, "mesh_triangles": box_a},
            {"name": "B", "bbox": {"min": [9.92, 0, 0], "max": [20, 10, 10]}, "mesh_triangles": box_b},
        ],
        interference_tol_mm=0.05,
        chord_sagitta_compensation=True,
    )
    assert rep["verdict"] == "TRUE_INTERFERENCE"


def test_replay_handoff_manifest_detection_part_and_assembly(tmp_path: Path) -> None:
    # Part package
    part_dir = tmp_path / "pkg_part"
    part_dir.mkdir()
    (part_dir / "manifest.json").write_text(json.dumps({"kind": "part", "entry": "model.ir.json"}), encoding="utf-8")
    (part_dir / "model.ir.json").write_text("{}", encoding="utf-8")
    (part_dir / "baseline.json").write_text("{}", encoding="utf-8")
    pinfo = crosscad_replay_handoff.resolve_handoff_package(part_dir)
    assert pinfo["is_assembly"] is False
    assert pinfo["rel_entry"] == "model.ir.json"

    # Assembly package
    asm_dir = tmp_path / "pkg_asm"
    (asm_dir / "assemblies").mkdir(parents=True)
    (asm_dir / "parts").mkdir(parents=True)
    (asm_dir / "manifest.json").write_text(
        json.dumps({"kind": "assembly", "entry": "assemblies/top.ir.json"}), encoding="utf-8"
    )
    (asm_dir / "assemblies" / "top.ir.json").write_text("{}", encoding="utf-8")
    (asm_dir / "parts" / "p1.ir.json").write_text("{}", encoding="utf-8")
    (asm_dir / "baseline.json").write_text("{}", encoding="utf-8")
    ainfo = crosscad_replay_handoff.resolve_handoff_package(asm_dir)
    assert ainfo["is_assembly"] is True
    assert ainfo["rel_entry"] == "assemblies/top.ir.json"
    assert "parts/p1.ir.json" in ainfo["part_sha256_map"]


def test_golden_suite_has_22_scenarios() -> None:
    assert len(golden_suite.SCENARIOS) >= 22
    names = [nm for nm, _fn in golden_suite.SCENARIOS]
    assert names[18:22] == [
        "19_nested_subassembly_and_datum_mates",
        "20_crosscad_region_anchors_2d_roundtrip",
        "21_step_audit_single_part",
        "22_rotated_cylinder_chord_sagitta_nominal_fit",
    ]


def test_executor_nested_comp_sub_maps_is_json_serializable(tmp_path: Path) -> None:
    """Regression: child_cache['file_path'] must be str (not Path) for MCP JSON output."""
    from unittest.mock import MagicMock

    from catia_mcp.crosscad import executor

    parts_dir = tmp_path / "parts"
    asm_dir = tmp_path / "assemblies"
    parts_dir.mkdir()
    asm_dir.mkdir()
    block_ir = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.01}],
            },
            {"id": "pad1", "type": "extrude", "sketch": "sk1", "operation": "boss", "depth": 0.01},
        ],
    }
    id_tf = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    sub_ir = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "document_type": "assembly",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "component", "source": {"path": "parts/block.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
        ],
    }
    top_ir = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "document_type": "assembly",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "sub1", "type": "component", "source": {"path": "assemblies/sub.ir.json"}, "transform": id_tf, "rotation_order": "row_major"},
        ],
    }
    (parts_dir / "block.ir.json").write_text(json.dumps(block_ir), encoding="utf-8")
    (asm_dir / "sub.ir.json").write_text(json.dumps(sub_ir), encoding="utf-8")
    top_path = asm_dir / "top.ir.json"
    top_path.write_text(json.dumps(top_ir), encoding="utf-8")

    conn = MagicMock()
    conn.app.Documents.Count = 0
    conn.active_document.Product.Connections.return_value.Count = 0
    conn.get_active_part.return_value.Bodies.Count = 0
    conn.get_active_part.return_value.MainBody.Shapes.Count = 0
    conn.get_active_part.return_value.HybridBodies.Count = 0
    conn.get_active_part.return_value.InWorkObject.Name = "PartBody"

    def _ok(tool: str, _args: dict):
        if tool == "catia_add_component":
            return {"ok": True, "data": {"component": "INST.1"}}
        if tool == "catia_get_inertia":
            return {"ok": True, "data": {"volume_mm3": 3141.59, "area_mm2": 1256.6, "center_of_gravity_mm": {"x": 0, "y": 0, "z": 5}}}
        if tool == "catia_list_components":
            return {"ok": True, "data": {"components": []}}
        if tool == "catia_list_constraints":
            return {"ok": True, "data": {"constraints": []}}
        return {"ok": True, "data": {}}

    router = {
        nm: MagicMock(execute=_ok)
        for nm in (
            "catia_new_part", "catia_set_part_number", "catia_create_sketch",
            "catia_sketch_circle", "catia_close_sketch", "catia_pad",
            "catia_save_document", "catia_close_document", "catia_open_document",
            "catia_get_inertia", "catia_new_product", "catia_add_component",
            "catia_set_component_transform", "catia_list_components", "catia_list_constraints",
        )
    }
    res = executor.execute_ir(conn, router, {"ir_file": str(top_path), "verify_mode": "memory"})
    assert res["ok"] is True, res
    # Must serialize cleanly without WindowsPath TypeError.
    encoded = json.dumps(res, allow_nan=False)
    assert "comp_sub_maps" in encoded
    assert isinstance(res["data"]["comp_sub_maps"]["sub1"]["file_path"], str)
