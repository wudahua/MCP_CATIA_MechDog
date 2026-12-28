# -*- coding: utf-8 -*-
"""Offline tests for v1.8.1 Creo handoff lowering fixes (hole on+center, chamfer rad->deg)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.dressup import lower_chamfer
from catia_mcp.crosscad.lowering.hole import lower_hole


def test_lower_hole_on_datum_and_center() -> None:
    node = {
        "id": "n3",
        "type": "hole",
        "diameter": 0.01,
        "through": True,
        "on": {"datum": "front", "offset": 0.02},
        "center": [0.02, 0.0],
    }
    steps = lower_hole(node, {})
    assert [s["tool"] for s in steps] == [
        "catia_create_sketch",
        "catia_sketch_circle",
        "catia_close_sketch",
        "catia_pocket",
    ]
    assert steps[0]["args"]["plane"] == {
        "type": "frame",
        "origin": [20.0, 0.0, 20.0],
        "u": [1.0, 0.0, 0.0],
        "v": [0.0, 1.0, 0.0],
    }
    assert steps[1]["args"]["radius"] == pytest.approx(5.0)
    assert steps[3]["args"] == {
        "direction": "reverse",
        "auto_flip": True,
        "through_all": True,
    }


def test_lower_hole_on_datum_zero_offset_uses_normal() -> None:
    node = {
        "id": "h0",
        "type": "hole",
        "diameter": 0.008,
        "depth": 0.006,
        "on": {"datum": "top", "offset": 0.0},
        "center": [0.01, -0.005],
    }
    steps = lower_hole(node, {})
    assert steps[0]["args"]["plane"]["origin"] == [10.0, 0.0, 5.0]
    assert steps[3]["args"] == {
        "direction": "normal",
        "auto_flip": True,
        "depth": 6.0,
    }


def test_lower_chamfer_converts_angle_radians_to_degrees() -> None:
    steps = lower_chamfer(
        {
            "id": "n3",
            "type": "chamfer",
            "distance": 0.002,
            "angle": math.pi / 4.0,
            "edges": [{"near": [0.0, 0.012, 0.045], "kind": "arc"}],
        },
        {},
    )
    assert len(steps) == 1
    assert steps[0]["tool"] == "catia_chamfer"
    assert steps[0]["args"]["length"] == pytest.approx(2.0)
    assert steps[0]["args"]["angle"] == pytest.approx(45.0)


@pytest.mark.parametrize(
    "pkg_name",
    ["creo_plate_with_hole_fillet", "creo_revolved_flanged_shaft"],
)
def test_compile_creo_handoff_packages_offline(pkg_name: str) -> None:
    cx_repo = require_crosscad_ir_repo(f"Creo handoff fixture {pkg_name}")
    ir_path = cx_repo / "handoff" / "creo" / pkg_name / "model.ir.json"
    if not ir_path.is_file():
        pytest.skip(f"Missing Creo handoff fixture in {cx_repo}: {pkg_name}")
    graph = json.loads(ir_path.read_text(encoding="utf-8-sig"))
    plan = compile_ir_to_plan(graph)
    assert plan.ok is True, f"errors={plan.errors} gaps={plan.gaps}"
    assert plan.errors == []
    assert plan.gaps == []
    if pkg_name == "creo_plate_with_hole_fillet":
        pocket = next(s for s in plan.steps if s["tool"] == "catia_pocket")
        assert pocket["args"]["direction"] == "reverse"
        assert pocket["args"]["through_all"] is True
        hole_sk = next(s for s in plan.steps if s["id"] == "n3_sk")
        assert hole_sk["args"]["plane"]["origin"] == [20.0, 0.0, 20.0]
    else:
        chamf = next(s for s in plan.steps if s["tool"] == "catia_chamfer")
        assert chamf["args"]["length"] == pytest.approx(2.0)
        assert chamf["args"]["angle"] == pytest.approx(45.0)
