# -*- coding: utf-8 -*-
"""Offline tests for Phase 8 Step 8.4 chirality/DOF invariants and 8Bar_Elevator runner."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from catia_mcp.crosscad.sketch_intent import (
    compare_sketch_edit_invariants,
    estimate_sketch_remaining_dof,
    sketch_endpoint_roles_snapshot,
    sketch_max_endpoint_gap_m,
    sketch_profile_signed_area_m2,
)
from scripts.phase8_step84_8bar_runner import dry_run_validate_package


def _make_obround_profile(pitch_m: float, r_m: float = 0.01, *, ccw: bool = True, gap_m: float = 0.0) -> list[dict]:
    hx = 0.5 * pitch_m
    if ccw:
        return [
            {"eid": "l_bot", "kind": "line", "x1": -hx, "y1": -r_m, "x2": hx, "y2": -r_m},
            {"eid": "a_right", "kind": "arc", "cx": hx, "cy": 0.0, "x1": hx, "y1": -r_m, "x2": hx, "y2": r_m, "ccw": True},
            {"eid": "l_top", "kind": "line", "x1": hx, "y1": r_m, "x2": -hx - gap_m, "y2": r_m},
            {"eid": "a_left", "kind": "arc", "cx": -hx, "cy": 0.0, "x1": -hx, "y1": r_m, "x2": -hx, "y2": -r_m, "ccw": True},
        ]
    return [
        {"eid": "l_bot", "kind": "line", "x1": hx, "y1": -r_m, "x2": -hx, "y2": -r_m},
        {"eid": "a_left", "kind": "arc", "cx": -hx, "cy": 0.0, "x1": -hx, "y1": -r_m, "x2": -hx, "y2": r_m, "ccw": False},
        {"eid": "l_top", "kind": "line", "x1": -hx, "y1": r_m, "x2": hx, "y2": r_m},
        {"eid": "a_right", "kind": "arc", "cx": hx, "cy": 0.0, "x1": hx, "y1": r_m, "x2": hx, "y2": -r_m, "ccw": False},
    ]


def test_signed_area_ccw_cw_and_endpoint_gap() -> None:
    pitch, r = 0.12, 0.01
    expected_abs = pitch * (2.0 * r) + math.pi * r * r

    ccw = _make_obround_profile(pitch, r, ccw=True)
    cw = _make_obround_profile(pitch, r, ccw=False)
    assert sketch_profile_signed_area_m2(ccw) == pytest.approx(expected_abs, rel=1e-9)
    assert sketch_profile_signed_area_m2(cw) == pytest.approx(-expected_abs, rel=1e-9)
    assert sketch_max_endpoint_gap_m(ccw) < 1e-12

    gapped = _make_obround_profile(pitch, r, ccw=True, gap_m=2e-6)
    assert sketch_max_endpoint_gap_m(gapped) == pytest.approx(2e-6, rel=1e-6)

    rect = [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.04, "height": 0.02}]
    assert sketch_profile_signed_area_m2(rect) == pytest.approx(0.0008, rel=1e-9)
    assert sketch_max_endpoint_gap_m(rect) == 0.0


def test_compare_sketch_edit_invariants_pass_and_failure_modes() -> None:
    base_constraints = [
        {"type": "coincident", "refs": [{"eid": "l_bot", "point": "end"}, {"eid": "a_right", "point": "start"}]},
        {"type": "coincident", "refs": [{"eid": "a_right", "point": "end"}, {"eid": "l_top", "point": "start"}]},
        {"type": "coincident", "refs": [{"eid": "l_top", "point": "end"}, {"eid": "a_left", "point": "start"}]},
        {"type": "coincident", "refs": [{"eid": "a_left", "point": "end"}, {"eid": "l_bot", "point": "start"}]},
        {"type": "horizontal", "refs": [{"eid": "l_bot"}]},
        {"type": "horizontal", "refs": [{"eid": "l_top"}]},
        {"type": "tangent", "refs": [{"eid": "l_bot"}, {"eid": "a_right"}]},
        {"type": "tangent", "refs": [{"eid": "l_top"}, {"eid": "a_left"}]},
    ]
    sk_before = {
        "id": "sk_arm",
        "type": "sketch",
        "profile": _make_obround_profile(0.12, 0.01, ccw=True),
        "constraints": base_constraints,
        "dimensions": [
            {"type": "length", "value": 0.12, "unit": "m", "driving": True, "refs": [{"eid": "l_bot"}]},
            {"type": "radius", "value": 0.01, "unit": "m", "driving": True, "refs": [{"eid": "a_right"}]},
        ],
    }
    sk_after_ok = {
        **sk_before,
        "profile": _make_obround_profile(0.15, 0.01, ccw=True),
        "dimensions": [
            {"type": "length", "value": 0.15, "unit": "m", "driving": True, "refs": [{"eid": "l_bot"}]},
            {"type": "radius", "value": 0.01, "unit": "m", "driving": True, "refs": [{"eid": "a_right"}]},
        ],
    }
    snap = sketch_endpoint_roles_snapshot(sk_before["profile"])
    assert set(snap) == {"l_bot", "a_right", "l_top", "a_left"}
    assert "left_tangent" in snap["a_left"]["points"]

    # 2*4 (lines) + 2*5 (arcs) = 18; constraints remove 4*2 + 4*1 = 12; dims remove 2 -> DOF = 4
    assert estimate_sketch_remaining_dof(sk_before) == 4
    assert estimate_sketch_remaining_dof(sk_after_ok) == 4

    ok_cmp = compare_sketch_edit_invariants(sk_before, sk_after_ok)
    assert ok_cmp["passed"] is True
    assert ok_cmp["chirality_preserved"] is True
    assert ok_cmp["closure_preserved"] is True
    assert ok_cmp["endpoint_roles_consistent"] is True
    assert ok_cmp["remaining_dof_consistent"] is True
    assert len(ok_cmp["invariants"]) == 3
    assert all(inv["measured_on_state"] == "post_reload" and inv["passed"] for inv in ok_cmp["invariants"])

    # Chirality flip MUST fail
    sk_flipped = {**sk_before, "profile": _make_obround_profile(0.12, 0.01, ccw=False)}
    flip_cmp = compare_sketch_edit_invariants(sk_before, sk_flipped)
    assert flip_cmp["chirality_preserved"] is False
    assert flip_cmp["passed"] is False

    # Dropped constraint -> DOF jump MUST fail
    sk_dof_drop = {**sk_after_ok, "constraints": base_constraints[:-1]}
    dof_cmp = compare_sketch_edit_invariants(sk_before, sk_dof_drop)
    assert dof_cmp["dof_after"] == dof_cmp["dof_before"] + 1
    assert dof_cmp["remaining_dof_consistent"] is False
    assert dof_cmp["passed"] is False

    # Degenerate zero-length line MUST fail role continuity
    degen_prof = list(_make_obround_profile(0.15, 0.01, ccw=True))
    degen_prof[0] = {"eid": "l_bot", "kind": "line", "x1": 0.0, "y1": -0.01, "x2": 0.0, "y2": -0.01}
    degen_cmp = compare_sketch_edit_invariants(sk_before, {**sk_after_ok, "profile": degen_prof})
    assert degen_cmp["endpoint_roles_consistent"] is False
    assert degen_cmp["passed"] is False


def test_dry_run_validate_package_on_synthetic_mini_assembly(tmp_path: Path) -> None:
    pkg = tmp_path / "sw_mini_8bar"
    (pkg / "parts").mkdir(parents=True)
    (pkg / "assemblies").mkdir(parents=True)

    base_ir = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_b",
                "type": "sketch",
                "sketch_mode": "hybrid",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": _make_obround_profile(0.06, 0.01, ccw=True),
                "constraints": [
                    {"type": "horizontal", "refs": [{"eid": "l_bot"}]},
                    {"type": "horizontal", "refs": [{"eid": "l_top"}]},
                ],
                "dimensions": [
                    {"type": "length", "value": 0.06, "unit": "m", "driving": True, "refs": [{"eid": "l_bot"}]},
                ],
                "intent_summary": {
                    "source_is_fully_defined": False,
                    "source_constraint_count": 2,
                    "source_dimension_count": 1,
                    "exported_constraint_count": 2,
                    "exported_dimension_count": 1,
                    "dropped_external_relations": 0,
                    "dropped_drift_constraints": 0,
                    "dropped_drift_dimensions": 0,
                },
            },
            {"id": "pad_b", "type": "extrude", "sketch": "sk_b", "depth": 0.01, "operation": "boss"},
        ],
    }
    arm_ir = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk_a",
                "type": "sketch",
                "ref": {"datum": "front", "offset": 0.0},
                "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
                "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "radius": 0.005}],
            },
            {"id": "pad_a", "type": "extrude", "sketch": "sk_a", "depth": 0.02, "operation": "boss"},
        ],
    }
    asm_ir = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "base",
                "type": "component",
                "source": {"path": "../parts/base.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.0, 0.0, 0.0, 1.0],
                "fixed": True,
            },
            {
                "id": "arm",
                "type": "component",
                "source": {"path": "../parts/arm.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.02, 0.0, 0.0, 1.0],
            },
            {
                "id": "m_conc",
                "type": "mate",
                "mate_type": "coincident",
                "sides": [
                    {"component": "base", "anchor": {"kind": "circle", "near": [0.03, 0.0, 0.01], "dir": [0.0, 0.0, 1.0], "radius": 0.01}},
                    {"component": "arm", "anchor": {"kind": "circle", "near": [0.0, 0.0, 0.02], "dir": [0.0, 0.0, 1.0], "radius": 0.005}},
                ],
            },
        ],
    }
    (pkg / "manifest.json").write_text(json.dumps({"package_version": "crosscad-package/1", "kind": "assembly"}), encoding="utf-8")
    (pkg / "baseline.json").write_text(json.dumps({"source_cad": "solidworks", "units": "meters", "volume_m3": 1e-6}), encoding="utf-8")
    (pkg / "parts" / "base.ir.json").write_text(json.dumps(base_ir), encoding="utf-8")
    (pkg / "parts" / "base.baseline.json").write_text(json.dumps({"source_cad": "solidworks", "units": "meters", "volume_m3": 1e-6}), encoding="utf-8")
    (pkg / "parts" / "arm.ir.json").write_text(json.dumps(arm_ir), encoding="utf-8")
    (pkg / "parts" / "arm.baseline.json").write_text(json.dumps({"source_cad": "solidworks", "units": "meters", "volume_m3": 1e-6}), encoding="utf-8")
    (pkg / "assemblies" / "mini.ir.json").write_text(json.dumps(asm_ir), encoding="utf-8")

    res = dry_run_validate_package(pkg)
    assert res["ok"] is True, res["errors"]
    assert res["parts_count"] == 2
    assert res["assemblies_count"] == 1
    assert res["sketches_total"] == 2
    assert res["verify_export_ok"] is True
    assert res["compile_ok"] is True
    assert res["max_endpoint_gap_m"] < 1e-12
