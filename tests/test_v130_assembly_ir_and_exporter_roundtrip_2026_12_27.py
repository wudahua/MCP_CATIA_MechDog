# -*- coding: utf-8 -*-
"""Tests for MCP_CATIA_MechDog v1.3.0: pure-IR assembly execution & 2B pattern/mirror roundtrips."""

from __future__ import annotations

import json
from pathlib import Path

import crosscad_ir

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.executor import _resolve_child_ir_path, _resolve_node_refs
from catia_mcp.crosscad.lowering.pattern import (
    lower_circular_pattern,
    lower_linear_pattern,
    lower_mirror,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pattern_and_mirror_lowerers_emit_valid_catia_args():
    ctx: dict = {}

    lp = lower_linear_pattern(
        {
            "id": "lp1",
            "type": "linear_pattern",
            "feature": "hole1",
            "direction": "-x",
            "count": 3,
            "spacing": 0.02,
            "count2": 2,
            "spacing2": 0.015,
            "direction2": "y",
        },
        ctx,
    )
    assert lp[0]["tool"] == "catia_rect_pattern"
    assert lp[0]["args"] == {
        "dir1_count": 3,
        "dir1_spacing": 20.0,
        "dir1_axis": "x",
        "reverse_dir1": True,
        "dir2_count": 2,
        "dir2_spacing": 15.0,
        "dir2_axis": "y",
        "feature_name": "$node.hole1",
    }

    cp = lower_circular_pattern(
        {
            "id": "cp1",
            "type": "circular_pattern",
            "feature": "hole1",
            "axis": {"datums": ["top", "right"]},
            "count": 4,
            "angle_deg": 360.0,
        },
        ctx,
    )
    assert cp[0]["tool"] == "catia_circ_pattern"
    assert cp[0]["args"]["count"] == 4
    assert cp[0]["args"]["axis"] == "z"
    assert cp[0]["args"]["angular_spacing"] == 90.0
    assert cp[0]["args"]["reverse"] is True
    assert cp[0]["args"]["feature_name"] == "$node.hole1"

    mir = lower_mirror(
        {"id": "m1", "type": "mirror", "plane": "right", "features": ["pad1"]},
        ctx,
    )
    assert mir[0]["tool"] == "catia_mirror"
    assert mir[0]["args"] == {"plane": "yz"}
    assert "feature_name" not in mir[0]["args"]


def test_resolve_node_refs_and_child_ir_path():
    resolved = _resolve_node_refs(
        {"feature_name": "$node.h1", "other": "$node.missing", "count": 4},
        {"h1": "孔.1"},
    )
    assert resolved == {"feature_name": "孔.1", "count": 4}

    base = REPO_ROOT / "benchmarks" / "crosscad_exports" / "catia_block_pin_assembly"
    child = _resolve_child_ir_path("parts/block.ir.json", base)
    assert child == (base / "parts" / "block.ir.json").resolve()
    assert child.is_file()


def test_all_four_part_handoff_bundles_and_assembly_compile():
    exp_dir = REPO_ROOT / "benchmarks" / "crosscad_exports"
    summary = json.loads((exp_dir / "manifest_summary.json").read_text(encoding="utf-8"))
    pkgs = summary["packages"]
    assert len(pkgs) == 4
    for pkg in pkgs:
        pdir = REPO_ROOT / pkg["package_dir"]
        ir = json.loads((pdir / "model.ir.json").read_text(encoding="utf-8"))
        assert crosscad_ir.validate(ir).errors == []
        assert compile_ir_to_plan(ir).ok is True
        assert pkg["roundtrip_verdict"] == "PASS_CORE_STRICT"
        assert pkg["roundtrip_all_6_metrics"] is True

    asm_ir = json.loads((exp_dir / "catia_block_pin_assembly" / "assembly.ir.json").read_text(encoding="utf-8"))
    assert crosscad_ir.validate(asm_ir).errors == []
    assert compile_ir_to_plan(asm_ir).ok is True
