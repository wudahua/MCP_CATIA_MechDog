"""The wall around a profile: the 2026-12-11 report's Q2, in arithmetic.

Every case here is a number that can be computed twice - once by the offset
module and once by hand, or by sampling - because the failure this guards
against is a wall that is geometrically wrong and still builds. The report's own
part is the standing example: 17 segments in, 35 out, and the only reason the
answer could be trusted was that the revolve came out at 563 238.2 mm3 against
the source's 563 200.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp import offset as offset_geometry
from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.sketcher import SketcherTools


def _tools() -> SketcherTools:
    return SketcherTools(connection=None)


def _plan(segments: list[dict]) -> list[dict]:
    tools = _tools()
    return [tools._plan_segment(index, raw)
            for index, raw in enumerate(segments, start=1)]


def _line(p1, p2) -> dict:
    return {"type": "line", "p1": list(p1), "p2": list(p2)}


def _arc(center, radius, p1, p2, direction="ccw") -> dict:
    return {"type": "arc", "center": list(center), "radius": radius,
            "p1": list(p1), "p2": list(p2), "direction": direction}


# ── the shapes, one rule each ───────────────────────────────────────────────


def test_a_single_line_becomes_a_rectangle() -> None:
    elements = offset_geometry.from_plan(_plan([_line((0, 0), (100, 0))]))
    shape = offset_geometry.band(elements, 3.0)
    assert len(shape["elements"]) == 4          # n=1 -> 2n+2
    assert abs(offset_geometry.area(shape["elements"])) == pytest.approx(
        100 * 6, abs=1e-9)
    assert shape["cap_mm"] == pytest.approx([6.0, 6.0], abs=1e-9)
    box = offset_geometry.bbox(shape["elements"])
    assert (box["y_min"], box["y_max"]) == pytest.approx((-3.0, 3.0), abs=1e-12)


def test_a_tangent_corner_keeps_the_thickness_exactly() -> None:
    # Line, an R3 arc tangent at both ends, then a line. For a tangent-
    # continuous profile the band's area is 2*t*L exactly - the curvature terms
    # of the two sides cancel - so this compares the whole chain (offset,
    # trimming, the R6 outer arc and both caps) against one multiplication.
    plan = _plan([_line((0, 0), (10, 0)),
                  _arc((10, 3), 3, (10, 0), (13, 3)),
                  _line((13, 3), (13, 20))])
    elements = offset_geometry.from_plan(plan)
    shape = offset_geometry.band(elements, 3.0)
    length = 10.0 + 17.0 + math.pi * 3.0 / 2.0
    assert abs(offset_geometry.area(shape["elements"])) == pytest.approx(
        2 * 3.0 * length, rel=1e-12)
    # The 3 mm wall exactly eats the R3 fillet: the inner side has a sharp
    # corner at the arc's centre and no arc at all.
    inner = [element for element in shape["elements"]
             if element["kind"] == "arc" and abs(element["r"] - 3.0) < 1e-9]
    assert inner == []
    # The outer side is the same arc, concentric, at R6.
    outer = [element for element in shape["elements"] if element["kind"] == "arc"]
    assert len(outer) == 1
    assert outer[0]["r"] == pytest.approx(6.0, abs=1e-12)
    assert outer[0]["c"] == pytest.approx((10.0, 3.0), abs=1e-12)


def test_an_arc_at_radius_equal_to_the_wall_collapses() -> None:
    # The report's own degeneracy: one R3 arc in a 3 mm wall. It vanishes on the
    # inner side and the two neighbours are intersected at the arc's centre -
    # which is where the sharp corner belongs, and is why the report's 17
    # segments produced 35 rather than 36.
    plan = _plan([_line((0, 0), (10, 0)),
                  _arc((10, 3), 3, (10, 0), (13, 3)),
                  _line((13, 3), (13, 20))])
    shape = offset_geometry.band(offset_geometry.from_plan(plan), 3.0)
    assert shape["collapsed"]["first"] == [2]
    assert len(shape["elements"]) == 7          # 2n+2 = 8, minus the collapsed arc
    corners = [(element["a"], element["b"]) for element in shape["elements"]
               if element["kind"] == "line"]
    assert ((10.0, 3.0), (10.0, 20.0)) in [
        (tuple(round(value, 9) for value in pair[0]),
         tuple(round(value, 9) for value in pair[1])) for pair in corners]


def test_an_arc_that_would_pass_through_its_own_centre_is_refused() -> None:
    plan = _plan([_line((0, 0), (10, 0)),
                  _arc((10, 3), 3, (10, 0), (13, 3)),
                  _line((13, 3), (13, 20))])
    with pytest.raises(offset_geometry.OffsetRefused) as caught:
        offset_geometry.band(offset_geometry.from_plan(plan), 5.0)
    assert caught.value.code == "OFFSET_ARC_COLLAPSES"
    assert caught.value.data["offset_radius_mm"] == pytest.approx(-2.0)


def test_a_slot_narrower_than_the_wall_is_refused_not_built() -> None:
    # A 2 mm gap and a 3 mm wall: each inward offset runs out through the far
    # wall. The closed outline that comes back is still a simple polygon, so the
    # self-crossing check cannot see it - only the offset-versus-profile check
    # can.
    plan = _plan([_line((0, 0), (20, 0)),
                  _line((20, 0), (20, 2)),
                  _line((20, 2), (0, 2))])
    with pytest.raises(offset_geometry.OffsetRefused) as caught:
        offset_geometry.band(offset_geometry.from_plan(plan), 3.0)
    assert caught.value.code == "OFFSET_OVERRUNS_PROFILE"
    assert caught.value.data["crossings"] >= 1
    # The same slot with room for the wall is built, and 2tL minus the two
    # corner corrections is exact: 2*3*50 - 2*9*(1 - pi/4).
    wide = _plan([_line((0, 0), (20, 0)),
                  _line((20, 0), (20, 10)),
                  _line((20, 10), (0, 10))])
    shape = offset_geometry.band(offset_geometry.from_plan(wide), 3.0)
    expected = 2 * 3.0 * 50.0 - 2 * 9.0 * (1.0 - math.pi / 4.0)
    assert abs(offset_geometry.area(shape["elements"])) == pytest.approx(
        expected, rel=1e-12)


def test_the_exact_area_matches_the_same_outline_sampled() -> None:
    # An independent route to the same number: walk the band as a polygon at
    # 20000 points per arc and use the shoelace formula. If the arc term of the
    # Green's-theorem integral were wrong, this would disagree.
    plan = _plan([_line((0, 0), (10, 0)), _line((10, 0), (10, 10))])
    shape = offset_geometry.band(offset_geometry.from_plan(plan), 3.0)
    points: list[tuple[float, float]] = []
    for element in shape["elements"]:
        if element["kind"] == "line":
            points.append(element["a"])
            continue
        steps = 20000
        for step in range(steps):
            angle = element["a0"] + element["sweep"] * step / steps
            points.append(offset_geometry._on_circle(element["c"], element["r"],
                                                     angle))
    sampled = 0.5 * sum(
        points[index][0] * points[(index + 1) % len(points)][1]
        - points[(index + 1) % len(points)][0] * points[index][1]
        for index in range(len(points)))
    exact = offset_geometry.area(shape["elements"])
    assert sampled == pytest.approx(exact, rel=1e-9)


def test_pappus_matches_a_cylinder_shell() -> None:
    # A 3 mm band from x = 10 to 13, 20 mm tall, revolved about the vertical
    # axis: pi*h*(r2^2 - r1^2) = pi*20*69. Pappus says 2*pi*(the first moment).
    plan = _plan([_line((11.5, 0), (11.5, 20))])
    shape = offset_geometry.band(offset_geometry.from_plan(plan), 1.5)
    volume = offset_geometry.volume_by_pappus(shape["elements"], "vertical")
    assert volume == pytest.approx(math.pi * 20.0 * (13.0 ** 2 - 10.0 ** 2),
                                   rel=1e-12)
    # The moment carries the traversal's sign (this band runs clockwise), which
    # is why the volume takes its magnitude - a wall's volume cannot be negative
    # and the direction it was drawn in is not a physical property.
    assert abs(offset_geometry.moment_x(shape["elements"])) == pytest.approx(
        11.5 * 60.0, rel=1e-12)


def test_a_closed_profile_is_refused_with_the_reason() -> None:
    plan = _plan([_line((0, 0), (10, 0)), _line((10, 0), (10, 10)),
                  _line((10, 10), (0, 10)), _line((0, 10), (0, 0))])
    with pytest.raises(offset_geometry.OffsetRefused) as caught:
        offset_geometry.band(offset_geometry.from_plan(plan), 3.0)
    assert caught.value.code == "OFFSET_CLOSED_PROFILE"


# ── the tool around it ──────────────────────────────────────────────────────


def test_the_tool_builds_the_wall_and_reports_the_numbers() -> None:
    tools = _tools()
    plan = _plan([_line((0, 0), (10, 0)),
                  _arc((10, 3), 3, (10, 0), (13, 3)),
                  _line((13, 3), (13, 20))])
    band_plan, note = tools._offset_profile(plan, {"distance": 3.0,
                                                   "side": "left"})
    assert len(band_plan) == 7
    assert "3 segment(s) in, 7 out" in note
    assert "190.2743 mm2" in note              # 2*3*31.71239
    assert "12445.3774 mm3" in note            # Pappus about x = 0
    assert "COLLAPSED on the first side" in note
    assert band_plan[0]["kind"] == "line"


def test_a_bad_offset_spec_refuses_before_drawing() -> None:
    tools = _tools()
    plan = _plan([_line((0, 0), (10, 0))])
    for spec in ({"side": "left"}, {"distance": 0}, {"distance": "three"},
                 {"distance": 3, "side": "up"}, "3 mm", [3.0]):
        with pytest.raises((ArgumentRejected, Exception)):
            tools._offset_profile(plan, spec)
    # "3" is accepted: it is the same number, and refusing it would be about
    # JSON types rather than about a wall.
    band_plan, _note = tools._offset_profile(plan, {"distance": "3"})
    assert len(band_plan) == 4


def test_the_schema_describes_the_offset_and_its_refusals() -> None:
    schema = [entry for entry in _tools().get_tool_definitions()
              if entry["name"] == "catia_sketch_profile"][0]
    properties = schema["inputSchema"]["properties"]
    assert "offset" in properties
    assert properties["offset"]["required"] == ["distance"]
    text = properties["offset"]["description"]
    for word in ("CONCENTRIC", "MITRED", "ROUNDED", "COLLAPSES",
                 "OFFSET_OVERRUNS_PROFILE", "OFFSET_CLOSED_PROFILE",
                 "Pappus"):
        assert word in text
    assert "side" in properties["offset"]["properties"]


def test_the_dispatch_passes_the_offset_through() -> None:
    # The keyword is only useful if `_draw_profile` receives it; a schema plus a
    # method that nothing calls is the failure mode this pins.
    import inspect

    source = inspect.getsource(SketcherTools._draw_profile)
    assert "self._offset_profile(plan, offset)" in source
    assert "offset_note" in source
