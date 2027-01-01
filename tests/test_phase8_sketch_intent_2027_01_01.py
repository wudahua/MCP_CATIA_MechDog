# -*- coding: utf-8 -*-
"""Offline tests for Phase 8 Step 8.3 (sketch design intent, rollback, drift, verify_export)."""

from __future__ import annotations

import copy
from unittest.mock import patch

import crosscad_ir as cx
import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.sketch import lower_sketch
from catia_mcp.crosscad.sketch_intent import (
    INTENT_LINEAR_TOL_M,
    MAX_REBUILD_DISP_MM,
    aggregate_design_intent_metrics,
    apply_sketch_design_intent,
    build_intent_summary,
    check_intent_drift_constraint,
    check_intent_drift_dimension,
    order_sketch_intent_items,
)


def _arm_sketch_node() -> dict:
    """Canonical 8Bar_Elevator_joint_arm_big sketch from Phase 8 task card."""
    return {
        "id": "sk_arm_outer",
        "type": "sketch",
        "ref": {"datum": "front", "offset": 0.0},
        "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
        "sketch_mode": "hybrid",
        "profile": [
            {"eid": "c_left", "kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.012},
            {"eid": "c_right", "kind": "circle", "cx": 0.12, "cy": 0.0, "diameter": 0.012},
            {"eid": "a_left", "kind": "arc", "cx": 0.0, "cy": 0.0, "x1": 0.0, "y1": 0.015, "x2": 0.0, "y2": -0.015, "dir": 1},
            {"eid": "a_right", "kind": "arc", "cx": 0.12, "cy": 0.0, "x1": 0.12, "y1": -0.015, "x2": 0.12, "y2": 0.015, "dir": 1},
            {"eid": "l_top", "kind": "line", "x1": 0.0, "y1": 0.015, "x2": 0.12, "y2": 0.015},
            {"eid": "l_bot", "kind": "line", "x1": 0.12, "y1": -0.015, "x2": 0.0, "y2": -0.015},
            {"eid": "axis_mid", "kind": "line", "x1": -0.02, "y1": 0.0, "x2": 0.14, "y2": 0.0, "construction": True},
        ],
        "constraints": [
            {"type": "coincident", "refs": [{"eid": "c_left", "point": "center"}, {"eid": "@origin", "point": "center"}]},
            {"type": "concentric", "refs": [{"eid": "c_left", "point": "center"}, {"eid": "a_left", "point": "center"}]},
            {"type": "concentric", "refs": [{"eid": "c_right", "point": "center"}, {"eid": "a_right", "point": "center"}]},
            {"type": "coincident", "refs": [{"eid": "l_top", "point": "start"}, {"eid": "a_left", "point": "start"}]},
            {"type": "coincident", "refs": [{"eid": "l_top", "point": "end"}, {"eid": "a_right", "point": "end"}]},
            {"type": "tangent", "refs": [{"eid": "l_top"}, {"eid": "a_left"}]},
            {"type": "tangent", "refs": [{"eid": "l_top"}, {"eid": "a_right"}]},
            {"type": "equal_radius", "refs": [{"eid": "a_left"}, {"eid": "a_right"}]},
            {"type": "horizontal", "refs": [{"eid": "axis_mid"}]},
            {"type": "symmetric", "refs": [{"eid": "l_top", "point": "mid"}, {"eid": "l_bot", "point": "mid"}, {"eid": "axis_mid"}]},
        ],
        "dimensions": [
            {
                "name": "D_hole_pitch",
                "type": "horizontal_distance",
                "value": 0.12,
                "unit": "m",
                "driving": True,
                "refs": [{"eid": "c_left", "point": "center"}, {"eid": "c_right", "point": "center"}],
            },
            {
                "name": "D_pin_dia",
                "type": "diameter",
                "value": 0.012,
                "unit": "m",
                "driving": True,
                "refs": [{"eid": "c_left"}],
            },
            {
                "name": "D_outer_r",
                "type": "radius",
                "value": 0.015,
                "unit": "m",
                "driving": True,
                "refs": [{"eid": "a_left"}],
            },
        ],
        "intent_summary": build_intent_summary(
            source_is_fully_defined=True,
            source_constraint_count=10,
            source_dimension_count=3,
            exported_constraint_count=10,
            exported_dimension_count=3,
        ),
    }


def test_frozen_governance_thresholds() -> None:
    assert MAX_REBUILD_DISP_MM == pytest.approx(1e-3)
    assert INTENT_LINEAR_TOL_M == pytest.approx(1e-5)


def test_lowering_stripping_iron_rule_and_intent_step() -> None:
    sk = _arm_sketch_node()
    ctx = {"sketch_frames": {}, "sketch_datum_hints": {}, "warnings": []}
    steps_with = lower_sketch(sk, ctx)
    tools_with = [s["tool"] for s in steps_with]
    assert "_catia_apply_sketch_intent" in tools_with
    assert tools_with.index("_catia_apply_sketch_intent") == tools_with.index("catia_close_sketch") - 1

    # Stripping Iron Rule: identical geometry steps when intent fields are removed
    sk_stripped = copy.deepcopy(sk)
    for k in ("sketch_mode", "constraints", "dimensions", "intent_summary"):
        sk_stripped.pop(k, None)
    for p in sk_stripped["profile"]:
        p.pop("eid", None)
    steps_stripped = lower_sketch(sk_stripped, {"sketch_frames": {}, "sketch_datum_hints": {}, "warnings": []})
    assert "_catia_apply_sketch_intent" not in [s["tool"] for s in steps_stripped]
    geom_with = [s for s in steps_with if s["tool"] != "_catia_apply_sketch_intent"]
    assert geom_with == steps_stripped


def test_priority_ordering_tiers() -> None:
    ordered = order_sketch_intent_items(
        [
            {"type": "fix", "refs": [{"eid": "e1"}]},
            {"type": "concentric", "refs": [{"eid": "e1"}, {"eid": "e2"}]},
            {"type": "tangent", "refs": [{"eid": "e1"}, {"eid": "e2"}]},
            {"type": "horizontal", "refs": [{"eid": "e1"}]},
            {"type": "coincident", "refs": [{"eid": "e1", "point": "start"}, {"eid": "@origin", "point": "center"}]},
        ],
        [{"type": "length", "value": 0.1, "refs": [{"eid": "e1"}]}],
    )
    seq = [f"{k}:{item['type']}" for k, item in ordered]
    assert seq == [
        "constraint:coincident",
        "constraint:horizontal",
        "constraint:tangent",
        "constraint:concentric",
        "constraint:fix",
        "dimension:length",
    ]


def test_drift_checks_and_verify_export_strict_intent() -> None:
    sk = _arm_sketch_node()
    p_by_eid = {p["eid"]: p for p in sk["profile"]}
    for c in sk["constraints"]:
        assert check_intent_drift_constraint(c, p_by_eid) is True, c
    for d in sk["dimensions"]:
        assert check_intent_drift_dimension(d, p_by_eid) is True, d

    # Drifting constraint / dimension rejected
    assert check_intent_drift_constraint({"type": "vertical", "refs": [{"eid": "l_top"}]}, p_by_eid) is False
    assert check_intent_drift_dimension({"type": "radius", "value": 0.025, "refs": [{"eid": "a_left"}]}, p_by_eid) is False

    # Full verify_export passes on canonical sketch + extrude
    g = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            sk,
            {"id": "pad_arm", "type": "extrude", "sketch": "sk_arm_outer", "operation": "boss", "end": "blind", "depth": 0.01},
        ],
    }
    res_ok = cx.verify_export(
        g,
        profile="1.4",
        source_summary={"source_roots": ["pad_arm"], "exported_roots": ["pad_arm"], "accounted_gap_roots": []},
        strict_intent=True,
    )
    assert res_ok["ok"] is True, res_ok

    # Unaccounted root feature rejected
    res_root = cx.verify_export(
        g,
        profile="1.4",
        source_summary={"source_roots": ["pad_arm", "hidden_boss"], "exported_roots": ["pad_arm"], "accounted_gap_roots": []},
        strict_intent=True,
    )
    assert res_root["ok"] is False
    assert res_root["code"] == "EXPORT_INCOMPLETE_ROOT_COVERAGE"

    # Silent intent drop rejected under strict_intent=True
    g_silent = copy.deepcopy(g)
    g_silent["nodes"][0]["intent_summary"]["source_dimension_count"] = 5
    res_silent = cx.verify_export(
        g_silent,
        profile="1.4",
        source_summary={"source_roots": ["pad_arm"], "exported_roots": ["pad_arm"], "accounted_gap_roots": []},
        strict_intent=True,
    )
    assert res_silent["ok"] is False
    assert res_silent["code"] == "EXPORT_SILENT_INTENT_LOSS"

    # Compile check
    plan = compile_ir_to_plan(g)
    assert plan.ok is True


