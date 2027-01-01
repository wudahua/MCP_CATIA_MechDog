# -*- coding: utf-8 -*-
"""Offline tests for Phase 1 CrossCAD-IR integration (CA-01, CA-03, CA-08, CA-09)."""

from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from catia_mcp.assembly_refs import (
    CONSTRAINT_TYPE_CODES,
    ORIENTATION_CODES,
    make_assembly_reference,
    match_face_anchor,
    normalize_instance_path,
)
from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.baseline import catia_inertia_to_baseline, compare_baselines
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.guards import diff_model_snapshots, needs_body_reactivation
from catia_mcp.crosscad.profile_gate import check_catia_profile
from catia_mcp.crosscad.units import effective_extrude_direction, frame_normal
from catia_mcp.results import ArgumentRejected, CodedError
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.diagnostics import DiagnosticsTools


def test_assembly_ref_codes_and_orientation_maps():
    assert CONSTRAINT_TYPE_CODES["fix"] == 0
    assert CONSTRAINT_TYPE_CODES["offset"] == 1
    assert CONSTRAINT_TYPE_CODES["coincidence"] == 2
    assert CONSTRAINT_TYPE_CODES["concentric"] == 2  # NEVER code 3
    assert CONSTRAINT_TYPE_CODES["tangent"] == 4
    assert CONSTRAINT_TYPE_CODES["angle"] == 6
    assert CONSTRAINT_TYPE_CODES["parallel"] == 8
    assert CONSTRAINT_TYPE_CODES["perpendicular"] == 11
    assert CONSTRAINT_TYPE_CODES["contact"] == 20
    assert 3 not in CONSTRAINT_TYPE_CODES.values()
    assert ORIENTATION_CODES["aligned"] == 0
    assert ORIENTATION_CODES["anti_aligned"] == 1
    assert ORIENTATION_CODES["undefined"] == 2


