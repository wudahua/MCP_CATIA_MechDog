"""0.3.176: the 2026-12-04 B32 acceptance report, P1-1 and P1-2.

Two high-priority items, both measured by the reporter on a real replay before
anything here was changed:

  P1-1  a profile built as "lines and arcs here, eight splines next" reported
        every end that meets a spline as loose - "8 of 168 / 8 of 88 / 8 of 24
        segment end(s)" - and then closed and padded at its analytic volume. The
        check paired only the segments of the call it was given.
  P1-2  a radius-less arc is drawn from centre + p1 + p2, and the two ends were
        required to agree to 1e-6 RELATIVE (1.6e-5 mm on R16.36). Six of the
        reporter's thirty arcs split by 0.000107 to 0.001612 mm and all six were
        refused, while the same tool calls 0.001 mm a seam and 0.05 mm a junction
        gap - a threshold fifty times tighter than the seam it protects.

What is pinned here, all without CATIA:
  1  a 0.000107 mm split is DRAWN, with the split and the mean radius reported
  2  a split that really is two arcs is still refused, with both fixes
  3  radius_tolerance_mm on the segment overrides the default limit
  4  pending_curves explains loose ends instead of calling the profile open
  5  a pending_curves count too small for the gap still warns, and says how many
     ends would remain loose
  6  ends that meet geometry already in the sketch count as joined
"""
from __future__ import annotations

import types

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.sketcher import SketcherTools


class _Recorder(SketcherTools):
    """A SketcherTools that records what it would draw instead of drawing it."""

    def __init__(self, document: str | None = None) -> None:
        super().__init__(connection=None)
        self._active_sketch = types.SimpleNamespace(Name="Sketch")
        self.calls: list[tuple] = []
        if document is not None:
            self.conn = types.SimpleNamespace(
                sketch_outlines={},
                active_document=types.SimpleNamespace(Name=document),
            )

    def _draw_line(self, x1, y1, x2, y2, construction=False):   # noqa: D401
        self.calls.append(("line", x1, y1, x2, y2))
        return "Line created"

    def _draw_arc(self, cx, cy, radius, start_angle=None, end_angle=None,
                  p1=None, p2=None, direction="ccw", major=False):
        self.calls.append(("arc", cx, cy, radius, start_angle, end_angle,
                           direction))
        return "Arc created"


#: The reporter's first refused arc, P11 S001: centre (9.8930, 39.6460), and the
#: two ends sit 16.362212 and 16.362105 mm from it - 0.000107 mm apart, which the
#: old 1e-6 relative guard read as "not one circle" and refused.
REPORTED_ARC = {
    "type": "arc",
    "center": [9.8930, 39.6460],
    "p1": [9.8930 + 16.362212, 39.6460],
    "p2": [9.8930, 39.6460 + 16.362105],
    "direction": "ccw",
}


def test_the_reporter_arc_is_drawn_and_the_split_is_reported():
    tools = _Recorder()

    reply = tools._draw_profile([REPORTED_ARC])["message"]

    assert [call[0] for call in tools.calls] == ["arc"], (
        "0.000107 mm of split must not stop the draw")
    radius = tools.calls[0][3]
    assert radius == pytest.approx((16.362212 + 16.362105) / 2.0, abs=1e-9)
    assert "no radius was given" in reply
    assert "0.000107" in reply, "the split the ends disagree by has to be named"
    assert "mean" in reply


def test_a_split_that_is_two_arcs_is_still_refused_with_both_fixes():
    tools = _Recorder()
    contradiction = {
        "type": "arc", "center": [0, 0],
        "p1": [10.0, 0.0], "p2": [0.0, 10.5],   # 0.5 mm apart on R10 = 5 %
        "direction": "ccw",
    }

    with pytest.raises(ArgumentRejected) as caught:
        tools._draw_profile([contradiction])

    message = str(caught.value)
    assert "radius_tolerance_mm" in message
    assert "5.000 %" in message or "0.5" in message


def test_radius_tolerance_mm_lets_a_deliberate_split_through():
    tools = _Recorder()
    wide = {
        "type": "arc", "center": [0, 0],
        "p1": [10.0, 0.0], "p2": [0.0, 10.5],
        "direction": "ccw", "radius_tolerance_mm": 1.0,
    }

    reply = tools._draw_profile([wide])["message"]

    assert [call[0] for call in tools.calls] == ["arc"]
    assert "0.500000" in reply


OPEN_V = [
    {"type": "line", "p1": [0, 0], "p2": [10, 0]},
    {"type": "line", "p1": [10, 0], "p2": [10, 10]},
]


def test_pending_curves_explains_the_loose_ends_instead_of_calling_it_open():
    tools = _Recorder()

    reply = tools._draw_profile(OPEN_V, pending_curves=1)["message"]

    assert "WARNING" not in reply and "NOT CLOSED" not in reply
    assert "NOT a closure verdict" in reply
    assert "pending_curves=1" in reply


def test_a_pending_count_too_small_still_warns_and_says_what_remains():
    tools = _Recorder()

    reply = tools._draw_profile(OPEN_V, pending_curves=0)["message"]

    assert "WARNING: NOT CLOSED" in reply
    assert "2 of 4" in reply


def test_ends_that_meet_geometry_already_in_the_sketch_count_as_joined():
    tools = _Recorder(document="T.CATPart")
    tools.conn.sketch_outlines["T.CATPart::Sketch"] = {
        "placement": None,
        "elements": [
            {"kind": "spline", "pts": [[0.0, 0.0], [5.0, 5.0], [10.0, 10.0]]},
        ],
    }

    reply = tools._draw_profile(OPEN_V)["message"]

    assert "WARNING" not in reply, (
        "the spline drawn by its own call closes both ends of this profile")
    assert "closed loop" in reply
    assert "already in this sketch" in reply