class _FakePt:
    def __init__(self, x: float, y: float) -> None:
        self.x, self.y = x, y

    def SetData(self, x: float, y: float) -> None:
        self.x, self.y = x, y


class _FakeLine:
    def __init__(self, name: str, sp: _FakePt, ep: _FakePt) -> None:
        self.Name = name
        self.StartPoint = sp
        self.EndPoint = ep

    def SetData(self, x: float, y: float, dx: float, dy: float) -> None:
        self.StartPoint.SetData(x, y)
        self.EndPoint.SetData(x + dx, y + dy)


class _FakeCst:
    def __init__(self, name: str, status: int = 0) -> None:
        self.Name = name
        self.Status = status
        self.Mode = 0
        self.Dimension = type("Dim", (), {"Value": 0.0})()


class _FakeConstraints:
    def __init__(self, line: _FakeLine) -> None:
        self.line = line
        self.items: list[_FakeCst] = []
        self._n = 0

    def AddMonoEltCst(self, tcode: int, _r1) -> _FakeCst:
        self._n += 1
        status = 1 if tcode == 13 else 0  # conflict on Vertical (13)
        if tcode == 13:
            # Simulate CATIA solver shifting endpoint by 2 um (> 1 um limit)
            self.line.EndPoint.x += 0.002
        c = _FakeCst(f"cst_{self._n}", status=status)
        self.items.append(c)
        return c

    def AddBiEltCst(self, _tcode: int, _r1, _r2) -> _FakeCst:
        self._n += 1
        c = _FakeCst(f"cst_{self._n}", status=0)
        self.items.append(c)
        return c

    def Remove(self, name: str) -> None:
        self.items = [c for c in self.items if c.Name != name]


