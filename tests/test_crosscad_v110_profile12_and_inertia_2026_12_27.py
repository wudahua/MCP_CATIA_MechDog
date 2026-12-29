# -*- coding: utf-8 -*-
"""Tests for MCP_CATIA_MechDog v1.1.0: var_fillet (#173), Profile 1.2 lowering, 6-metric inertia, and exports."""

from __future__ import annotations

import json
import math
from pathlib import Path

import crosscad_ir
import pytest

from catia_mcp.crosscad.baseline import catia_inertia_to_baseline, compare_baselines
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.surface import lower_box, lower_surface_cut, lower_surface_planar
from catia_mcp.crosscad.lowering.dressup import lower_var_fillet
from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_var_fillet_tool_registered_and_profile_counts():
    full = CATIAMCPServer(profile="full")
    core = CATIAMCPServer(profile="core")
    assert "catia_var_fillet" in full._tool_router
    assert "catia_var_fillet" in core._tool_router
    assert len(full._tool_router) == 177
    assert len(core._tool_router) == 84


def test_var_fillet_validation_rejects_bad_inputs():
    srv = CATIAMCPServer(profile="full")
    pd = srv.part_design_tools

    with pytest.raises(ArgumentRejected) as exc_empty:
        pd.execute("catia_var_fillet", {"edge_anchors": [], "start_radius": 1.0, "end_radius": 2.0})
    assert exc_empty.value.stage == "validate"

    with pytest.raises(ArgumentRejected) as exc_both:
        pd.execute(
            "catia_var_fillet",
            {
                "edge_anchors": [[10.0, 20.0, 30.0]],
                "start_radius": 1.0,
                "end_radius": 2.0,
                "control_points": [{"radius": 1.0, "ratio": 0.0}, {"radius": 2.0, "ratio": 1.0}],
            },
        )
    assert exc_both.value.stage == "validate"

    with pytest.raises(ArgumentRejected) as exc_neither:
        pd.execute("catia_var_fillet", {"edge_anchors": [[10.0, 20.0, 30.0]]})
    assert exc_neither.value.stage == "validate"


def test_profile12_surface_and_var_fillet_lowering():
    ctx: dict = {
        "sketch_frames": {
            "section": {"origin": [0.0, 0.0, 0.015], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
            "section_inv": {"origin": [0.0, 0.0, 0.015], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, -1.0, 0.0]},
        },
        "surface_flip": {},
    }
    box_steps = lower_box({"id": "b1", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02}, ctx)
    assert len(box_steps) == 4
    assert box_steps[1]["args"] == {"x1": -40.0, "y1": -30.0, "x2": 40.0, "y2": 30.0}
    assert box_steps[3]["args"]["height"] == 20.0
    assert box_steps[3]["args"]["auto_flip"] is False

    sp_pos = lower_surface_planar({"id": "p_pos", "type": "surface_planar", "sketch": "section"}, ctx)
    assert sp_pos[0]["tool"] == "catia_gsd_plane_offset"
    assert sp_pos[0]["args"] == {"base_plane": "xy", "offset": 15.0, "name": "p_pos"}
    assert ctx["surface_flip"]["p_pos"] is False

    sp_inv = lower_surface_planar({"id": "p_inv", "type": "surface_planar", "sketch": "section_inv"}, ctx)
    assert sp_inv[0]["tool"] == "catia_gsd_plane_offset"
    assert ctx["surface_flip"]["p_inv"] is True

    # Calibrated B30 mapping: positive cuts +normal (keep=back); inverted frame normal flips to front.
    assert lower_surface_cut({"id": "c1", "type": "surface_cut", "surface": "p_pos", "side": "positive"}, ctx)[0]["args"]["keep"] == "back"
    assert lower_surface_cut({"id": "c2", "type": "surface_cut", "surface": "p_pos", "side": "negative"}, ctx)[0]["args"]["keep"] == "front"
    assert lower_surface_cut({"id": "c3", "type": "surface_cut", "surface": "p_inv", "side": "positive"}, ctx)[0]["args"]["keep"] == "front"

    vf_steps = lower_var_fillet(
        {
            "id": "vf1",
            "type": "var_fillet",
            "edges": [{"near": [0.04, 0.03, 0.007]}],
            "control_points": [{"radius": 0.001, "ratio": 0.0}, {"radius": 0.002, "ratio": 1.0}],
        },
        ctx,
    )
    assert vf_steps[0]["tool"] == "catia_var_fillet"
    assert vf_steps[0]["args"]["edge_anchors"] == [[40.0, 30.0, 7.0]]
    assert vf_steps[0]["args"]["control_points"] == [
        {"radius": 1.0, "ratio": 0.0},
        {"radius": 2.0, "ratio": 1.0},
    ]

    vf_pair = lower_var_fillet(
        {
            "id": "vf2",
            "type": "var_fillet",
            "edges": [{"near": [0.04, 0.03, 0.007]}],
            "start_radius": 0.001,
            "end_radius": 0.003,
        },
        ctx,
    )
    assert vf_pair[0]["args"]["start_radius"] == 1.0
    assert vf_pair[0]["args"]["end_radius"] == 3.0


