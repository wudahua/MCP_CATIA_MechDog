"""A near-antipodal pair must keep the direction it was given.

2026-12-13 report, P0-2. Part 4's outline arc, drawn twice with `direction`
`ccw`, came out on the wrong half both times:

  * p1 (3.573, -16.309001), p2 (2.22, -16.548), centre (2.89643, -16.428101),
    R 0.686974 — the two ends sit at +9.9838 and +190.0544 degrees, 180.0677
    apart. Asked for ccw it answered "from -169.9486 to 9.9838, swept
    179.9323", bulge apex (3.0159, -17.1046): the -80 side, not the +100 side.
  * the same pair as start_angle/end_angle: flipped again.

The cause is a band, not a typo: `HALF_CIRCLE_TOL` is 1e-6 rad (0.000057 deg),
which only covers float noise. Six-decimal endpoints at R0.687 put a "half
circle" up to ~1e-4 rad (0.006 deg) off pi — 100x past that band — so the
short-arc rule flipped every one of them. `major=true` was the only way out,
and the report paid 12 tool calls to find it.

0.3.193 adds `DIRECTION_WINS_TOL` (0.5 deg): inside it the direction is kept and
the reply opens with "HALF CIRCLE". These tests use the report's own numbers.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp.tools.sketcher import (DIRECTION_WINS_TOL, HALF_CIRCLE_TOL,
                                      SketcherTools, _sweep_choice)

CX, CY, R = 2.89643, -16.428101, 0.686974
P1 = (3.573, -16.309001)
P2 = (2.22, -16.548)
#: Where the report says the ccw half bulges, and where the wrong half did.
APEX_WANTED = (2.7769, -15.7516)
APEX_WRONG = (3.0159, -17.1046)


def _angles() -> tuple[float, float]:
    a1 = math.atan2(P1[1] - CY, P1[0] - CX)
    a2 = math.atan2(P2[1] - CY, P2[0] - CX)
    return a1, a2


def _apex(start: float, sweep: float) -> tuple[float, float]:
    mid = start + sweep / 2.0
    return (CX + R * math.cos(mid), CY + R * math.sin(mid))


def test_the_pair_is_just_past_half_not_exactly_half() -> None:
    """If this were within HALF_CIRCLE_TOL the old band would already have covered it.

    The gap has to be inside DIRECTION_WINS_TOL and outside HALF_CIRCLE_TOL —
    otherwise the test proves nothing about the new band.
    """
    a1, a2 = _angles()
    span = (a2 - a1) % (2 * math.pi)
    assert span - math.pi > HALF_CIRCLE_TOL
    assert span - math.pi <= DIRECTION_WINS_TOL
    assert math.degrees(span) == pytest.approx(180.0677, abs=1e-3)


def test_ccw_keeps_the_ccw_half_on_the_report_pair() -> None:
    """The defect: this used to flip. Now it bulges to the +100 side."""
    a1, a2 = _angles()
    start, sweep, ccw = _sweep_choice(a1, a2, "ccw", False)
    assert ccw is True
    assert math.degrees(sweep) == pytest.approx(180.0677, abs=1e-3)
    apex = _apex(start, sweep)
    assert math.dist(apex, APEX_WANTED) < 1e-3
    assert math.dist(apex, APEX_WRONG) > 0.3      # not the half it drew before


def test_cw_still_takes_the_other_half() -> None:
    """The control: direction must still choose, so cw is the opposite half."""
    a1, a2 = _angles()
    start, sweep, ccw = _sweep_choice(a1, a2, "cw", False)
    assert ccw is False
    apex = _apex(start, sweep)
    assert math.dist(apex, APEX_WRONG) < 1e-3


def test_the_angle_form_of_the_same_pair_also_keeps_ccw() -> None:
    """The report tried start_angle=9.982631, end_angle=190.054399 — same answer."""
    start, sweep, ccw = _sweep_choice(
        math.radians(9.982631), math.radians(190.054399), "ccw", False)
    assert ccw is True
    assert math.degrees(sweep) == pytest.approx(180.0718, abs=1e-3)


def test_the_flip_outside_the_band_is_untouched() -> None:
    """The 2026-11-01 rule still applies: 181 degrees means the 179-degree arc."""
    _, sweep, ccw = _sweep_choice(math.radians(10), math.radians(191), "ccw", False)
    assert math.degrees(sweep) == pytest.approx(179.0, abs=1e-9)
    assert ccw is False


def test_the_band_is_wider_than_rounding_and_narrower_than_intent() -> None:
    """0.5 deg: above 6-decimal rounding (0.006 deg), below a real 181 deg."""
    assert math.degrees(DIRECTION_WINS_TOL) == pytest.approx(0.5, abs=1e-9)
    assert DIRECTION_WINS_TOL > math.radians(0.01)    # covers 1e-4 rad rounding
    assert DIRECTION_WINS_TOL < math.radians(1.0)     # a 181 deg sweep still flips


def test_the_reply_opens_with_half_circle_on_a_near_half_arc() -> None:
    """Report suggestion 2: the condition in the FIRST sentence, not the tail."""
    class _Curve:
        def SetCenter(self, point): self.center = point

    class _Factory:
        def CreateCircle(self, *args):
            return _Curve()

    tools = SketcherTools(connection=None)
    tools._active_factory = _Factory()
    tools._active_sketch = object()
    tools._ensure_sketch_open = lambda: None          # type: ignore[assignment]
    tools._note_ends = lambda *a, **k: None           # type: ignore[assignment]
    tools._note_element = lambda *a, **k: None        # type: ignore[assignment]

    reply = tools._draw_arc(CX, CY, R, p1=list(P1), p2=list(P2), direction="ccw")["message"]
    assert "HALF CIRCLE" in reply
    assert "decided WHICH half" in reply
    # The apex the report wanted, so the reader can check the half themselves.
    assert "2.77" in reply
    # And the way out, on the same line.
    assert "major=true" in reply


def test_a_deep_major_arc_still_states_the_short_way() -> None:
    """A 181-degree ask is a real 'more than half' and keeps the old message."""
    class _Curve:
        def SetCenter(self, point): self.center = point

    class _Factory:
        def CreateCircle(self, *args):
            return _Curve()

    tools = SketcherTools(connection=None)
    tools._active_factory = _Factory()
    tools._active_sketch = object()
    tools._ensure_sketch_open = lambda: None          # type: ignore[assignment]
    tools._note_ends = lambda *a, **k: None           # type: ignore[assignment]
    tools._note_element = lambda *a, **k: None        # type: ignore[assignment]

    reply = tools._draw_arc(0.0, 0.0, 10.0, start_angle=10.0, end_angle=191.0,
                            direction="ccw")["message"]
    assert "SHORT way round" in reply
    assert "HALF CIRCLE" not in reply
