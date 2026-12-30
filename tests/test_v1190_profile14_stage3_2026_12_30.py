# -*- coding: utf-8 -*-
"""Offline tests for CrossCAD-IR Profile 1.4.0 (RFC-003 Stage 3) support."""

from __future__ import annotations

import json
import math
from pathlib import Path

import crosscad_ir
import crosscad_ir.profiles as cx_profiles
import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.adapter import evaluate_fixture
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.dressup import lower_cosmetic_thread
from catia_mcp.crosscad.lowering.hole import lower_hole
from catia_mcp.crosscad.profile_gate import BATCH1_NODE_TYPES
from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_profile_14_node_coverage_and_tool_count_preserved() -> None:
    assert "cosmetic_thread" in BATCH1_NODE_TYPES
    assert "1.4" in cx_profiles.PROFILES_SUPPORTED
    srv = CATIAMCPServer(profile="full")
    core = CATIAMCPServer(profile="core")
    assert len(srv._tool_router) == 177
    assert len(core._tool_router) == 84


def test_lower_cosmetic_thread_si_to_mm() -> None:
    node = {
        "id": "th_shaft_m10",
        "type": "cosmetic_thread",
        "placement": "external",
        "face": {"kind": "cylinder", "near": [0.005, 0.0, 0.018], "radius": 0.005},
        "start_face": {"kind": "plane", "near": [0.002, 0.0, 0.026], "dir": [0.0, 0.0, 1.0]},
        "standard": "ISO_METRIC",
        "designation": "M10x1.5",
        "major_diameter": 0.01,
        "minor_diameter": 0.008376,
        "pitch": 0.0015,
        "depth": 0.012,
        "handedness": "right",
    }
    steps = lower_cosmetic_thread(node, {})
    assert len(steps) == 1
    assert steps[0]["tool"] == "_catia_cosmetic_thread"
    args = steps[0]["args"]
    assert args["major_diameter_mm"] == pytest.approx(10.0)
    assert args["minor_diameter_mm"] == pytest.approx(8.376)
    assert args["pitch_mm"] == pytest.approx(1.5)
    assert args["depth_mm"] == pytest.approx(12.0)
    assert args["face"]["near_mm"] == pytest.approx([5.0, 0.0, 18.0])
    assert args["face"]["radius_mm"] == pytest.approx(5.0)
    assert args["start_face"]["near_mm"] == pytest.approx([2.0, 0.0, 26.0])
    assert args["start_face"]["dir"] == [0.0, 0.0, 1.0]


def test_lower_hole_thread_and_multipoint() -> None:
    # 1. Blind threaded hole (P0-A2)
    h_th = {
        "id": "h_m10",
        "type": "hole",
        "point": [0.008, 0.006, 0.02],
        "axis": [0.0, 0.0, -1.0],
        "diameter": 0.0085,
        "depth": 0.015,
        "through": False,
        "thread": {
            "standard": "ISO_METRIC",
            "designation": "M10x1.5",
            "major_diameter": 0.01,
            "pitch": 0.0015,
            "depth": 0.012,
            "handedness": "right",
        },
    }
    steps_th = lower_hole(h_th, {})
    hole_step = next(s for s in steps_th if s["tool"] == "catia_hole")
    assert hole_step["args"]["diameter"] == pytest.approx(8.5)
    assert hole_step["args"]["depth"] == pytest.approx(15.0)
    assert hole_step["args"]["threaded"] is True
    assert hole_step["args"]["thread_diameter"] == pytest.approx(10.0)
    assert hole_step["args"]["thread_pitch"] == pytest.approx(1.5)
    assert hole_step["args"]["thread_depth"] == pytest.approx(12.0)
    assert hole_step["args"]["thread_side"] == "right"
    assert any(s["tool"] == "catia_sketch_point" for s in steps_th)

    # 2. Multi-point hole (P1-A1) — never puts (0, 0) in AddNewUserPattern locating sketch
    ctx: dict = {}
    h_mp = {
        "id": "h_bolts",
        "type": "hole",
        "points": [
            [-0.025, -0.015, 0.012],
            [0.025, -0.015, 0.012],
            [0.025, 0.015, 0.012],
            [-0.025, 0.015, 0.012],
        ],
        "axis": [0.0, 0.0, -1.0],
        "diameter": 0.006,
        "through": True,
    }
    steps_mp = lower_hole(h_mp, ctx)
    pat_step = steps_mp[-1]
    assert pat_step["tool"] == "catia_user_pattern"
    assert pat_step["args"]["count"] == 3
    assert pat_step["args"]["feature_name"] == "$node.h_bolts_seed"
    pt_steps = [s for s in steps_mp if s["tool"] == "catia_sketch_point"]
    assert len(pt_steps) == 3
    for ps in pt_steps:
        assert math.hypot(ps["args"]["x"], ps["args"]["y"]) > 1.0
    assert any(w["code"] == "FEATURE_SUBSTITUTION_MULTIPOINT_HOLE_TO_USER_PATTERN" for w in ctx["warnings"])


