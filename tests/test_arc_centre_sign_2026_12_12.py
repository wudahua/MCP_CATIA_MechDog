"""0.3.187: a spec table's arc row written in the OTHER sign convention.

Measured on the 2026-12-12 nail-clipper TXT (v2.6, appendix B): 8 of its arc
rows give a centre that is not the stated radius from their own two ends, and
every one of the 8 fits EXACTLY - to 1e-6 mm - once ONE coordinate's sign is
flipped (6 in P02.S2 on v, 2 in P02.S3 on u). That is one table written against
the other sign from the points printed beside it, not eight typos, and it is
invisible in the numbers until somebody checks the radius: the tool refused
with "pass radius=<what one end says>" and "move the ends", and both of those
change the shape.

What is pinned here, all without CATIA:
  1  the helper finds the flip, and names which coordinate it was
  2  it finds NOTHING when no mirror fits, so a well-formed row can never be
     "repaired" onto a different circle
  3  the refusal names the fitting mirror centre, so the caller has a third
     fix that keeps centre, radius and both ends
  4  repair_centre=true draws THAT arc, with the centre it actually used named
"""
from __future__ import annotations

import types

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.sketcher import SketcherTools, _centre_mirrors


class _Recorder(SketcherTools):
    """A SketcherTools that records what it would draw instead of drawing it."""

    def __init__(self) -> None:
        super().__init__(connection=None)
        self._active_sketch = types.SimpleNamespace(Name="Sketch")
        self.calls: list[tuple] = []

    def _draw_line(self, x1, y1, x2, y2, construction=False):   # noqa: D401
        self.calls.append(("line", x1, y1, x2, y2))
        return "Line created"

    def _draw_arc(self, cx, cy, radius, start_angle=None, end_angle=None,
                  p1=None, p2=None, direction="ccw", major=False):
        self.calls.append(("arc", cx, cy, radius, direction))
        return "Arc created"


#: P02.S2 arc 1 of the TXT: centre (3.576, -1.000), R1, ends (3.576, 0) and
#: (4.573, 0.921). The second end is 2.164 mm from that centre, not 1.000.
SMALL_ARC = {
    "type": "arc", "center": [3.576, -1.000], "radius": 1.000,
    "p1": [3.576, 0.000], "p2": [4.573, 0.921], "direction": "ccw",
}

#: P02.S2 arc 2: centre (-32.376, -41.140), R40, ends (7.500, 37.991) and
#: (7.101, 47.586). Both ends are 48.6 and 57.1 mm from that centre - the row
#: that made the tool refuse the whole profile.
WIDE_ARC = {
    "type": "arc", "center": [-32.376, -41.140], "radius": 40.000,
    "p1": [7.500, 37.991], "p2": [7.101, 47.586], "direction": "ccw",
}


def test_the_helper_finds_the_v_flip():
    found = _centre_mirrors(SMALL_ARC["center"], 1.000,
                            SMALL_ARC["p1"], SMALL_ARC["p2"])
    assert found is not None
    assert found["flip"] == "v"
    assert found["centre"] == pytest.approx([3.576, 1.000])
    # the table is printed to 0.001 mm, so "fits" means 1.2e-4 here
    assert found["gap_mm"] < 2e-3

    wide = _centre_mirrors(WIDE_ARC["center"], 40.000,
                           WIDE_ARC["p1"], WIDE_ARC["p2"])
    assert wide is not None and wide["flip"] == "v"
    assert wide["centre"] == pytest.approx([-32.376, 41.140])


def test_the_helper_scans_the_u_flip_too():
    """P02.S3 arc 1 is the same row shape with u flipped instead."""
    found = _centre_mirrors([32.376, 41.140], 38.500,
                            [6.005, 38.109], [6.091, 42.738])
    assert found is not None
    assert found["flip"] == "u"
    assert found["centre"] == pytest.approx([-32.376, 41.140])


def test_no_mirror_fits_means_no_repair_is_offered():
    assert _centre_mirrors([0.0, 0.0], 1.0, [5.0, 0.0], [0.0, 5.0]) is None


def test_the_refusal_names_the_mirrored_centre_it_would_have_used():
    tools = _Recorder()

    with pytest.raises(ArgumentRejected) as caught:
        tools._draw_profile([WIDE_ARC])

    message = str(caught.value)
    assert "repair_centre" in message
    assert "-32.376" in message and "41.140" in message
    assert "v sign flipped" in message
    assert tools.calls == [], "a refused profile must draw nothing"


def test_repair_centre_draws_that_arc_at_the_mirrored_centre():
    tools = _Recorder()
    repaired = dict(WIDE_ARC, repair_centre=True)

    reply = tools._draw_profile([repaired])["message"]

    arcs = [call for call in tools.calls if call[0] == "arc"]
    assert len(arcs) == 1
    assert arcs[0][1] == pytest.approx(-32.376)
    assert arcs[0][2] == pytest.approx(41.140)
    assert arcs[0][3] == pytest.approx(40.000)
    assert "v sign flipped" in reply


def test_a_well_formed_row_is_never_moved_by_the_flag():
    tools = _Recorder()
    good = dict(SMALL_ARC, center=[3.576, 1.000], repair_centre=True)

    reply = tools._draw_profile([good])

    arc = [call for call in tools.calls if call[0] == "arc"][0]
    # the ordinary path keeps the radius and moves the centre by the 0.00012 mm
    # the printed ends disagree by - it must NOT jump to the mirrored centre.
    assert arc[1] == pytest.approx(3.576, abs=1e-3)
    assert arc[2] == pytest.approx(1.000, abs=1e-3)
    assert "sign flipped" not in reply