def test_normalize_instance_path_and_anchor_matching():
    assert normalize_instance_path("Part1.1") == ["Part1.1"]
    assert normalize_instance_path("Sub.1/Part1.1") == ["Sub.1", "Part1.1"]
    assert normalize_instance_path(["Sub.1", "Part1.1"]) == ["Sub.1", "Part1.1"]
    with pytest.raises(ArgumentRejected):
        normalize_instance_path("")

    faces = [
        {"nls": "FaceTop", "area_mm2": 2321.46, "cog_mm": [0.0, 0.0, 20.0], "geometry_name": 7},
        {"nls": "FaceHole", "area_mm2": 628.32, "cog_mm": [0.0, 0.0, 10.0], "geometry_name": 4},
        {"nls": "FaceBot", "area_mm2": 2321.46, "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 7},
    ]
    top = match_face_anchor(faces, {"near": [0, 0, 20], "area_mm2": 2321.5, "geometry_name": 7})
    assert top["nls"] == "FaceTop"

    cyl = match_face_anchor(faces, {"near": [0, 0, 10]}, require_cylinder=True)
    assert cyl["nls"] == "FaceHole"

    with pytest.raises(CodedError) as exc_none:
        match_face_anchor(faces, {"near": [99, 99, 99], "tol_mm": 1.0})
    assert exc_none.value.code == "ANCHOR_UNRESOLVED"

    tied = [
        {"nls": "F1", "area_mm2": 100.0, "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 7},
        {"nls": "F2", "area_mm2": 100.0, "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 7},
    ]
    with pytest.raises(CodedError) as exc_tie:
        match_face_anchor(tied, {"near": [0, 0, 0], "area_mm2": 100.0})
    assert exc_tie.value.code == "ANCHOR_UNRESOLVED"


def test_make_assembly_reference_component_datum_and_nested_owner():
    class _FakePlane:
        def __init__(self, name: str) -> None:
            self.Name = name

    class _FakeOriginElements:
        PlaneXY = _FakePlane("xy 平面")
        PlaneYZ = _FakePlane("yz 平面")
        PlaneZX = _FakePlane("zx 平面")

    class _FakePartDoc:
        def __init__(self) -> None:
            self.Part = type("P", (), {"OriginElements": _FakeOriginElements()})()

    class _FakeRefProd:
        def __init__(self, name: str, parent: Any = None, children: dict[str, Any] | None = None) -> None:
            self.Name = name
            self.Parent = parent
            self._children = children or {}
            self.Products = type("Col", (), {"Item": lambda _s, k: self._children[k]})()
            self.created_paths: list[str] = []

        def CreateReferenceFromName(self, path: str) -> str:
            self.created_paths.append(path)
            return f"REF<{path}>"

    part1 = type("Comp", (), {"Name": "Part1.1", "ReferenceProduct": _FakeRefProd("Part1", _FakePartDoc())})()
    sub_ref = _FakeRefProd("SubAsm", children={"Part1.1": part1})
    sub_comp = type("Sub", (), {"Name": "SubAsm.1", "ReferenceProduct": sub_ref})()
    root = _FakeRefProd("RootAsm", children={"Part1.1": part1, "SubAsm.1": sub_comp})

    ref_fix = make_assembly_reference(None, root, {"component": "Part1.1", "kind": "component"})
    assert ref_fix.path == "RootAsm/Part1.1/!RootAsm/Part1.1/"
    assert ref_fix.owner_name == "RootAsm"

    ref_datum = make_assembly_reference(None, root, {"component": ["SubAsm.1", "Part1.1"], "kind": "datum", "plane": "xy"})
    assert ref_datum.owner_name == "SubAsm"
    assert ref_datum.path == "SubAsm/Part1.1/!xy 平面"


def test_add_assembly_constraint_registration_and_opt_out(monkeypatch):
    srv = CATIAMCPServer(profile="full")
    all_names = list(srv._tool_router.keys())
    assert "catia_add_assembly_constraint" in all_names
    assert len(all_names) == 177
    assert len(AssemblyTools(srv.connection).get_tool_definitions()) == 20

    tools = AssemblyTools(connection=None)
    monkeypatch.setenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "off")
    with pytest.raises(CodedError) as refused:
        tools.execute(
            "catia_add_assembly_constraint",
            {"type": "fix", "element1": {"component": "P1.1", "kind": "component"}},
        )
    assert refused.value.code == "UNSUPPORTED_CAPABILITY"

    monkeypatch.setenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "auto")
    with pytest.raises(ArgumentRejected):
        tools.execute(
            "catia_add_assembly_constraint",
            {
                "type": "concentric",
                "element1": {"component": "P1.1", "kind": "face", "anchor": {"near": [0, 0, 0]}},
                "element2": {"component": "P2.1", "kind": "face", "anchor": {"near": [0, 0, 0]}},
            },
        )


def test_crosscad_units_flipped_frame_and_guards():
    flipped = {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, -1.0, 0.0]}
    assert frame_normal(flipped) == (0.0, 0.0, -1.0)

    wd_sf, cd_sf = effective_extrude_direction(flipped, "sketch_frame", False, datum_hint="front")
    assert wd_sf == (0.0, 0.0, -1.0) and cd_sf == "normal"

    wd_sf_rev, cd_sf_rev = effective_extrude_direction(flipped, "sketch_frame", True, datum_hint="front")
    assert wd_sf_rev == (0.0, 0.0, 1.0) and cd_sf_rev == "reverse"

    wd_cd, cd_cd = effective_extrude_direction(flipped, "canonical_datum", False, datum_hint="front")
    assert wd_cd == (0.0, 0.0, 1.0) and cd_cd == "reverse"

    assert needs_body_reactivation("surface_revolve", "extrude") is True
    assert needs_body_reactivation("sketch", "extrude") is False

    s0 = {"bodies": ["PartBody"], "shapes_count": 2, "shape_types": ["Pad", "Hole"], "hybrid_bodies": {}, "in_work_object": "PartBody"}
    assert diff_model_snapshots(s0, dict(s0)) == []
    s1 = dict(s0, shapes_count=3)
    assert any("shapes_count" in m for m in diff_model_snapshots(s0, s1))