def test_compile_r2_04_v14_associative_chain() -> None:
    cx_repo = require_crosscad_ir_repo("r2_04_v14 compile test")
    ir_path = cx_repo / "trials/route2_complex_cases/cases/r2_04_v14_associative_curved_frame/model.ir.json"
    graph = json.loads(ir_path.read_text(encoding="utf-8"))
    plan = compile_ir_to_plan(graph, allow_partial=False)
    assert plan.ok, f"Compile failed: errors={plan.errors}, gaps={plan.gaps}"
    by_id = {s["id"]: s for s in plan.steps}
    assert by_id["sk_sweep_path"]["tool"] == "catia_gsd_circle"
    assert by_id["sk_sweep_path"]["args"]["radius"] == pytest.approx(80.0)
    assert by_id["sk_sweep_prof"]["tool"] == "_catia_assoc_attached_profile"
    assert by_id["sk_window_cut"]["tool"] == "_catia_assoc_attached_profile"
    assert by_id["sk_arm_boss"]["tool"] == "_catia_assoc_attached_profile"
    assert by_id["cut_window"]["tool"] == "_catia_pocket_from_ref"
    assert by_id["solid_arm_body"]["tool"] == "_catia_pad_from_ref"


def test_compile_associative_arc_sweep_v14() -> None:
    cx_repo = require_crosscad_ir_repo("associative_arc_sweep_v14 compile test")
    ir_path = cx_repo / "conformance/valid/core/associative_arc_sweep_v14.json"
    graph = json.loads(ir_path.read_text(encoding="utf-8"))
    plan = compile_ir_to_plan(graph, allow_partial=False)
    assert plan.ok, f"Compile failed: errors={plan.errors}, gaps={plan.gaps}"
    by_id = {s["id"]: s for s in plan.steps}
    assert by_id["sk_path"]["tool"] == "catia_gsd_circle"
    assert by_id["sk_path"]["args"]["radius"] == pytest.approx(50.0)
    assert by_id["sk_prof"]["tool"] == "_catia_assoc_attached_profile"
    assert by_id["sk_lug"]["tool"] == "_catia_assoc_attached_profile"
    assert by_id["sol_lug"]["tool"] == "_catia_pad_from_ref"


def test_conformance_58_fixtures_l1_and_l2_offline() -> None:
    cx_repo = require_crosscad_ir_repo("58/58 L1/L2 conformance test")
    manifest = json.loads((cx_repo / "conformance/manifest.json").read_text(encoding="utf-8"))
    fixtures = manifest["fixtures"]
    assert len(fixtures) == 58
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
            assert l2["accepted"] is True and l2["compiled"] is False and len(l2["gaps"]) > 0, f"L2 gap mismatch on {fx['path']}: {l2}"
            if exp_l2.startswith("gap:"):
                want_code = exp_l2.split(":", 1)[1]
                assert want_code in {g.get("code") for g in l2["gaps"]}, f"Missing gap code {want_code} in {l2}"
        elif exp_l2 == "reject":
            assert l2["accepted"] is False and l2["compiled"] is False, f"L2 reject mismatch on {fx['path']}: {l2}"
        else:
            raise AssertionError(f"Unexpected L2 expectation {exp_l2!r} for {fx['path']}")


def test_catia_mcp_max_file_under_limit() -> None:
    max_lines = 0
    max_path = ""
    for py_file in (REPO_ROOT / "catia_mcp").rglob("*.py"):
        lines = len(py_file.read_text(encoding="utf-8-sig").splitlines())
        if lines > max_lines:
            max_lines = lines
            max_path = str(py_file.relative_to(REPO_ROOT))
    assert max_lines < 2950, f"{max_path} has {max_lines} lines (>= 2950)"
