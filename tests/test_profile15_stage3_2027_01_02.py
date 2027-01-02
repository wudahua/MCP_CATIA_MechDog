# -*- coding: utf-8 -*-
"""Offline tests for CrossCAD-IR Profile 1.5.0 (RFC-004 Stage 3)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import crosscad_ir.profiles as cx_profiles
import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.dressup import lower_fillet
from catia_mcp.crosscad.lowering.region_filter import filter_sketch_for_region_anchors
from catia_mcp.crosscad.profile_gate import BATCH1_NODE_TYPES
from catia_mcp.crosscad.sketch_intent import (
    check_intent_drift_dimension,
    compute_virtual_sharp_m,
)
from catia_mcp.results import ArgumentRejected

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_profile_15_supported_and_base_brep_registered() -> None:
    import crosscad_ir

    assert crosscad_ir.__version__ == "1.5.0"
    assert "1.5" in cx_profiles.PROFILES_SUPPORTED
    assert cx_profiles.load("1.5")["status"] == "frozen"
    assert "base_brep" in BATCH1_NODE_TYPES


def test_conformance_70_fixtures_l1_and_l2_offline() -> None:
    cx_repo = require_crosscad_ir_repo("70/70 L1/L2 conformance test")
    manifest = json.loads((cx_repo / "conformance/manifest.json").read_text(encoding="utf-8"))
    fixtures = manifest["fixtures"]
    assert len(fixtures) == 70
    for fx in fixtures:
        fx_path = cx_repo / fx["path"]
        graph = json.loads(fx_path.read_text(encoding="utf-8-sig"))
        exp_l1 = fx["expect"]["L1"]["catia"]
        exp_l2 = fx["expect"]["L2"]["catia"]
        l1 = evaluate_fixture(graph, level="L1")
        assert l1["native_called"] is False
        assert l1["accepted"] == (exp_l1 == "accept"), f"L1 mismatch on {fx['path']}: exp={exp_l1}, got={l1}"
        l2 = evaluate_fixture(graph, level="L2")
        assert l2["native_called"] is False
        if exp_l2 == "compiled":
            assert l2["accepted"] is True and l2["compiled"] is True, f"L2 mismatch on {fx['path']}: {l2}"
        elif exp_l2 == "gap" or exp_l2.startswith("gap:"):
            assert l2["accepted"] is True and l2["compiled"] is False and len(l2["gaps"]) > 0
        elif exp_l2 == "reject":
            assert l2["accepted"] is False and l2["compiled"] is False, f"L2 reject mismatch on {fx['path']}: {l2}"
        else:
            raise AssertionError(f"Unexpected L2 expectation {exp_l2!r} for {fx['path']}")


def test_p1_ext_sweep_twist_and_curve_pattern_fail_closed() -> None:
    f_xy = {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    swp = {
        "schema_version": "crosscad-ir/1.5",
        "profile_version": "1.5.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "p1", "type": "sketch", "frame": f_xy, "profile": [{"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.1, "y2": 0.0}]},
            {"id": "s1", "type": "sketch", "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [0.0, 0.0, -1.0], "ydir": [0.0, 1.0, 0.0]}, "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.01}]},
            {"id": "sw1", "type": "sweep", "sketch": "s1", "path": "p1", "twist_ctrl": "constant_twist_along_path", "twist_angle": math.pi / 2.0},
        ],
    }
    res_s = evaluate_fixture(swp, level="L2")
    assert res_s["native_called"] is False
    assert res_s["compiled"] is False
    assert any(g.get("code") == "GAP_UNSUPPORTED_SUBMODE" for g in res_s["gaps"])

    cp = {
        "schema_version": "crosscad-ir/1.5",
        "profile_version": "1.5.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "box", "width": 0.01, "depth": 0.01, "height": 0.01},
            {"id": "c1", "type": "sketch", "frame": f_xy, "profile": [{"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.1, "y2": 0.0}]},
            {"id": "cp1", "type": "curve_pattern", "curve": "c1", "feature": "b1", "count": 4, "spacing": 0.02, "alignment": "tangent_to_curve"},
        ],
    }
    res_c = evaluate_fixture(cp, level="L2")
    assert res_c["native_called"] is False
    assert res_c["compiled"] is False
    assert any(g.get("code") == "GAP_UNSUPPORTED_SUBMODE" for g in res_c["gaps"])


def test_p0_2_region_filter_expected_area_and_excluded_points() -> None:
    sk = {
        "id": "sk1",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            {"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.04},
            {"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.02},
        ],
    }
    exact_area = math.pi * (0.02 ** 2 - 0.01 ** 2)
    filtered, meta = filter_sketch_for_region_anchors(
        sk,
        [{"interior_point": [0.015, 0.0], "excluded_points": [[0.0, 0.0]], "expected_area_m2": exact_area}],
    )
    assert meta["applied"] is True
    assert len(filtered["profile"]) == 2
    assert meta["area_rel_error"] < 1e-6

    with pytest.raises(ArgumentRejected) as exc_info:
        filter_sketch_for_region_anchors(
            sk,
            [{"interior_point": [0.015, 0.0], "excluded_points": [[0.0, 0.0]], "expected_area_m2": exact_area * 2.0}],
        )
    assert exc_info.value.code == "REGION_ANCHOR_AREA_MISMATCH"


def test_p0_3_virtual_sharp_math_and_drift() -> None:
    profile_by_eid = {
        "e1": {"eid": "e1", "kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.03, "y2": 0.0},
        "e3": {"eid": "e3", "kind": "line", "x1": 0.04, "y1": 0.01, "x2": 0.04, "y2": 0.03},
        "e_par": {"eid": "e_par", "kind": "line", "x1": 0.0, "y1": 0.01, "x2": 0.03, "y2": 0.01},
    }
    pt = compute_virtual_sharp_m({"eid1": "e1", "eid2": "e3"}, profile_by_eid)
    assert pt is not None
    assert pt[0] == pytest.approx(0.04)
    assert pt[1] == pytest.approx(0.0)
    assert compute_virtual_sharp_m({"eid1": "e1", "eid2": "e_par"}, profile_by_eid) is None

    dim_ok = {
        "type": "horizontal_distance",
        "value": 0.04,
        "refs": [{"eid": "@origin", "point": "center"}, {"virtual_sharp": {"eid1": "e1", "eid2": "e3"}}],
    }
    assert check_intent_drift_dimension(dim_ok, profile_by_eid) is True
    dim_bad = dict(dim_ok, value=0.042)
    assert check_intent_drift_dimension(dim_bad, profile_by_eid) is False


def test_p0_4_and_p1_3_lowering() -> None:
    fil_node = {
        "id": "fil1",
        "type": "fillet",
        "radius": 0.002,
        "edges": [
            {
                "kind": "circle",
                "near": [0.01, 0.0, 0.03],
                "radius": 0.01,
                "full_loop": True,
                "adjacent_normals": [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0]],
            }
        ],
    }
    steps = lower_fillet(fil_node, {})
    assert steps[0]["args"]["propagation"] == "tangency"
    assert steps[0]["args"]["edge_anchor_hints"][0]["full_loop"] is True
    assert len(steps[0]["args"]["edge_anchor_hints"][0]["adjacent_normals"]) == 2

    hb_graph = {
        "schema_version": "crosscad-ir/1.5",
        "profile_version": "1.5.0",
        "transfer_tier": "hybrid_brep",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "base1",
                "type": "base_brep",
                "step_file": "base/part.step",
                "step_sha256": "a" * 64,
                "step_units": "millimeters",
                "body_count": 1,
            },
            {"id": "h1", "type": "hole", "point": [0.01, 0.01, 0.02], "axis": [0.0, 0.0, -1.0], "diameter": 0.006, "through": True},
        ],
    }
    plan = compile_ir_to_plan(hb_graph, allow_partial=False)
    assert plan.ok is True
    assert plan.transfer_tier == "hybrid_brep"
    assert plan.steps[0]["tool"] == "_catia_base_brep"


def test_p0_1a_and_p0_1b_compile_to_v15_runtime() -> None:
    cx_repo = require_crosscad_ir_repo("v1.5 extrude compile test")
    for fn in ("extrude_draft_outer_cut_v15.json", "extrude_two_sided_thin_v15.json"):
        g = json.loads((cx_repo / "conformance/valid/core" / fn).read_text(encoding="utf-8"))
        plan = compile_ir_to_plan(g, allow_partial=False)
        assert plan.ok is True, f"{fn} compile failed: {plan.errors} {plan.gaps}"
        v15_steps = [s for s in plan.steps if s["tool"] == "_catia_extrude_v15"]
        assert v15_steps
        if fn == "extrude_draft_outer_cut_v15.json":
            assert g["nodes"][2].get("reversed") is True
            assert v15_steps[0]["args"]["reversed"] is True
            assert v15_steps[0]["args"]["world_dir"] == [0.0, 0.0, -1.0]