def test_crosscad_compiler_and_profile_gate_and_adapter_cli(tmp_path: Path):
    valid_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "source_cad": "creo",
        "extrude_direction_basis": "sketch_frame",
        "extensions_used": ["creo"],
        "extensions": {"creo": {"note": "info only"}},
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"type": "circle", "center": [0, 0], "diameter": 0.02}],
            },
            {
                "id": "ex1",
                "type": "extrude",
                "sketch": "sk1",
                "operation": "boss",
                "depth": 0.015,
            },
        ],
    }
    plan = compile_ir_to_plan(valid_graph)
    assert plan.ok is True
    assert any(w["code"] == "EXTENSION_IGNORED:creo" for w in plan.warnings)
    ex_step = next(s for s in plan.steps if s["id"] == "ex1")
    assert ex_step["tool"] == "catia_pad"
    assert ex_step["args"]["auto_flip"] is False
    assert math.isclose(ex_step["args"]["height"], 15.0, abs_tol=1e-6)

    # Required foreign extension rejected cleanly
    bad_ext = dict(valid_graph, extensions_required=["creo"])
    gate_req = check_catia_profile(bad_ext)
    assert gate_req["accepted"] is False
    assert any(g["code"] == "EXTENSION_REQUIRED_UNSUPPORTED" for g in gate_req["gaps"])

    # Singular edge_index forbidden (PR #7 forward-compat)
    bad_edge_idx = {
        "schema_version": "crosscad-ir/1.0",
        "units": "meters",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"type": "circle", "center": [0, 0], "diameter": 0.02}],
            },
            {"id": "f1", "type": "fillet", "radius": 0.001, "edge_index": 2},
        ],
    }
    gate_idx = check_catia_profile(bad_edge_idx, check_compile_gaps=False)
    assert gate_idx["accepted"] is False
    assert any(e["code"] == "TOPOLOGY_INDEX_IN_EXCHANGE" for e in gate_idx["errors"])

    # Black-box L1 & L2 CLI adapter check (native_called must be False)
    in_file = tmp_path / "fx.json"
    out_file = tmp_path / "res.json"
    in_file.write_text(json.dumps(valid_graph), encoding="utf-8")
    subprocess.run(
        [sys.executable, "-m", "catia_mcp.crosscad.adapter", "--level", "L2", "--in", str(in_file), "--out", str(out_file)],
        check=True,
    )
    res = json.loads(out_file.read_text(encoding="utf-8"))
    assert res["level"] == "L2"
    assert res["accepted"] is True
    assert res["compiled"] is True
    assert res["native_called"] is False

    # Sheet-metal GAP check
    sm_graph = {
        "schema_version": "crosscad-ir/1.0",
        "units": "meters",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"type": "circle", "center": [0, 0], "diameter": 0.02}],
            },
            {"id": "sm1", "type": "sheet_metal", "sketch": "sk1", "thickness": 0.002},
        ],
    }
    r_sm = evaluate_fixture(sm_graph, level="L2")
    assert r_sm["compiled"] is False
    assert any(g["code"] == "GAP_NO_SHEET_METAL_GEOMETRY" for g in r_sm["gaps"])

    # Profile 1.2 surface_cut/var_fillet/box/sweep/surface_revolve are now supported in L2;
    # test an unimplemented node type (curve_pattern) for GAP_UNSUPPORTED_NODE_V1.
    v12_supported_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "box", "width": 0.04, "depth": 0.04, "height": 0.02},
            {
                "id": "vf1",
                "type": "var_fillet",
                "edges": [{"near": [0.02, 0.02, 0.01]}],
                "start_radius": 0.001,
                "end_radius": 0.002,
            },
        ],
    }
    r_v12 = evaluate_fixture(v12_supported_graph, level="L2")
    assert r_v12["accepted"] is True
    assert r_v12["compiled"] is True
    assert r_v12["gaps"] == []

    gap_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "sk1", "type": "sketch", "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]}, "profile": [{"type": "circle", "center": [0, 0], "diameter": 0.01}]},
            {"id": "sk2", "type": "sketch", "frame": {"origin": [0, 0, 0.02], "xdir": [1, 0, 0], "ydir": [0, 1, 0]}, "profile": [{"type": "circle", "center": [0, 0], "diameter": 0.02}]},
            {"id": "cp1", "type": "curve_pattern", "curve": "sk1", "feature": "sk2", "count": 3},
        ],
    }
    r_gap = evaluate_fixture(gap_graph, level="L2")
    assert r_gap["accepted"] is True
    assert r_gap["compiled"] is False
    assert all(g["code"] == "GAP_UNSUPPORTED_NODE_V1" for g in r_gap["gaps"])


def test_catia_inertia_to_baseline_and_server_info():
    b = catia_inertia_to_baseline(
        {"volume_mm3": 1000.0, "area_mm2": 600.0, "center_of_gravity_mm": {"x": 10.0, "y": 20.0, "z": 30.0}},
        tight_bbox_mm={"min": {"x": 0.0, "y": 0.0, "z": 0.0}, "max": {"x": 10.0, "y": 10.0, "z": 10.0}},
    )
    assert math.isclose(b["volume_m3"], 1e-6, rel_tol=1e-9)
    assert math.isclose(b["surface_area_m2"], 6e-4, rel_tol=1e-9)
    assert b["center_of_mass_m"] == [0.01, 0.02, 0.03]
    assert b["tight_bbox_m"]["max"] == [0.01, 0.01, 0.01]
    assert compare_baselines(b, b)["verdict"] == "PASS_CORE_STRICT"

    diag = DiagnosticsTools(connection=None)
    diag.tool_count = 177
    res = diag._server_info_tool()
    assert res["ok"] is True
    cx = res["data"]["crosscad"]
    assert cx["conformance_level"] == "L4"
    assert cx["extensions_namespace"] == "catia"
    assert cx["profiles_supported"] == ["1.4", "1.3", "1.2", "1.1", "1.0"]
    assert tuple(int(p) for p in cx["package_version"].split(".")[:3]) >= (1, 4, 3)
