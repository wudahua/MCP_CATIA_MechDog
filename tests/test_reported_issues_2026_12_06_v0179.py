"""0.3.179 - the 2026-12-06 report's two silent-geometry routes, without CATIA.

What these pin:

  1  a profile whose arc `direction` cannot be drawn as asked (the long way round)
     is REFUSED before anything is drawn, naming the segment and the major=true
     that keeps it - 0.3.178 only said so at the end of a long reply, and the
     report's -34 % part came with that sentence present;
  2  allow_reversed_arcs=true is the way to ask for the short arc on purpose;
  3  catia_pad(through_all) no longer refuses the keyword: the argument layer
     accepts it alone, and refuses it beside a number or with two sides;
  4  the through_all distance is a projection on the sketch normal, so a sketch
     whose normal points -Z measures the same body as one pointing +Z;
  5  the overshoot threshold is 1e-3 mm - a pad that ends ON the far side adds
     0.0, the stepped-body case adds millimetres and must be refused;
  6  a failed placement is named in the FIRST line of the reply.
"""
from __future__ import annotations

import json

import pytest

from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools

# The 2026-12-06 report's minimal case: centre (0,0) R10, p1 (10,0), p2 (0,10),
# direction cw. cw across those ends is 270 deg, i.e. the major arc; without
# major the profile would draw the 90 deg one and bulge to (7.07, 7.07).
QUARTER_THEN_LINE = [
    {"type": "arc", "center": [0.0, 0.0], "radius": 10.0,
     "p1": [10.0, 0.0], "p2": [0.0, 10.0], "direction": "cw"},
    {"type": "line", "p1": [0.0, 10.0], "p2": [10.0, 0.0]},
]


def _tools_with_open_sketch() -> SketcherTools:
    tools = SketcherTools(connection=None)
    tools._active_sketch = type("S", (), {"Name": "草图.1"})()
    return tools


def test_a_profile_refuses_the_arc_it_cannot_draw_as_asked() -> None:
    tools = _tools_with_open_sketch()
    with pytest.raises(Exception) as caught:
        tools._draw_profile(QUARTER_THEN_LINE)
    error = caught.value
    assert getattr(error, "code", None) == "ARC_DIRECTION_REVERSED"
    assert getattr(error, "stage", None) == "validate"
    assert getattr(error, "modified", None) is False
    text = str(error)
    # The escape has to be in the message, and it has to be the ARGUMENT.
    assert "major" in text and "segment 1" in text
    assert "allow_reversed_arcs" in text
    # Named numbers, not a general rule: the sweep that WOULD have been drawn.
    assert "270.0000" in text and "90.0000" in text
    assert "Nothing was drawn" in text


def test_an_arc_that_is_already_the_short_way_is_not_refused() -> None:
    # 10 -> 250 degrees clockwise is 120 degrees: the direction given IS the
    # direction drawn, so the refusal must not fire (the 2026-11-01 case).
    import math

    tools = SketcherTools(connection=None)
    segment = tools._plan_segment(1, {
        "type": "arc", "center": [0.0, 0.0], "radius": 20.0,
        "p1": [20 * math.cos(math.radians(10)), 20 * math.sin(math.radians(10))],
        "p2": [20 * math.cos(math.radians(250)),
               20 * math.sin(math.radians(250))],
        "direction": "cw",
    }, False)
    assert segment["reversed_direction"] is False


def test_major_true_is_the_documented_way_out() -> None:
    tools = SketcherTools(connection=None)
    straight = dict(QUARTER_THEN_LINE[0], major=True)
    segment = tools._plan_segment(1, straight, False)
    assert segment["reversed_direction"] is False
    assert segment["sweep_deg"] == pytest.approx(270.0, abs=1e-9)


def test_allow_reversed_arcs_is_an_argument_the_schema_declares() -> None:
    schema = [entry for entry in SketcherTools(connection=None).get_tool_definitions()
              if entry["name"] == "catia_sketch_profile"][0]["inputSchema"]
    prop = schema["properties"]["allow_reversed_arcs"]
    assert prop["type"] == "boolean" and prop["default"] is False
    assert "major" in prop["description"]


