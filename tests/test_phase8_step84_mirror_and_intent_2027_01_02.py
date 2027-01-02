# -*- coding: utf-8 -*-
"""Offline tests for Phase 8 Step 8.4 single-feature mirror lowering and sketch intent fixes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.assembly import lower_mate
from catia_mcp.crosscad.lowering.dressup import lower_fillet
from catia_mcp.crosscad.sketch_intent import (
    CST_RADIUS,
    _pop_auto_radius_constraints,
    _resolve_live_ref,
    _restore_auto_radius_constraints,
    _restore_curve_coords,
    check_intent_drift_constraint,
    check_intent_drift_dimension,
)
from catia_mcp.tools.part_design.dressup_anchors import _primary_face_keys

REPO_ROOT = Path(__file__).resolve().parents[1]


def _crosscad_repo() -> Path | None:
    env = os.environ.get("CROSSCAD_IR_REPO")
    if env is not None:
        return Path(env) if env else None
    cand = REPO_ROOT.parent / "CrossCAD-IR"
    return cand if cand.is_dir() else None


def test_single_feature_cut_mirror_lowers_to_mirrored_sketch_and_pocket() -> None:
    cx_repo = _crosscad_repo()
    if cx_repo is None:
        pytest.skip("Sibling CrossCAD-IR repo not present")
    for fname in (
        "8bar_elevator_joint_arm_big.ir.json",
        "8bar_elevator_joint_arm_actuator.ir.json",
    ):
        ir_path = cx_repo / "handoff" / "solidworks" / "sw_8bar_elevator_assembly_v14" / "parts" / fname
        ir_doc = json.loads(ir_path.read_text(encoding="utf-8-sig"))
        plan = compile_ir_to_plan(ir_doc)
        assert plan.ok, f"{fname}: errors={plan.errors} gaps={plan.gaps}"
        # Must NOT emit whole-body catia_mirror
        assert all(s["tool"] != "catia_mirror" for s in plan.steps)
        # Must synthesize mirrored sketch (no intent step!) + mirrored pocket (direction='normal')
        n5_steps = [s for s in plan.steps if s["node_id"] in ("n5", "n5__n4_sk", "n5__n4")]
        sk_create = [s for s in n5_steps if s["tool"] == "catia_create_sketch"]
        assert len(sk_create) == 1
        assert sk_create[0]["args"]["plane"]["origin"][2] == pytest.approx(-2.0)
        assert all(s["tool"] != "_catia_apply_sketch_intent" for s in n5_steps)
        pockets = [s for s in n5_steps if s["tool"] == "catia_pocket"]
        assert len(pockets) == 1
        assert pockets[0]["args"]["direction"] == "normal"
        assert pockets[0]["args"]["depth"] == pytest.approx(0.5)
        assert any(
            w["code"] == "FEATURE_SUBSTITUTION_MIRROR_TO_MIRRORED_EXTRUDE"
            for w in plan.warnings
        )


def test_drift_checks_for_collinear_equal_radius_and_line_distance() -> None:
    prof = {
        "l1": {"kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.01, "y2": 0.0},
        "l2": {"kind": "line", "x1": 0.02, "y1": 0.0, "x2": 0.03, "y2": 0.0},
        "l3": {"kind": "line", "x1": 0.0, "y1": 0.0055, "x2": 0.01, "y2": 0.0055},
        "l4": {"kind": "line", "x1": 0.0, "y1": 0.01, "x2": 0.01, "y2": 0.02},
        "c1": {"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.008},
        "c2": {"kind": "circle", "cx": 0.02, "cy": 0.0, "diameter": 0.008},
        "c3": {"kind": "circle", "cx": 0.04, "cy": 0.0, "diameter": 0.010},
        "p1": {"kind": "circle", "cx": 0.0, "cy": 0.010, "diameter": 0.004},
    }
    assert check_intent_drift_constraint(
        {"type": "collinear", "refs": [{"eid": "l1"}, {"eid": "l2"}]}, prof
    )
    assert not check_intent_drift_constraint(
        {"type": "collinear", "refs": [{"eid": "l1"}, {"eid": "l3"}]}, prof
    )
    assert check_intent_drift_constraint(
        {"type": "equal_radius", "refs": [{"eid": "c1"}, {"eid": "c2"}]}, prof
    )
    assert not check_intent_drift_constraint(
        {"type": "equal_radius", "refs": [{"eid": "c1"}, {"eid": "c3"}]}, prof
    )
    assert check_intent_drift_dimension(
        {"type": "line_distance", "value": 0.0055, "refs": [{"eid": "l1"}, {"eid": "l3"}]}, prof
    )
    assert not check_intent_drift_dimension(
        {"type": "line_distance", "value": 0.0055, "refs": [{"eid": "l1"}, {"eid": "l4"}]}, prof
    )
    assert check_intent_drift_dimension(
        {"type": "line_distance", "value": 0.010, "refs": [{"eid": "p1", "point": "center"}, {"eid": "l1"}]}, prof
    )
    assert check_intent_drift_dimension(
        {"type": "line_distance", "value": 0.010, "refs": [{"eid": "l1"}, {"eid": "p1", "point": "center"}]}, prof
    )


def test_cw_arc_endpoint_disambiguation_and_restore() -> None:
    class _Pt:
        def __init__(self, x: float, y: float) -> None:
            self.x = x
            self.y = y

        def SetData(self, x: float, y: float) -> None:
            self.x = x
            self.y = y

    class _Arc:
        def __init__(self) -> None:
            # CATIA stores CW arc endpoints in CCW order
            self.StartPoint = _Pt(-11.5886, 127.6255)
            self.EndPoint = _Pt(-15.5886, 131.6255)
            self.CenterPoint = _Pt(-15.5886, 127.6255)

        def SetData(self, cx: float, cy: float, r: float) -> None:
            self.CenterPoint.SetData(cx, cy)

    class _Part:
        @staticmethod
        def CreateReferenceFromObject(obj: object) -> object:
            return obj

    arc = _Arc()
    profile_by_eid = {
        "e4": {
            "kind": "arc",
            "x1": -0.0155886,
            "y1": 0.1316255,
            "x2": -0.0115886,
            "y2": 0.1276255,
        }
    }

    def _fake_vb(_app: object, _fn: str, args: list[_Pt]) -> list[float]:
        return [args[0].x, args[0].y]

    with patch("catia_mcp.crosscad.sketch_intent._vb", side_effect=_fake_vb):
        picked_start = _resolve_live_ref(
            object(), _Part(), object(), object(),
            {"eid": "e4", "point": "start"},
            {"e4": ("Circle2D", arc)},
            profile_by_eid=profile_by_eid,
        )
        picked_end = _resolve_live_ref(
            object(), _Part(), object(), object(),
            {"eid": "e4", "point": "end"},
            {"e4": ("Circle2D", arc)},
            profile_by_eid=profile_by_eid,
        )
    assert picked_start is arc.EndPoint
    assert picked_end is arc.StartPoint

    snap = {
        "arc1": {
            "kind": "Circle2D",
            "obj": arc,
            "cx": -15.5886,
            "cy": 127.6255,
            "r": 4.0,
            "sp": [-11.5886, 127.6255],
            "ep": [-15.5886, 131.6255],
        }
    }
    arc.StartPoint.SetData(99.0, 99.0)
    arc.EndPoint.SetData(-99.0, -99.0)
    _restore_curve_coords(snap)
    assert arc.StartPoint.x == pytest.approx(-11.5886)
    assert arc.StartPoint.y == pytest.approx(127.6255)
    assert arc.EndPoint.x == pytest.approx(-15.5886)
    assert arc.EndPoint.y == pytest.approx(131.6255)


def test_primary_face_keys_ignores_adjacent_shared_faces() -> None:
    cap_nls = (
        "Selection_RSur:(Face:(Brp:(Pocket.1;2);"
        "AtLeastOneNoSharedIncluded:(Brp:(Pocket.1;0:(Brp:(Sketch.2;6))));"
        "Cf14:());Pocket.2_ResultOUT;Z0;G10454)"
    )
    pad_cap_nls = (
        "Selection_RSur:(Face:(Brp:(Pad.1;2);"
        "AtLeastOneNoSharedIncluded:(Brp:(Pad.1;0:(Brp:(Sketch.1;10)));"
        "Brp:(Pocket.1;0:(Brp:(Sketch.2;6))));Cf14:());Pocket.2_ResultOUT;Z0;G10454)"
    )
    wall_nls = (
        "Selection_RSur:(Face:(Brp:(Pad.1;0:(Brp:(Sketch.1;10)));"
        "None:();Cf14:());Pocket.2_ResultOUT;Z0;G10454)"
    )
    assert _primary_face_keys(cap_nls) == ["Pocket.1;2"]
    assert _primary_face_keys(pad_cap_nls) == ["Pad.1;2"]
    assert _primary_face_keys(wall_nls) == ["Sketch.1;10"]
    assert _primary_face_keys("Brp:(Pad.1;1)") == ["Pad.1;1"]


def test_lower_fillet_solidworks_default_tangency() -> None:
    base = {"id": "f1", "type": "fillet", "radius": 0.0005, "edges": [{"near": [0.01, 0.02, 0.03]}]}
    assert "propagation" not in lower_fillet(base, {})[0]["args"]
    assert lower_fillet(base, {"source_cad": "solidworks"})[0]["args"]["propagation"] == "tangency"
    assert lower_fillet({**base, "propagate_tangent": False}, {"source_cad": "solidworks"})[0]["args"]["propagation"] == "minimal"
    assert lower_fillet({**base, "propagation": "minimal"}, {"source_cad": "solidworks"})[0]["args"]["propagation"] == "minimal"


def test_pop_and_restore_auto_radius_constraints_for_fix() -> None:
    class _Dim:
        def __init__(self, value: float) -> None:
            self.Value = value

    class _Cst:
        def __init__(self, name: str, ctype: int, target: object, value: float) -> None:
            self.Name = name
            self.Type = ctype
            self.target = target
            self.Dimension = _Dim(value)

    class _Csts:
        def __init__(self, items: list[_Cst]) -> None:
            self.items = items

        @property
        def Count(self) -> int:
            return len(self.items)

        def Item(self, idx: int) -> _Cst:
            return self.items[idx - 1]

        def Remove(self, name: str) -> None:
            self.items = [c for c in self.items if c.Name != name]

        def AddMonoEltCst(self, ctype: int, ref: object) -> _Cst:
            c = _Cst("半径.99", ctype, ref, 0.0)
            self.items.append(c)
            return c

    c_fix = object()
    c_other = object()
    csts = _Csts([
        _Cst("Radius.1", CST_RADIUS, c_fix, 2.0),
        _Cst("D3@Sketch1@part", CST_RADIUS, c_fix, 2.0),
        _Cst("Radius.2", CST_RADIUS, c_other, 4.0),
    ])

    def _fake_vb(_app: object, _fn: str, args: list[object]) -> bool:
        return args[0].target is args[2]

    with patch("catia_mcp.crosscad.sketch_intent._vb", side_effect=_fake_vb):
        removed = _pop_auto_radius_constraints(object(), csts, c_fix)

    assert removed == [("Radius.1", 2.0)]
    assert [c.Name for c in csts.items] == ["D3@Sketch1@part", "Radius.2"]

    _restore_auto_radius_constraints(csts, c_fix, removed)
    restored = [c for c in csts.items if c.Name == "Radius.1"]
    assert len(restored) == 1
    assert restored[0].Dimension.Value == pytest.approx(2.0)


def test_lower_mate_concentric_edge_promoted_to_axis() -> None:
    steps = lower_mate(
        {
            "id": "m1",
            "type": "mate",
            "mate_type": "coincident",
            "sides": [
                {"component": "a", "kind": "edge", "anchor": {"kind": "circle", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0]}},
                {"component": "b", "kind": "edge", "anchor": {"kind": "circle", "near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0]}},
            ],
        },
        {"component_ids": {"a", "b"}},
    )
    assert steps[0]["args"]["type"] == "concentric"
    assert steps[0]["args"]["element1"]["kind"] == "axis"
    assert steps[0]["args"]["element2"]["kind"] == "axis"




