# -*- coding: utf-8 -*-
"""Tests for MCP_CATIA_MechDog v1.2.0: document/ split, 15/15 L0, exporter expansion, assembly handoff."""

from __future__ import annotations

import json
import math
from pathlib import Path

import crosscad_ir
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.surface import lower_box, lower_surface_revolve, lower_sweep
from catia_mcp.tools.document import DocumentTools

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_document_subpackage_and_no_oversized_files():
    doc_pkg = REPO_ROOT / "catia_mcp" / "tools" / "document"
    assert doc_pkg.is_dir()
    assert not (REPO_ROOT / "catia_mcp" / "tools" / "document.py").exists()
    for mod in ("__init__.py", "lifecycle.py", "storage.py", "session.py"):
        assert (doc_pkg / mod).is_file()
    assert (REPO_ROOT / "catia_mcp" / "tools" / "_schemas" / "document.py").is_file()
    assert len(DocumentTools(connection=None).get_tool_definitions()) == 12

    oversized = [
        (str(p.relative_to(REPO_ROOT)), len(p.read_text(encoding="utf-8").splitlines()))
        for p in (REPO_ROOT / "catia_mcp").rglob("*.py")
        if len(p.read_text(encoding="utf-8").splitlines()) >= 3500
    ]
    assert oversized == [], f"Files >= 3500 lines: {oversized}"


def test_box_ref_datum_and_surface_revolve_and_sweep_lowering():
    ctx: dict = {
        "sketch_frames": {
            "rev_sk": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        }
    }
    b_front = lower_box({"id": "b1", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02, "ref": {"datum": "front", "offset": 0.01}}, ctx)
    assert b_front[0]["args"]["plane"]["origin"] == [0.0, 0.0, 10.0]
    assert b_front[0]["args"]["plane"]["u"] == [1.0, 0.0, 0.0]
    assert b_front[0]["args"]["plane"]["v"] == [0.0, 1.0, 0.0]

    b_top = lower_box({"id": "b2", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02, "ref": {"datum": "top", "offset": 0.005}}, ctx)
    assert b_top[0]["args"]["plane"]["origin"] == [0.0, 5.0, 0.0]
    assert b_top[0]["args"]["plane"]["v"] == [0.0, 0.0, -1.0]

    b_right = lower_box({"id": "b3", "type": "box", "width": 0.08, "depth": 0.06, "height": 0.02, "ref": {"datum": "right"}}, ctx)
    assert b_right[0]["args"]["plane"]["origin"] == [0.0, 0.0, 0.0]
    assert b_right[0]["args"]["plane"]["u"] == [0.0, 1.0, 0.0]

    sr = lower_surface_revolve({"id": "rev1", "type": "surface_revolve", "sketch": "rev_sk", "angle": math.pi}, ctx)
    assert sr[0]["tool"] == "catia_gsd_revolve"
    assert sr[0]["args"]["axis"] == "y"
    assert sr[0]["args"]["angle1"] == 180.0

    sw_boss = lower_sweep({"id": "sw1", "type": "sweep", "sketch": "prof", "path": "path_sk", "operation": "boss"}, ctx)
    assert [s["tool"] for s in sw_boss] == ["catia_gsd_sweep", "catia_gsd_close_surface"]

    sw_tube = lower_sweep({"id": "sw2", "type": "sweep", "circular_diameter": 0.01, "path": "path_sk", "operation": "boss"}, ctx)
    assert sw_tube[0]["tool"] == "catia_solid_tube"
    assert sw_tube[0]["args"]["radius"] == 5.0

    sw_cut = lower_sweep({"id": "sw3", "type": "sweep", "sketch": "prof", "path": "path_sk", "operation": "cut"}, ctx)
    assert sw_cut[0]["tool"] == "catia_sweep_cut"


def test_full_crosscad_l0_sweep_15_of_15():
    import crosscad_ir.profiles as cx_profiles

    supports_13 = "1.3" in getattr(cx_profiles, "PROFILES_SUPPORTED", ())
    cx_conf = require_crosscad_ir_repo("full L0 conformance sweep") / "conformance"
    assert cx_conf.is_dir(), f"Missing conformance directory: {cx_conf}"
    val_files = sorted(cx_conf.rglob("valid/**/*.json"))
    inv_files = sorted(cx_conf.rglob("invalid/**/*.json"))
    assert len(val_files) >= 15, f"Expected >= 15 valid L0 fixtures, got {len(val_files)}"
    assert len(inv_files) >= 1, f"Expected >= 1 invalid L0 fixtures, got {len(inv_files)}"
    for fp in val_files:
        doc = json.loads(fp.read_text(encoding="utf-8-sig"))
        if doc.get("schema_version") == "crosscad-ir/1.3" and not supports_13:
            continue
        plan = compile_ir_to_plan(doc)
        if fp.name == "sheet_metal_edge_flange_v13.json":
            assert plan.accepted is True and plan.ok is False
            assert any(g["code"] == "GAP_NO_SHEET_METAL_GEOMETRY" for g in plan.gaps)
        else:
            assert plan.ok is True, f"Expected valid compile for {fp.name}: {plan.errors} {plan.gaps}"
    for fp in inv_files:
        doc = json.loads(fp.read_text(encoding="utf-8-sig"))
        if doc.get("schema_version") == "crosscad-ir/1.3" and not supports_13:
            continue
        plan = compile_ir_to_plan(doc)
        assert plan.ok is False, f"Expected invalid reject for {fp.name}"


def test_assembly_handoff_bundle_valid():
    asm_dir = REPO_ROOT / "benchmarks" / "crosscad_exports" / "catia_block_pin_assembly"
    manifest = json.loads((asm_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_schema"] == "crosscad-package/1"
    assert manifest["kind"] == "assembly"
    for rel in ("assembly.ir.json", "parts/block.ir.json", "parts/pin.ir.json"):
        graph = json.loads((asm_dir / rel).read_text(encoding="utf-8"))
        rep = crosscad_ir.validate(graph)
        assert rep.errors == [], f"{rel}: {rep.errors}"
    base = json.loads((asm_dir / "baseline.json").read_text(encoding="utf-8"))
    assert base["pin_expected_translation_mm"] == [0.0, 0.0, 20.0]
    assert base["pin_pose_error_mm"] < 1e-3