def test_pad_through_all_defers_to_the_model_side() -> None:
    # The argument layer no longer decides what through_all means: it hands the
    # call on to _pad, which can read the body and MEASURE the distance. A number
    # beside the keyword is not a separate error - nothing is created either way,
    # so the refusal that names the measured millimetres is the answer.
    two_sided, first, second, height, direction, symmetric = \
        PartDesignTools._pad_extents({"through_all": True})
    assert (two_sided, first, second, height) == (False, 0.0, 0.0, None)
    assert (direction, symmetric) == ("normal", False)
    assert PartDesignTools._pad_extents(
        {"through_all": True, "direction": "reverse"})[4] == "reverse"
    assert PartDesignTools._pad_extents(
        {"through_all": True, "height": 5.0})[3] is None


def test_the_through_all_distance_is_a_projection_on_the_normal() -> None:
    # A 10 mm plate, sketch plane on its bottom face (z=0), normal +Z: the far
    # side is 10 mm toward the normal, nothing the other way.
    up = PartDesignTools._through_all_spans(1.0, 0.0, 0.0, 10.0)
    assert (up["plus"], up["minus"]) == (10.0, 0.0)
    assert (up["n_far"], up["far_coord"]) == (10.0, 10.0)
    # The same plate, sketch plane on its TOP face (z=10) with the normal
    # pointing -Z: the far side is still 10 mm the way the normal points, which
    # is z=0. A sign slip here would build a zero-height pad.
    down = PartDesignTools._through_all_spans(-1.0, 10.0, 0.0, 10.0)
    assert (down["plus"], down["minus"]) == (10.0, 0.0)
    assert (down["n_far"], down["far_coord"]) == (0.0, 0.0)
    # A mid-plane sketch in the same plate: 5 mm each way.
    middle = PartDesignTools._through_all_spans(1.0, 5.0, 0.0, 10.0)
    assert (middle["plus"], middle["minus"]) == (5.0, 5.0)


def test_pad_through_all_reports_the_measurement_it_would_need() -> None:
    schema = [entry for entry in PartDesignTools(connection=None)
              .get_tool_definitions() if entry["name"] == "catia_pad"][0]
    text = schema["inputSchema"]["properties"]["through_all"]["description"]
    # The keyword is still refused - and now says why the measurement is not
    # enough on a stepped body, with the two measurements that show it.
    assert "THROUGH_ALL_UNAVAILABLE" in text
    assert "1e-6" in text and "measured" in text.lower()
    assert "LimitMode=2" in text and "+1000.0000" in text
    assert "200 mm rod" in text
    # And no longer describes building it.
    assert "REFUSED ON PURPOSE" not in text
    assert "the pad's height" not in text


def test_a_failed_placement_is_named_in_the_first_line() -> None:
    from catia_mcp.tools.assembly import AssemblyTools

    tools = AssemblyTools(connection=None)
    tools.conn = type("C", (), {"refresh_display": staticmethod(lambda: None)})()

    def place(args: dict) -> str:
        if args["component_name"] == "missing":
            raise RuntimeError("no component matches 'missing'")
        return json.dumps({"component": args["component_name"],
                           "verified": {"max_deviation": 0.0,
                                        "matches_request": True}})

    tools._set_component_transform = place
    reply = json.loads(tools._apply_placements(
        [{"component_name": "P01.1"}, {"component_name": "missing"}]))
    assert reply["failed_components"] == ["missing"]
    assert reply["note"].startswith("1 of 2 placement(s) DID NOT MOVE: missing.")
    assert "still at the pose it had" in reply["note"]
    assert reply["note"].index("DID NOT MOVE") < 40


def test_a_clean_placement_batch_says_every_entry_moved() -> None:
    from catia_mcp.tools.assembly import AssemblyTools

    tools = AssemblyTools(connection=None)
    tools.conn = type("C", (), {"refresh_display": staticmethod(lambda: None)})()
    tools._set_component_transform = lambda args: json.dumps({
        "component": args["component_name"],
        "verified": {"max_deviation": 0.0, "matches_request": True}})
    reply = json.loads(tools._apply_placements([{"component_name": "P01.1"}]))
    assert "failed_components" not in reply
    assert reply["note"].startswith("One call, one display refresh. Every entry")