def test_surface_cut_var_fillet_compiles_with_body_guard():
    graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "block", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02},
            {
                "id": "section",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.015},
                "frame": {"origin": [0, 0, 0.015], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.1, "height": 0.1}],
            },
            {"id": "plane", "type": "surface_planar", "sketch": "section"},
            {"id": "cut", "type": "surface_cut", "surface": "plane", "side": "positive"},
            {
                "id": "blend",
                "type": "var_fillet",
                "edges": [{"near": [0.04, 0.03, 0.007]}],
                "control_points": [{"radius": 0.001, "ratio": 0}, {"radius": 0.002, "ratio": 1}],
            },
        ],
    }
    plan = compile_ir_to_plan(graph)
    assert plan.ok is True
    assert plan.gaps == []
    guard_steps = [s for s in plan.steps if s["tool"] == "catia_set_active_body"]
    assert len(guard_steps) == 1
    assert guard_steps[0]["args"] == {"name": "PartBody"}
    assert plan.steps[-1]["tool"] == "catia_var_fillet"


def test_baseline_extracts_physics_inertia_tensor():
    inertia_data = {
        "volume_mm3": 96000.0,
        "area_mm2": 15200.0,
        "center_of_gravity_mm": {"x": 0.0, "y": 0.0, "z": 10.0},
        "inertia_matrix_kg_m2": [
            [3.2e-5, 0.0, 0.0],
            [0.0, 5.44e-5, 0.0],
            [0.0, 0.0, 8.0e-5],
        ],
    }
    bbox_mm = {"min": {"x": -40.0, "y": -30.0, "z": 0.0}, "max": {"x": 40.0, "y": 30.0, "z": 20.0}}
    b = catia_inertia_to_baseline(inertia_data, tight_bbox_mm=bbox_mm)
    assert b["inertia_com_kg_m2"] == {
        "Ixx": 3.2e-5,
        "Iyy": 5.44e-5,
        "Izz": 8.0e-5,
        "Ixy": 0.0,
        "Ixz": 0.0,
        "Iyz": 0.0,
        "inertia_product_sign": "physics",
    }
    cmp = compare_baselines(b, b, tier="core_strict")
    assert cmp["verdict"] == "PASS_CORE_STRICT"
    assert math.isclose(cmp["metrics"]["principal_inertia_rel"], 0.0, abs_tol=1e-12)
    assert math.isclose(cmp["metrics"]["principal_axis_deg"], 0.0, abs_tol=1e-12)


def test_l3_evidence_has_all_six_metrics_non_null():
    ev_dir = REPO_ROOT / "benchmarks" / "crosscad_evidence" / "evidence"
    files = sorted(ev_dir.glob("*.json"))
    assert len(files) == 13
    required = (
        "volume_rel",
        "surface_area_rel",
        "bbox_abs_m",
        "cg_dist_m",
        "principal_inertia_rel",
        "principal_axis_deg",
    )
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        assert doc["result"] == "PASS_CORE_STRICT", f.name
        metrics = doc["metrics"]
        for key in required:
            assert metrics.get(key) is not None, f"{f.name} missing metric {key}"


def test_exported_handoff_packages_are_valid():
    exp_dir = REPO_ROOT / "benchmarks" / "crosscad_exports"
    summary = json.loads((exp_dir / "manifest_summary.json").read_text(encoding="utf-8"))
    pkgs = summary["packages"]
    assert len(pkgs) >= 2
    for pkg in pkgs:
        pdir = REPO_ROOT / pkg["package_dir"]
        manifest = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["package_schema"] == "crosscad-package/1"
        ir = json.loads((pdir / "model.ir.json").read_text(encoding="utf-8"))
        rep = crosscad_ir.validate(ir)
        assert rep.errors == [], f"{pkg['name']}: {rep.errors}"
        base = json.loads((pdir / "baseline.json").read_text(encoding="utf-8"))
        assert "inertia_com_kg_m2" in base
        assert "tight_bbox_m" in base
        assert pkg["roundtrip_verdict"] == "PASS_CORE_STRICT"
        assert pkg["roundtrip_all_6_metrics"] is True
