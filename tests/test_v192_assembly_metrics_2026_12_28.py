# -*- coding: utf-8 -*-
"""Unit tests for v1.9.2 PR #38 assembly_metrics alignment in crosscad_replay_handoff.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest
from _crosscad_paths import load_bundled_evidence_schema, require_crosscad_ir_repo

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "crosscad_replay_handoff_v192", _REPO_ROOT / "scripts/crosscad_replay_handoff.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MOD)

_PR38_ASSEMBLY_METRICS_SCHEMA = {
    "type": "object",
    "required": ["component_pose_errors", "constraint_summary", "part_sha256_map"],
    "properties": {
        "component_pose_errors": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["component", "translation_abs_m"],
                "properties": {
                    "component": {"type": "string", "minLength": 1},
                    "translation_abs_m": {"type": "number", "minimum": 0.0},
                    "rotation_deg": {"type": "number", "minimum": 0.0},
                },
            },
        },
        "constraint_summary": {
            "type": "object",
            "required": ["total", "solved", "failed", "gapped", "mate_types"],
            "properties": {
                "total": {"type": "integer", "minimum": 0},
                "solved": {"type": "integer", "minimum": 0},
                "failed": {"type": "integer", "minimum": 0},
                "gapped": {"type": "integer", "minimum": 0},
                "mate_types": {"type": "array", "items": {"type": "string"}},
            },
        },
        "part_sha256_map": {
            "type": "object",
            "additionalProperties": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        },
    },
}


def _sample_assembly_metrics_and_evidence() -> tuple[dict, dict]:
    ir_doc = {
        "schema_version": "crosscad-ir/1.2",
        "document_type": "assembly",
        "units": "meters",
        "nodes": [
            {
                "id": "base_1",
                "type": "component",
                "source": {"path": "parts/base_plate.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.0, 0.0, 0.0, 1.0],
            },
            {
                "id": "spacer_1",
                "type": "component",
                "source": {"path": "parts/spacer_block.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.0, 0.0, 0.025, 1.0],
            },
            {"id": "m1", "type": "mate", "mate_type": "lock", "sides": [{"component": "base_1"}]},
            {"id": "m2", "type": "mate", "mate_type": "distance", "sides": [{"component": "base_1"}, {"component": "spacer_1"}]},
            {"id": "m3", "type": "mate", "mate_type": "distance", "sides": [{"component": "base_1"}, {"component": "spacer_1"}]},
        ],
    }
    solved = {"BASE_PLATE.1": [0.0, 0.0, 0.0], "SPACER_BLOCK.1": [0.0, 0.0, 25.0001]}
    part_map = {
        "parts/base_plate.ir.json": "a" * 64,
        "parts/spacer_block.ir.json": "b" * 64,
    }
    am = _MOD.build_assembly_metrics(ir_doc, solved, 3, part_map)
    sample_ev = {
        "evidence_schema": "crosscad-evidence/1",
        "fixture": "handoff/solidworks/test/assemblies/top.ir.json",
        "fixture_sha256": "c" * 64,
        "link": {"source_cad": "solidworks", "target_cad": "catia"},
        "target": {"cad_version": "CATIA", "server": "MCP_CATIA_MechDog 1.9.2", "crosscad_ir_package": "1.2.1"},
        "level": "L3",
        "verify_mode": "final_reload",
        "transfer_tier": "feature",
        "result": "PASS_CORE_STRICT",
        "metrics": {"volume_rel": 0.0},
        "gaps": [],
        "warnings": [],
        "run_at": "2026-12-28T06:00:00+00:00",
        "operator": "agent:test",
    }
    return am, sample_ev


def test_build_assembly_metrics_matches_pr38_schema() -> None:
    am, sample_ev = _sample_assembly_metrics_and_evidence()
    assert am["constraint_summary"] == {
        "total": 3,
        "solved": 3,
        "failed": 0,
        "gapped": 0,
        "mate_types": ["lock", "distance"],
    }
    assert len(am["component_pose_errors"]) == 2
    assert am["component_pose_errors"][0]["translation_abs_m"] == 0.0
    assert abs(am["component_pose_errors"][1]["translation_abs_m"] - 1e-7) < 1e-10
    assert am["part_sha256_map"] == {
        "parts/base_plate.ir.json": "a" * 64,
        "parts/spacer_block.ir.json": "b" * 64,
    }

    # Always validate base evidence record against the bundled crosscad_ir schema
    # and validate assembly_metrics unconditionally against the PR #38 sub-contract.
    bundled_schema = load_bundled_evidence_schema()
    jsonschema.validate(instance=sample_ev, schema=bundled_schema)
    jsonschema.validate(instance=am, schema=_PR38_ASSEMBLY_METRICS_SCHEMA)


def test_assembly_metrics_against_checkout_pr38_schema() -> None:
    cx_repo = require_crosscad_ir_repo("PR #38 assembly_metrics schema validation")
    schema_path = cx_repo / "schema" / "crosscad-evidence.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8-sig"))
    if "assembly_metrics" not in (schema.get("properties") or {}):
        pytest.skip(f"CrossCAD-IR checkout at {cx_repo} predates PR #38 assembly_metrics schema.")
    am, sample_ev = _sample_assembly_metrics_and_evidence()
    sample_ev["assembly_metrics"] = am
    jsonschema.validate(instance=sample_ev, schema=schema)


def test_schema_supports_assembly_metrics_detection(tmp_path: Path) -> None:
    sdir = tmp_path / "schema"
    sdir.mkdir()
    sp = sdir / "crosscad-evidence.schema.json"
    sp.write_text(json.dumps({"properties": {"metrics": {}}}), encoding="utf-8")
    assert _MOD.schema_supports_assembly_metrics(tmp_path) is False
    sp.write_text(json.dumps({"properties": {"metrics": {}, "assembly_metrics": {}}}), encoding="utf-8")
    assert _MOD.schema_supports_assembly_metrics(tmp_path) is True


def test_tangent_in_aligned_mate_types() -> None:
    """Regression: tangent export must preserve aligned/anti_aligned (external vs internal tangent)."""
    from catia_mcp.crosscad.assembly_exporter import _ALIGNED_MATE_TYPES

    assert "tangent" in _ALIGNED_MATE_TYPES
