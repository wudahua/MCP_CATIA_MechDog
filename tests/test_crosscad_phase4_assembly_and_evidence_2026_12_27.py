# -*- coding: utf-8 -*-
"""Offline tests for CrossCAD-IR Phase 4 GA (4-stage mates, L3 evidence & calibration)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from _crosscad_paths import load_bundled_evidence_schema, require_crosscad_ir_repo
from crosscad_ir.baseline import DEFAULT_CORE_TOLERANCES
from crosscad_ir.evidence import verify_dir
from jsonschema import Draft202012Validator

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.executor import execute_ir
from catia_mcp.crosscad.lowering.assembly import mate_stage_for_type
from catia_mcp.tools.diagnostics import DiagnosticsTools

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_DIR = REPO_ROOT / "benchmarks" / "crosscad_evidence" / "evidence"
CAL_FILE = REPO_ROOT / "benchmarks" / "crosscad_evidence" / "catia_b30_noise_calibration.json"


def test_mate_stage_ordering_and_axis_normalization() -> None:
    assert mate_stage_for_type("lock") == 0
    assert mate_stage_for_type("fix") == 0
    assert mate_stage_for_type("concentric") == 1
    assert mate_stage_for_type("coaxial") == 1
    assert mate_stage_for_type("coincident") == 2
    assert mate_stage_for_type("contact") == 2
    assert mate_stage_for_type("distance") == 3
    assert mate_stage_for_type("parallel") == 3
    assert mate_stage_for_type("perpendicular") == 3
    assert mate_stage_for_type("angle") == 4
    assert mate_stage_for_type("tangent") == 4

    graph = {
        "schema_version": "crosscad-ir/1.1",
        "units": "meters",
        "document_type": "assembly",
        "nodes": [
            {"id": "c1", "type": "component", "source": {"path": "a.CATPart"}, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]},
            {"id": "c2", "type": "component", "source": {"path": "b.CATPart"}, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]},
            {"id": "m_ang", "type": "mate", "mate_type": "angle", "angle": 0.5, "element1": {"component": "A.1", "kind": "datum", "plane": "xy"}, "element2": {"component": "B.1", "kind": "datum", "plane": "xy"}},
            {"id": "m_dist", "type": "mate", "mate_type": "distance", "distance": 0.01, "element1": {"component": "A.1", "kind": "datum", "plane": "xy"}, "element2": {"component": "B.1", "kind": "datum", "plane": "xy"}},
            {"id": "m_coinc", "type": "mate", "mate_type": "coincident", "element1": {"component": "A.1", "kind": "datum", "plane": "xy"}, "element2": {"component": "B.1", "kind": "datum", "plane": "xy"}},
            {"id": "m_conc", "type": "mate", "mate_type": "concentric", "element1": {"component": "A.1", "kind": "face", "geometry": "cylinder", "anchor": {"near": [0, 0, 10]}}, "element2": {"component": "B.1", "kind": "face", "geometry": "cylinder", "anchor": {"near": [0, 0, 10]}}},
            {"id": "m_lock", "type": "mate", "mate_type": "lock", "element1": {"component": "A.1", "kind": "component"}},
        ],
    }
    plan = compile_ir_to_plan(graph)
    assert plan.ok is True
    mate_steps = [s for s in plan.steps if s["tool"] == "catia_add_assembly_constraint"]
    assert [s["mate_stage"] for s in mate_steps] == [0, 1, 2, 3, 4]
    assert [s["args"]["type"] for s in mate_steps] == ["fix", "concentric", "coincidence", "offset", "angle"]
    # Concentric face with cylinder geometry is normalized to axis.
    conc_step = mate_steps[1]
    assert conc_step["args"]["element1"]["kind"] == "axis"
    assert conc_step["args"]["element2"]["kind"] == "axis"


def test_assembly_stage_rollback_on_failure() -> None:
    class _Csts:
        def __init__(self) -> None:
            self.items: list[str] = []

        @property
        def Count(self) -> int:
            return len(self.items)

        def Remove(self, idx: int) -> None:
            self.items.pop(idx - 1)

    class _Prod:
        def __init__(self) -> None:
            self.csts = _Csts()

        def Connections(self, _name: str) -> _Csts:
            return self.csts

        def Update(self) -> None:
            pass

    class _Doc:
        def __init__(self) -> None:
            self.Product = _Prod()
            self.closed = False

        def Close(self) -> None:
            self.closed = True

    class _Conn:
        def __init__(self) -> None:
            self.active_document = _Doc()

        def ensure_connected(self) -> None:
            pass

    class _Tool:
        def __init__(self, fn: Any) -> None:
            self._fn = fn

        def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
            return self._fn(name, args)

    conn = _Conn()
    router = {
        "catia_new_product": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_add_component": _Tool(lambda _n, _a: {"ok": True, "data": {"component": "A.1"}}),
        "catia_set_component_transform": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_add_assembly_constraint": _Tool(
            lambda _n, a: (
                (conn.active_document.Product.csts.items.append("m_lock") or {"ok": True, "data": {"name": "m_lock", "status": 0}})
                if a["type"] == "fix"
                else (
                    conn.active_document.Product.csts.items.append("m_conc")
                    or {"ok": False, "code": "ANCHOR_UNRESOLVED", "message": "cylinder not found"}
                )
            )
        ),
    }
    graph = {
        "schema_version": "crosscad-ir/1.1",
        "units": "meters",
        "document_type": "assembly",
        "nodes": [
            {"id": "c1", "type": "component", "source": {"path": "a.CATPart"}, "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]},
            {"id": "m_lock", "type": "mate", "mate_type": "lock", "element1": {"component": "A.1", "kind": "component"}},
            {"id": "m_conc", "type": "mate", "mate_type": "concentric", "element1": {"component": "A.1", "kind": "axis", "anchor": {"near": [0, 0, 0]}}, "element2": {"component": "A.1", "kind": "axis", "anchor": {"near": [0, 0, 0]}}},
        ],
    }
    res = execute_ir(conn, router, {"ir": graph})
    assert res["ok"] is False
    assert res["code"] == "ANCHOR_UNRESOLVED"
    assert res["data"]["failed_stage"] == 1
    assert res["data"]["rolled_back_constraints"] == 1
    assert res["data"]["document_discarded"] is True
    assert conn.active_document.closed is True
    assert conn.active_document.Product.csts.Count == 1


def test_l3_evidence_and_calibration_artifacts() -> None:
    # Frozen Phase 4 historical B30 SP0 captures (recorded with crosscad_ir 1.2.0);
    # see benchmarks/crosscad_evidence/README.md for provenance details.
    assert EVIDENCE_DIR.is_dir(), "Missing benchmarks/crosscad_evidence/evidence/"
    files = sorted(EVIDENCE_DIR.glob("*.json"))
    assert len(files) == 13
    validator = Draft202012Validator(load_bundled_evidence_schema())
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        schema_errors = [err.message for err in validator.iter_errors(doc)]
        assert schema_errors == [], f"{f.name}: schema errors: {schema_errors}"
        assert doc["evidence_schema"] == "crosscad-evidence/1"
        assert doc["level"] == "L3"
        assert doc["verify_mode"] == "final_reload"
        assert doc["link"]["target_cad"] == "catia"
        assert doc["target"]["crosscad_ir_package"] == "1.2.0"
        assert doc["target"]["server"] in {"MCP_CATIA_MechDog 1.1.0", "MCP_CATIA_MechDog 1.3.0"}
        assert doc["result"] == "PASS_CORE_STRICT"
        metrics = doc.get("metrics") or {}
        for key in (
            "volume_rel",
            "surface_area_rel",
            "bbox_abs_m",
            "cg_dist_m",
            "principal_inertia_rel",
            "principal_axis_deg",
        ):
            val = metrics.get(key)
            if val is not None:
                assert float(val) <= getattr(DEFAULT_CORE_TOLERANCES, key), f"{f.name}: {key}={val}"
        if "F6_backface_sw_canonical_revTrue" in f.name:
            assert "CROSSCAD_OFFSET_FACE_FLIPPED_FRAME_KEPT" in doc["warnings"]
            assert "zero_material_delta" in doc["warnings"]

    assert CAL_FILE.is_file()
    cal = json.loads(CAL_FILE.read_text(encoding="utf-8"))
    assert cal["status"] == "calibrated_catia_b30_sp0"
    assert cal["crosscad_ir_package"] == "1.2.0"
    assert cal["multiplier"] == 3.0
    assert set(cal["noise_floor"]) >= {"volume_rel", "surface_area_rel", "bbox_abs_m", "cg_dist_m"}


def test_l3_evidence_fixture_sha256_against_crosscad_repo() -> None:
    cx_repo = require_crosscad_ir_repo("verify_dir fixture_sha256 cross-check")
    count, errors = verify_dir(EVIDENCE_DIR, repo_root=cx_repo)
    assert count == 13
    assert errors == []


def test_server_info_reports_l3_conformance() -> None:
    diag = DiagnosticsTools(connection=None)
    diag.tool_count = 176
    res = diag._server_info_tool()
    assert res["ok"] is True
    assert res["data"]["crosscad"]["conformance_level"] == "L3"


def test_resolve_extrude_direction_br03_backface_bifurcation() -> None:
    from catia_mcp.crosscad.units import resolve_extrude_direction

    aligned = {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]}
    flipped = {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, -1, 0]}

    # F3: zero offset, canonical_datum, flipped, rev=False -> +Z, no warning
    w, d, warns = resolve_extrude_direction(flipped, "canonical_datum", False, datum_hint="front", offset_m=None)
    assert w == (0.0, 0.0, 1.0) and d == "reverse" and warns == []

    # F5: offset=-0.01, sketch_frame, flipped, rev=False -> -Z outward, no warning
    w, d, warns = resolve_extrude_direction(flipped, "sketch_frame", False, datum_hint="front", offset_m=-0.01)
    assert w == (0.0, 0.0, -1.0) and d == "normal" and warns == []

    # F6: offset=-0.01, canonical_datum, flipped, rev=True -> +Z buried + warning
    w, d, warns = resolve_extrude_direction(flipped, "canonical_datum", True, datum_hint="front", offset_m=-0.01)
    assert w == (0.0, 0.0, 1.0) and d == "reverse"
    assert warns == ["CROSSCAD_OFFSET_FACE_FLIPPED_FRAME_KEPT"]

    # N1: aligned, sketch_frame, rev=True -> -Z
    w, d, warns = resolve_extrude_direction(aligned, "sketch_frame", True, datum_hint="front", offset_m=0.0)
    assert w == (0.0, 0.0, -1.0) and d == "reverse" and warns == []

    # N4: flipped, canonical_datum, zero offset, rev=True -> -Z
    w, d, warns = resolve_extrude_direction(flipped, "canonical_datum", True, datum_hint="front", offset_m=0.0)
    assert w == (0.0, 0.0, -1.0) and d == "normal" and warns == []
