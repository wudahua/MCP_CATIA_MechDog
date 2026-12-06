"""0.3.178 - the 2026-12-05 and 2026-12-06 reports, without CATIA.

What these pin:

  1  an arc asked for `cw` when cw is the LONG way is reported as reversed, with
     the sweep and the bulge apex - the profile used to drop the builder's reply,
     so "same geometry for cw and ccw" was all the caller could see;
  2  `major=true` on the same pair asks for the other arc, and is not reported as
     a reversal (the two are 28.5398 vs 285.6194 mm3 on a 10 mm radius);
  3  `partial_ok` turns a half-built batch into ok:true / code=PARTIAL - and only
     when the caller asked, and only when something built;
  4  `catia_face_loops` answers in the operation envelope, so a success and a
     refusal are read through one path;
  5  the radius-split floor is 0.01 mm, not 0.002: an R2 arc that disagrees by
     0.009 mm is one arc, not two.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp.results import CodedError
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import (
    ARC_RADIUS_SPLIT_ABS,
    ARC_RADIUS_SPLIT_REL,
    SketcherTools,
)

SHORT = math.pi * 100.0 / 4.0 - 50.0      # 28.5398: the quarter disc, bulging +y
LONG = 3.0 * math.pi * 100.0 / 4.0 + 50.0  # 285.6194: three quarters, bulging -y


def _plan(direction: str, major: bool):
    tools = SketcherTools(connection=None)
    return tools._plan_segment(1, {
        "type": "arc", "center": [0.0, 0.0], "radius": 10.0,
        "p1": [10.0, 0.0], "p2": [0.0, 10.0],
        "direction": direction, "major": major,
    })


def test_an_arc_whose_direction_is_the_long_way_says_so() -> None:
    segment = _plan("cw", False)
    # cw from (10,0) to (0,10) is 270 degrees; without major the short way wins,
    # and that short arc runs counter-clockwise - so the direction given was NOT
    # the direction drawn, and the reply has to say it.
    assert segment["sweep_deg"] == pytest.approx(90.0, abs=1e-9)
    assert segment["chosen_ccw"] is True
    assert segment["reversed_direction"] is True
    apex = segment["apex"]
    assert math.dist(apex, (7.0710678, 7.0710678)) < 1e-4


def test_major_true_takes_the_other_arc_and_is_not_a_reversal() -> None:
    segment = _plan("cw", True)
    assert segment["sweep_deg"] == pytest.approx(270.0, abs=1e-9)
    assert segment["chosen_ccw"] is False
    assert segment["reversed_direction"] is False
    apex = segment["apex"]
    assert math.dist(apex, (-7.0710678, -7.0710678)) < 1e-4
    # The two are genuinely different solids, which is why "they look the same"
    # was a defect and not a preference.
    assert abs(LONG - SHORT) > 250.0


def test_a_short_clockwise_arc_is_left_alone() -> None:
    # The 2026-11-01 case in the other direction: 10 -> 250 degrees clockwise is
    # 120 degrees, already the short way, so nothing is reversed and the reply
    # must not claim it was.
    tools = SketcherTools(connection=None)
    segment = tools._plan_segment(1, {
        "type": "arc", "center": [0.0, 0.0], "radius": 20.0,
        "p1": [20 * math.cos(math.radians(10)),
               20 * math.sin(math.radians(10))],
        "p2": [20 * math.cos(math.radians(250)),
               20 * math.sin(math.radians(250))],
        "direction": "cw",
    })
    assert segment["sweep_deg"] == pytest.approx(120.0, abs=1e-6)
    assert segment["reversed_direction"] is False
    assert segment["chosen_ccw"] is False


def _partial_refusal(done: int, requested: int) -> CodedError:
    return CodedError(
        f"Fillet R0.2: {done}/{requested} edge(s) done",
        code="PARTIAL_EDGES_FAILED",
        modified=bool(done),
        stage="execute",
        data={"kind": "fillet", "value": 0.2, "requested": requested,
              "done": done,
              "applied": [f"Edge.{i}" for i in range(done)],
              "rejected": [f"Edge.{100 + i}" for i in range(requested - done)],
              "rejected_reasons": {}},
    )


def test_partial_ok_keeps_what_built_only_when_asked() -> None:
    refusal = _partial_refusal(8, 12)
    # Not asked: stays a failure, unchanged.
    assert PartDesignTools._partial_ok_result(refusal, {}, "fillet") is None
    # Asked: ok:true, code PARTIAL, and the four that did not build are named.
    result = PartDesignTools._partial_ok_result(refusal, {"partial_ok": True},
                                                "fillet")
    assert result is not None
    assert result["ok"] is True
    assert result["code"] == "PARTIAL"
    assert result["modified"] is True
    assert result["data"]["done"] == 8
    assert len(result["data"]["not_built"]) == 4
    assert "PARTIAL" in result["message"] and "not_built" in result["message"]


def test_partial_ok_does_not_swallow_other_failures() -> None:
    # Nothing built: partial_ok must not turn it into a success.
    assert PartDesignTools._partial_ok_result(
        _partial_refusal(0, 12), {"partial_ok": True}, "fillet") is None
    # A different code is a different problem and keeps its own handling.
    other = CodedError("over-cut", code="FILLET_OVERCUT", stage="execute",
                       modified=False, data={"done": 1})
    assert PartDesignTools._partial_ok_result(
        other, {"partial_ok": True}, "fillet") is None


def test_the_radius_split_floor_is_ten_microns() -> None:
    # 2026-12-05 report, P3: 0.002 mm gave R1.917 a limit of 0.0096 mm, so the
    # floor never applied where the reversed-engineered data is coarsest.
    assert ARC_RADIUS_SPLIT_ABS == 0.01
    assert ARC_RADIUS_SPLIT_REL == 0.005
    assert max(ARC_RADIUS_SPLIT_ABS, ARC_RADIUS_SPLIT_REL * 1.917) == 0.01
    assert max(ARC_RADIUS_SPLIT_ABS, ARC_RADIUS_SPLIT_REL * 70.0) == pytest.approx(
        0.35, abs=1e-12)


def test_face_loops_answers_in_the_operation_envelope() -> None:
    # 2026-12-05 report, P2: a success used to arrive as bare JSON text with no
    # `ok`, while every refusal arrived as {ok:false, code, message, data}.
    source = PartDesignTools._face_loops
    import inspect

    text = inspect.getsource(source)
    assert '"ok": True' in text and '"data": payload' in text, (
        "catia_face_loops has to return the same envelope a refusal uses")
    assert "json.dumps(payload" not in text, (
        "returning a string puts the numbers in text and nothing in data")