class _FakeGE:
    def __init__(self, elems: list) -> None:
        self._elems = elems

    @property
    def Count(self) -> int:
        return len(self._elems)

    def Item(self, idx: int):
        return self._elems[idx - 1]


def test_rollback_sandbox_reverts_only_offending_constraint_and_skips_unsupported_anchor() -> None:
    line = _FakeLine("Line1", _FakePt(0.0, 0.0), _FakePt(40.0, 0.0))
    csts = _FakeConstraints(line)
    sk = type(
        "Sk",
        (),
        {
            "Name": "sk1",
            "GeometricElements": _FakeGE([line]),
            "Constraints": csts,
            "Factory2D": None,
            "AbsoluteAxis": type("Ax", (), {"Origin": _FakePt(0.0, 0.0)})(),
        },
    )()
    part = type(
        "Part",
        (),
        {"CreateReferenceFromObject": lambda _self, o: o, "UpdateObject": lambda _self, _o: None},
    )()
    conn = type("Conn", (), {"app": None})()

    def _fake_vb(_app, fn: str, args: list):
        if fn == "sxi_type":
            return "Line2D"
        if fn == "sxi_pt":
            return [args[0].x, args[0].y]
        raise AssertionError(fn)

    with patch("catia_mcp.crosscad.sketch_intent._vb", side_effect=_fake_vb):
        res = apply_sketch_design_intent(
            conn,
            part,
            sk,
            {
                "sketch_id": "sk1",
                "profile": [{"eid": "l1", "kind": "line", "x1": 0.0, "y1": 0.0, "x2": 0.04, "y2": 0.0}],
                "constraints": [
                    {"type": "horizontal", "refs": [{"eid": "l1"}]},
                    {"type": "vertical", "refs": [{"eid": "l1"}]},  # conflicts -> rolled back
                    {"type": "coincident", "refs": [{"eid": "l1", "point": "left_tangent"}, {"eid": "@origin"}]},  # unsupported -> skipped
                ],
                "dimensions": [{"type": "length", "value": 0.04, "refs": [{"eid": "l1"}]}],
                "intent_summary": {"source_is_fully_defined": True, "source_constraint_count": 3, "source_dimension_count": 1},
            },
        )

    m = res["design_intent_metrics"]
    assert m["constraints_retained"] == 1
    assert m["constraints_rolled_back"] == 2
    assert m["dimensions_retained"] == 1
    assert m["dimensions_rolled_back"] == 0
    assert m["fully_defined_sketches"] == 0
    # Coordinates MUST be restored cleanly after rollback
    assert line.EndPoint.x == pytest.approx(40.0)
    assert len(csts.items) == 2

    agg = aggregate_design_intent_metrics([m, m])
    assert agg["sketches_total"] == 2
    assert agg["constraints_retained"] == 2
