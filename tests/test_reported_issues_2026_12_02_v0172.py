"""0.3.172: F-5 (which contours missed) and F-8 (a hole array is one pattern).

Both come from the 2026-12-02 report and neither needed a new capability:

* F-5's two lost Ø24 holes were reported as one `NO_MATERIAL` with no word about
  the three contours the sketch held, so the reporter re-measured volumes by hand
  to find that 0 of 3 had landed. The sketch record already holds each contour's
  coordinates; the failure now lists them.
* F-8's twenty M10s became "one sketch, many circles + a pocket", losing
  `threaded=true`. Measured on B30 2026-12-03: one D8.5 threaded hole +
  `catia_rect_pattern` 4x2 = eight bores, 4539.6014 mm3 (8.00 bores), eight
  cylindrical r=4.25 faces, three tree elements.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


def _pd():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


class _Sketch:
    def __init__(self, name: str = "S1") -> None:
        self.Name = name


class _Conn:
    def __init__(self, elements, name: str = "S1",
                 document: str = "P.CATPart") -> None:
        self.active_document = SimpleNamespace(Name=document)
        self.sketch_outlines = {f"{document}::{name}": {"elements": elements}}


def _census(elements, name: str = "S1") -> str:
    tools = _pd()
    tools.conn = _Conn(elements, name)
    return tools._contour_census(_Sketch(name))


def _circle(cx: float, cy: float, radius: float) -> dict:
    return {"kind": "circle", "cx": cx, "cy": cy, "radius": radius}


# ── F-5: the contours, named ───────────────────────────────────────────


def test_three_circles_are_listed_one_by_one_with_their_centres():
    """The report's sketch: two Ø24 and one Ø10 on one datum plane."""
    note = _census([_circle(0, 0, 12), _circle(0, 150, 12), _circle(60, 0, 5)])
    assert "3 closed contour(s)" in note
    assert "circle D24 at (0.000, 0.000)" in note
    assert "circle D24 at (0.000, 150.000)" in note
    assert "circle D10 at (60.000, 0.000)" in note
    assert "452.389 mm2" in note and "78.540 mm2" in note
    # 2 x pi x 144 + pi x 25 = 983.3185, which rounds to 983.319
    assert "983.319 mm2 in total" in note


def test_the_note_says_the_coordinates_are_the_sketchs_own():
    note = _census([_circle(0, 0, 12), _circle(0, 150, 12)])
    assert "in the sketch's own frame" in note
    assert "catia_get_bounding_box" in note


def test_the_note_does_not_claim_which_contour_missed():
    """Removing 0 mm3 proves none landed - or that the extent missed."""
    note = _census([_circle(0, 0, 12), _circle(0, 150, 12)])
    assert "either none of these positions reached the material" in note
    assert "the cut's extent missed" in note


def test_one_contour_keeps_the_reply_quiet():
    assert _census([_circle(0, 0, 12)]) == ""


def test_elements_the_record_cannot_place_are_counted_not_dropped():
    arc = {"kind": "arc", "cx": 0, "cy": 0, "radius": 5, "a1": 0, "a2": 90}
    note = _census([_circle(0, 0, 12), _circle(0, 150, 12), arc])
    assert "2 closed contour(s)" in note
    assert "1 further element(s) are not a rectangle or a circle" in note


def test_a_sketch_with_no_record_says_nothing():
    tools = _pd()
    tools.conn = _Conn([_circle(0, 0, 12)], name="S9")
    assert tools._contour_census(_Sketch("S1")) == ""


def test_a_rectangle_is_reported_by_its_size_and_centre():
    rect = {"kind": "rectangle", "x1": 0, "y1": 0, "x2": 40, "y2": 20}
    note = _census([rect, _circle(60, 0, 5)])
    assert "40 x 20 at (20.000, 10.000), 800.000 mm2" in note


# ── F-8: the array route, said where the caller reads it ───────────────


def test_the_hole_description_names_the_pattern_route():
    text = next(tool for tool in _pd().get_tool_definitions()
                if tool["name"] == "catia_hole")["description"]
    assert "catia_rect_pattern" in text
    assert "567.4502" in text, "the one-bore measurement is the claim"
    assert "EIGHT" in text


def test_the_pattern_description_says_a_hole_can_be_the_seed():
    text = next(tool for tool in _pd().get_tool_definitions()
                if tool["name"] == "catia_rect_pattern")["description"]
    assert "A HOLE CAN BE THE SEED" in text
    assert "4539.6014" in text and "8.00 bores" in text