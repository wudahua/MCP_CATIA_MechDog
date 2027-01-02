# -*- coding: utf-8 -*-
"""Offline tests for CrossCAD-IR Phase 2 (``catia_execute_ir``, auto_flip, axis_ref)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _crosscad_paths import require_crosscad_ir_repo

from catia_mcp.crosscad.baseline import catia_inertia_to_baseline, compare_baselines
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.executor import execute_ir
from catia_mcp.crosscad.guards import diff_model_snapshots
from catia_mcp.results import CodedError
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.planner import PlannerTools


def _dual_plate_graph() -> dict[str, Any]:
    return {
        "schema_version": "crosscad-ir/1.1",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "base_sketch",
                "type": "sketch",
                "ref": {"datum": "front"},
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.08, "height": 0.06}],
            },
            {
                "id": "pad1",
                "type": "extrude",
                "sketch": "base_sketch",
                "operation": "boss",
                "depth": 0.02,
                "end": "blind",
            },
            {"id": "hole1", "type": "hole", "point": [0, 0, 0.02], "axis": [0, 0, -1], "diameter": 0.01, "through": True},
            {"id": "f1", "type": "fillet", "edges": [{"near": [0.04, 0.03, 0.01]}], "radius": 0.003},
        ],
    }


def test_execute_ir_registration_and_no_session() -> None:
    srv = CATIAMCPServer(profile="full")
    all_names = list(srv._tool_router.keys())
    assert "catia_execute_ir" in all_names
    assert len(all_names) == 177
    assert len(srv.planner_tools.get_tool_definitions()) == 4
    assert "catia_execute_ir" in PlannerTools.NO_SESSION

    # Verify schema exposes auto_flip and axis_ref on Part Design tools.
    pd_defs = {d["name"]: d for d in srv.part_design_tools.get_tool_definitions()}
    for nm in ("catia_pad", "catia_pocket"):
        assert "auto_flip" in pd_defs[nm]["inputSchema"]["properties"]
        assert pd_defs[nm]["inputSchema"]["properties"]["auto_flip"]["default"] is True
    for nm in ("catia_shaft", "catia_groove"):
        assert "axis_ref" in pd_defs[nm]["inputSchema"]["properties"]


def test_execute_ir_mutual_exclusion_and_missing_file(tmp_path: Path) -> None:
    f = tmp_path / "g.ir.json"
    f.write_text(json.dumps(_dual_plate_graph()), encoding="utf-8")

    with pytest.raises(CodedError) as e1:
        execute_ir(None, {}, {})
    assert e1.value.code == "IR_INVALID_INPUT"

    with pytest.raises(CodedError) as e2:
        execute_ir(None, {}, {"ir": _dual_plate_graph(), "ir_file": str(f)})
    assert e2.value.code == "IR_INVALID_INPUT"

    with pytest.raises(CodedError) as e3:
        execute_ir(None, {}, {"ir_file": str(tmp_path / "missing.ir.json")})
    assert e3.value.code == "IR_INVALID_INPUT"


def test_execute_ir_offline_reject_never_touches_catia() -> None:
    class _NeverConnect:
        def ensure_connected(self) -> None:
            raise AssertionError("CATIA must not be contacted on offline reject")

    bad_graph = {
        "schema_version": "crosscad-ir/1.1",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "sm1", "type": "sheet_metal", "thickness": 0.002},
        ],
    }
    res = execute_ir(_NeverConnect(), {}, {"ir": bad_graph})
    assert res["ok"] is False
    assert res["code"] == "CROSSCAD_GAP_REJECTED"
    assert res["modified"] is False
    assert res["data"]["native_called"] is False
    assert any(g["code"] == "GAP_NO_SHEET_METAL_GEOMETRY" for g in res["data"]["gaps"])


def test_execute_ir_rollback_hard_assertion_preserves_error_code() -> None:
    class _FakeDoc:
        def __init__(self) -> None:
            self.closed = False
            self.Selection = self

        def Clear(self) -> None:
            pass

        def Add(self, _obj: Any) -> None:
            pass

        def Delete(self) -> None:
            pass

        def Close(self) -> None:
            self.closed = True

    class _FakeCollection:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        @property
        def Count(self) -> int:
            return len(self._items)

        def Item(self, idx: int) -> Any:
            return self._items[idx - 1]

    class _FakeNamed:
        def __init__(self, name: str) -> None:
            self.Name = name

    class _FakePart:
        def __init__(self, doc: _FakeDoc) -> None:
            self.Parent = doc
            self.Bodies = _FakeCollection([_FakeNamed("PartBody")])
            self.MainBody = type("B", (), {"Shapes": _FakeCollection([_FakeNamed("Leftover.1")])})()
            self.HybridBodies = _FakeCollection([])
            self.InWorkObject = _FakeNamed("PartBody")

        def FindObjectByName(self, _name: str) -> Any:
            raise RuntimeError("already missing")

        def Update(self) -> None:
            pass

    class _FakeConn:
        def __init__(self) -> None:
            self.active_document = _FakeDoc()
            self._part = _FakePart(self.active_document)

        def ensure_connected(self) -> None:
            pass

        def get_active_part(self) -> _FakePart:
            return self._part

    class _OkTool:
        def __init__(self, ret: dict[str, Any]) -> None:
            self._ret = ret

        def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
            return self._ret

    conn = _FakeConn()
    # Pretend S0 had 0 shapes, then execution left 1 leftover shape & raised ANCHOR_UNRESOLVED
    conn._part.MainBody.Shapes = _FakeCollection([])
    call_count = {"n": 0}

    class _PadLeavesShape:
        def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
            call_count["n"] += 1
            conn._part.MainBody.Shapes = _FakeCollection([_FakeNamed("Pad.1")])
            return {"ok": True, "data": {"feature_name": "Pad.1", "delta_volume_mm3": 100.0}}

    class _FailFillet:
        def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
            return {"ok": False, "code": "ANCHOR_UNRESOLVED", "message": "edge anchor not found"}

    router = {
        "catia_new_part": _OkTool({"ok": True, "data": {}}),
        "catia_create_sketch": _OkTool({"ok": True, "data": {"sketch_name": "Sketch.1"}}),
        "catia_sketch_rectangle": _OkTool({"ok": True, "data": {}}),
        "catia_close_sketch": _OkTool({"ok": True, "data": {}}),
        "catia_pad": _PadLeavesShape(),
        "catia_fillet": _FailFillet(),
    }
    graph = {
        "schema_version": "crosscad-ir/1.1",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "s1",
                "type": "sketch",
                "ref": {"datum": "front"},
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.04, "height": 0.04}],
            },
            {"id": "p1", "type": "extrude", "sketch": "s1", "operation": "boss", "depth": 0.01, "end": "blind"},
            {"id": "f1", "type": "fillet", "edges": [{"near": [0.02, 0.02, 0.005]}], "radius": 0.002},
        ],
    }
    res = execute_ir(conn, router, {"ir": graph, "verify_mode": "memory"})
    assert res["ok"] is False
    assert res["code"] == "ANCHOR_UNRESOLVED"
    assert res["data"]["rollback_incomplete"] is True
    assert res["data"]["document_discarded"] is True
    assert res["data"]["rollback_diff"]
    assert conn.active_document.closed is True


def test_lowering_dual_plate_and_sw08_directions() -> None:
    plan = compile_ir_to_plan(_dual_plate_graph())
    assert plan.ok is True
    assert plan.transfer_tier == "feature"
    pad_step = next(s for s in plan.steps if s["tool"] == "catia_pad")
    assert pad_step["args"]["auto_flip"] is False
    pocket_step = next(s for s in plan.steps if s["tool"] == "catia_pocket")
    assert pocket_step["args"]["auto_flip"] is False
    assert pocket_step["args"]["direction"] == "normal"
    fillet_step = next(s for s in plan.steps if s["tool"] == "catia_fillet")
    assert fillet_step["args"]["edge_anchors"] == [[40.0, 30.0, 10.0]]


def test_lowering_crosscad_frame_fixtures_f1_to_f6() -> None:
    frame_dir = require_crosscad_ir_repo("F1-F6 frame fixtures") / "conformance" / "valid" / "frame"
    assert frame_dir.is_dir(), f"Missing frame fixture directory: {frame_dir}"
    for name in (
        "F1_creo_sketchframe_flipped_revFalse.ir.json",
        "F2_creo_sketchframe_flipped_revTrue.ir.json",
        "F3_sw_canonical_flipped_revFalse.ir.json",
        "F4_control_normal_revFalse.ir.json",
        "F5_backface_creo_sketchframe_revFalse.ir.json",
        "F6_backface_sw_canonical_revTrue.ir.json",
    ):
        g = json.loads((frame_dir / name).read_text(encoding="utf-8-sig"))
        p = compile_ir_to_plan(g)
        assert p.ok is True, f"{name} failed: {p.errors} {p.gaps}"
        pads = [s for s in p.steps if s["tool"] == "catia_pad"]
        assert all(s["args"]["auto_flip"] is False for s in pads)


def test_diff_model_snapshots_detects_drift() -> None:
    s0 = {"bodies": ["PartBody"], "shapes_count": 1, "shape_types": ["Pad"], "hybrid_bodies": {}, "in_work_object": "PartBody"}
    assert diff_model_snapshots(s0, dict(s0)) == []
    s1 = dict(s0, shapes_count=2, shape_types=["Pad", "Pocket"])
    assert len(diff_model_snapshots(s0, s1)) == 2


def test_baseline_self_comparison_uses_tight_bbox_m() -> None:
    b = catia_inertia_to_baseline(
        {"volume_mm3": 48000.0, "area_mm2": 8800.0, "center_of_gravity_mm": {"x": 10.0, "y": 0.0, "z": -10.0}},
        tight_bbox_mm={"min": {"x": -20.0, "y": -20.0, "z": -20.0}, "max": {"x": 40.0, "y": 20.0, "z": 0.0}},
    )
    assert "tight_bbox_m" in b
    assert compare_baselines(b, b)["verdict"] == "PASS_CORE_STRICT"
