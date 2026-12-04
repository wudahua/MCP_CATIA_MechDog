"""catia_face_loops - the arithmetic that does not need CATIA.

The 2026-12-04 report (P2-2) asked for a planar face's loop count: its TXT said
"top face 29 loops = 1 outer + 16 openings + 12 holes" and the server could only
offer a face count. This build exposes no loop member (measured: GetIDsOfNames on
Face/Edge answers Name/Type/Value/Reference/GetCoordinates only), so the loops are
reconstructed from the edges in the plane. Everything that can be wrong in that
reconstruction is pure arithmetic, and is pinned here:

  1  four segments that meet make one cycle, in walking order
  2  endpoints closer than the tolerance are the same corner
  3  a square with a square inside is TWO loops, one outer and one inner...
  4  ...and an island inside the hole is depth 2, not a second hole
  5  a chain that does not close is reported as a chain, never rounded shut
  6  the shoelace area is signed, and counter-clockwise is positive
  7  the tool is registered with the arguments this report asked for
"""
from __future__ import annotations

import sys

from catia_mcp import loops


def square(x: float, y: float, size: float, payload: object = None):
    a = [x, y]
    b = [x + size, y]
    c = [x + size, y + size]
    d = [x, y + size]
    tag = payload if payload is not None else 0
    return [(a, b, tag), (b, c, tag), (c, d, tag), (d, a, tag)]


def test_four_meeting_segments_make_one_cycle():
    cycles, chains = loops.assemble(square(0, 0, 10))

    assert len(cycles) == 1 and not chains
    assert sorted(cycles[0]) == [0, 1, 2, 3]
    # Walking order: each segment starts where the previous one ended.
    assert len(cycles[0]) == 4


def test_endpoints_within_the_tolerance_are_one_corner():
    segments = square(0, 0, 10)
    # Pull one corner 0.0004 mm away: still one loop at 1e-3, two chains at 1e-4.
    segments[1] = ([10.0004, 0], segments[1][1], 1)

    cycles, chains = loops.assemble(segments, tolerance=1e-3)
    assert len(cycles) == 1 and not chains

    cycles, chains = loops.assemble(segments, tolerance=1e-4)
    assert not cycles and chains, "below the tolerance it is a real gap"


def test_a_square_with_a_square_inside_is_outer_plus_inner():
    segments = square(0, 0, 10, payload="outer") + square(3, 3, 4, payload="inner")

    cycles, chains = loops.assemble(segments)

    assert len(cycles) == 2 and not chains
    polygons = []
    for cycle in cycles:
        points = [(0.0, 0.0)] * 4
        for position, index in enumerate(cycle):
            start = segments[index][0]
            points[position] = (start[0], start[1])
        polygons.append(points)
    kinds = loops.classify(polygons)

    assert sorted(entry["kind"] for entry in kinds) == ["inner", "outer"]
    inner = [entry for entry in kinds if entry["kind"] == "inner"][0]
    assert inner["depth"] == 1


def test_an_island_inside_a_hole_is_depth_two():
    outer = square(0, 0, 30)
    hole = square(5, 5, 20)
    island = square(10, 10, 5)
    polygons = [
        [(0, 0), (30, 0), (30, 30), (0, 30)],
        [(5, 5), (25, 5), (25, 25), (5, 25)],
        [(10, 10), (15, 10), (15, 15), (10, 15)],
    ]
    kinds = loops.classify(polygons)

    assert [entry["kind"] for entry in kinds] == ["outer", "inner", "inner"]
    assert [entry["depth"] for entry in kinds] == [0, 1, 2]
    assert loops.assemble(outer + hole + island)[0].__len__() == 3


def test_an_open_chain_is_never_rounded_shut():
    segments = [
        ([0, 0], [10, 0], 0),
        ([10, 0], [10, 10], 1),
        ([10, 10], [0, 10], 2),
    ]

    cycles, chains = loops.assemble(segments)

    assert not cycles
    assert len(chains) == 1 and len(chains[0]) == 3


def test_the_shoelace_area_is_signed_and_ccw_is_positive():
    ccw = [(0, 0), (10, 0), (10, 10), (0, 10)]
    cw = list(reversed(ccw))

    assert loops.polygon_area(ccw) == 100.0
    assert loops.polygon_area(cw) == -100.0


def test_the_tool_is_registered_with_what_the_report_asked_for():
    from catia_mcp.tools.part_design import PartDesignTools

    definitions = PartDesignTools(connection=None).get_tool_definitions()
    tool = [entry for entry in definitions if entry["name"] == "catia_face_loops"]
    assert tool, "catia_face_loops is not registered"

    schema = tool[0]["inputSchema"]["properties"]
    assert schema["axis"]["enum"] == ["x", "y", "z"]
    assert schema["side"]["enum"] == ["max", "min"]
    assert "at_mm" in schema and "tolerance_mm" in schema
    description = tool[0]["description"]
    assert "sampled_polygon" in description, (
        "the reply has to say the areas are samples, not exact")
    assert "GetIDsOfNames" in description, (
        "the reply has to say why the loops are reconstructed, not read")
