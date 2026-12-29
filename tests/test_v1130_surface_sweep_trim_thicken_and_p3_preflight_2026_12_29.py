# -*- coding: utf-8 -*-
"""Offline unit tests for v1.13.0 (surface_sweep, trim_surface, thicken & Phase 3 preflight)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
from crosscad_ir import validate as cx_validate

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.surface import (
    lower_surface_sweep,
    lower_thicken,
    lower_trim_surface,
)
from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "benchmarks") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

import phase3_preflight_l4 as p3  # noqa: E402


def test_lower_surface_sweep_and_validation() -> None:
    steps = lower_surface_sweep(
        {"id": "sw1", "type": "surface_sweep", "sketch": "sk_sec", "path": "sk_arc"},
        {},
    )
    assert len(steps) == 1
    assert steps[0]["tool"] == "catia_gsd_sweep"
    assert steps[0]["args"] == {"profile": "sk_sec", "guide": "sk_arc", "name": "sw1"}

    with pytest.raises(ArgumentRejected):
        lower_surface_sweep({"id": "sw_bad", "type": "surface_sweep", "sketch": "a", "path": "a"}, {})
    with pytest.raises(ArgumentRejected):
        lower_surface_sweep({"id": "sw_miss", "type": "surface_sweep", "sketch": "a"}, {})


def test_lower_trim_surface_split_and_mutual() -> None:
    s_keep = lower_trim_surface(
        {
            "id": "tr1",
            "type": "trim_surface",
            "surface": "sw_pipe",
            "trim_tool": "pl_cut",
            "pick_points": [[0.05, 0.03, 0.0]],
        },
        {},
    )
    assert len(s_keep) == 1
    assert s_keep[0]["tool"] == "catia_gsd_split"
    assert s_keep[0]["args"]["keep_point"] == pytest.approx([50.0, 30.0, 0.0])
    assert s_keep[0]["args"]["keep_side"] is True

    s_mut = lower_trim_surface(
        {
            "id": "tr_mut",
            "type": "trim_surface",
            "mutual": True,
            "surface_bodies": ["s1", "s2"],
            "pick_points": [[0.01, 0.02, 0.0]],
        },
        {},
    )
    assert s_mut[0]["tool"] == "catia_gsd_trim"
    assert s_mut[0]["args"] == {"element1": "s1", "element2": "s2", "name": "tr_mut"}

    with pytest.raises(ArgumentRejected):
        lower_trim_surface({"id": "tr_nopick", "type": "trim_surface", "surface": "s1", "trim_tool": "s2"}, {})
    with pytest.raises(ArgumentRejected):
        lower_trim_surface(
            {"id": "tr_badmut", "type": "trim_surface", "mutual": True, "surface_bodies": ["s1"], "pick_points": [[0, 0, 0]]},
            {},
        )


def test_lower_thicken_d6_sides() -> None:
    s1 = lower_thicken({"id": "th1", "type": "thicken", "surface": "s", "thickness": 0.002, "side": "side1"}, {})
    assert s1[0]["tool"] == "catia_gsd_thick_surface"
    assert s1[0]["args"] == {"surface": "s", "thickness1": pytest.approx(2.0), "thickness2": 0.0}

    s2 = lower_thicken({"id": "th2", "type": "thicken", "surface": "s", "thickness": 0.002, "side": "side2"}, {})
    assert s2[0]["args"] == {"surface": "s", "thickness1": 0.0, "thickness2": pytest.approx(2.0)}

    # D6: side="both" means T per side (2T total)
    sb = lower_thicken({"id": "thb", "type": "thicken", "surface": "s", "thickness": 0.002, "side": "both"}, {})
    assert sb[0]["args"] == {"surface": "s", "thickness1": pytest.approx(2.0), "thickness2": pytest.approx(2.0)}

    with pytest.raises(ArgumentRejected):
        lower_thicken({"id": "th_bad", "type": "thicken", "surface": "s", "thickness": 0.0}, {})
    with pytest.raises(ArgumentRejected):
        lower_thicken({"id": "th_side", "type": "thicken", "surface": "s", "thickness": 0.002, "side": "invalid"}, {})


def test_gsd_split_schema_exposes_keep_point() -> None:
    srv = CATIAMCPServer()
    props = srv._schemas["catia_gsd_split"]["properties"]
    assert "keep_point" in props
    assert "keep_side" in props


def test_phase3_pilot_graphs_validate_and_compile() -> None:
    for name, graph in [
        ("plate_a", p3.build_ab_plate_ir("through")),
        ("plate_b", p3.build_ab_plate_ir("blind")),
        ("mounting_plate", p3.build_mounting_plate_ir()),
        ("elbow_pipe", p3.build_elbow_pipe_ir()),
    ]:
        vrep = cx_validate(graph)
        assert vrep.errors == [], f"{name} L0 errors: {vrep.errors}"
        plan = compile_ir_to_plan(graph)
        assert plan.ok is True, f"{name} L2 failed: errors={plan.errors} gaps={plan.gaps}"

    # Verify analytical formulas match v6.0 §4.2
    exp = p3.elbow_pipe_expected(60.0, 10.0, 60.0, 2.0, "side1")
    assert exp["area_sweep_mm2"] == pytest.approx(600.0 * math.pi * math.pi, rel=1e-9)
    assert exp["area_trim_mm2"] == pytest.approx(400.0 * math.pi * math.pi, rel=1e-9)
    assert exp["volume_mm3"] == pytest.approx(880.0 * math.pi * math.pi, rel=1e-9)
    exp2 = p3.elbow_pipe_expected(75.0, 12.0, 60.0, 2.0, "side1")
    assert exp2["volume_mm3"] == pytest.approx(1300.0 * math.pi * math.pi, rel=1e-9)
    assert p3.ab_plate_expected("blind", 20.0) - p3.ab_plate_expected("through", 20.0) == pytest.approx(
        250.0 * math.pi, rel=1e-9
    )
    assert p3.ab_plate_expected("blind", 15.0) - p3.ab_plate_expected("through", 15.0) == pytest.approx(
        125.0 * math.pi, rel=1e-9
    )


def test_l4_four_refusal_counterexamples() -> None:
    # 1. MultipleCandidates
    r1 = p3.check_l4_edit_preconditions(
        candidates=["Sub.1/Plate.1", "Sub.2/Plate.1"],
        target_path="Plate.1",
        expected_thickness_mm=10.0,
        observed_thickness_mm=10.0,
        regen_ok=True,
        previous_volume_mm3=100.0,
        new_volume_mm3=200.0,
    )
    assert r1["allow_commit"] is False and r1["reason"] == "MultipleCandidates"

    # 2. ConflictingIdentities / Stale receipt (18 mm vs 20 mm)
    r2 = p3.check_l4_edit_preconditions(
        candidates=["Plate.1"],
        target_path="Plate.1",
        expected_thickness_mm=20.0,
        observed_thickness_mm=18.0,
        regen_ok=True,
        previous_volume_mm3=200.0,
        new_volume_mm3=150.0,
    )
    assert r2["allow_commit"] is False and r2["reason"] == "ConflictingIdentities"

    # 3. RegenOrStaleVolume
    r3a = p3.check_l4_edit_preconditions(
        candidates=["Plate.1"],
        target_path="Plate.1",
        expected_thickness_mm=10.0,
        observed_thickness_mm=10.0,
        regen_ok=False,
        previous_volume_mm3=100.0,
        new_volume_mm3=None,
    )
    assert r3a["allow_commit"] is False and r3a["reason"] == "RegenFailed"
    r3b = p3.check_l4_edit_preconditions(
        candidates=["Plate.1"],
        target_path="Plate.1",
        expected_thickness_mm=10.0,
        observed_thickness_mm=10.0,
        regen_ok=True,
        previous_volume_mm3=100.0,
        new_volume_mm3=100.0,
    )
    assert r3b["allow_commit"] is False and r3b["reason"] == "DifferentEvaluation"

    # 4. SilentLoss (through-all hole silently became fixed blind depth)
    v_thr = p3.ab_plate_expected("through", 20.0)
    v_bld = p3.ab_plate_expected("blind", 20.0)
    r4 = p3.check_l4_edit_preconditions(
        candidates=["PlateA.1"],
        target_path="PlateA.1",
        expected_thickness_mm=10.0,
        observed_thickness_mm=10.0,
        regen_ok=True,
        previous_volume_mm3=p3.ab_plate_expected("through", 10.0),
        new_volume_mm3=v_bld,
        expect_through_hole=True,
        expected_through_vol_mm3=v_thr,
        expected_blind_vol_mm3=v_bld,
    )
    assert r4["allow_commit"] is False and r4["reason"] == "SilentLoss" and r4["silent_loss"] is True

    # Positive pass
    ok = p3.check_l4_edit_preconditions(
        candidates=["PlateA.1"],
        target_path="PlateA.1",
        expected_thickness_mm=10.0,
        observed_thickness_mm=10.0,
        regen_ok=True,
        previous_volume_mm3=p3.ab_plate_expected("through", 10.0),
        new_volume_mm3=v_thr,
        expect_through_hole=True,
        expected_through_vol_mm3=v_thr,
        expected_blind_vol_mm3=v_bld,
    )
    assert ok["allow_commit"] is True and ok["verdict"] == "PASS"
