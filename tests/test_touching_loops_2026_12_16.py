"""P0-3 of the 2026-12-16 report: touching loops, diagnosed from the record.

The report drew 54 triangles (162 lines) into one sketch, each triangle sharing
a corner with its neighbours, and catia_pocket answered NO_MATERIAL with nothing
about why. A contour that TOUCHES another at a corner is not a region CATIA can
resolve for a cut - one triangle pockets fine, the touching 54 remove nothing.

`_touching_loops_note` reads the drawing record (lines and arcs carry both of
their ends) and names the corner positions where 3+ segment ends meet. Offline:
a fake connection holding a `sketch_outlines` record.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

from catia_mcp.tools.part_design import PartDesignTools


def _tools(record: dict):
    conn = SimpleNamespace(sketch_outlines=record,
                           active_document=SimpleNamespace(Name="P.CATPart"))
    return PartDesignTools(conn)


def _sketch(name: str = "草图.1"):
    return SimpleNamespace(Name=name)


def _line(x1, y1, x2, y2):
    return {"kind": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2}


def test_two_triangles_sharing_one_corner_are_reported() -> None:
    # triangle A: (0,0) (10,0) (5,5); triangle B touches it at (10,0):
    # (10,0) (20,0) (15,5)
    segs = [_line(0, 0, 10, 0), _line(10, 0, 5, 5), _line(5, 5, 0, 0),
            _line(10, 0, 20, 0), _line(20, 0, 15, 5), _line(15, 5, 10, 0)]
    tools = _tools({"P.CATPart::草图.1": {"elements": segs}})
    note = tools._touching_loops_note(_sketch())
    assert "TOUCHING LOOPS" in note
    assert "(10, 0)" in note                 # the shared corner is named
    assert "6 line/arc segment" in note


def test_two_separate_triangles_say_nothing() -> None:
    segs = [_line(0, 0, 10, 0), _line(10, 0, 5, 5), _line(5, 5, 0, 0),
            _line(30, 0, 40, 0), _line(40, 0, 35, 5), _line(35, 5, 30, 0)]
    tools = _tools({"P.CATPart::草图.1": {"elements": segs}})
    assert tools._touching_loops_note(_sketch()) == ""


def test_a_single_closed_loop_says_nothing() -> None:
    segs = [_line(0, 0, 10, 0), _line(10, 0, 10, 10), _line(10, 10, 0, 10),
            _line(0, 10, 0, 0)]
    tools = _tools({"P.CATPart::草图.1": {"elements": segs}})
    assert tools._touching_loops_note(_sketch()) == ""


def test_no_record_says_nothing() -> None:
    tools = _tools({})
    assert tools._touching_loops_note(_sketch()) == ""


def test_arc_endpoints_count_as_vertices() -> None:
    # a half-circle arc from angle 0 to pi about (0,0) r=10 ends at (10,0) and
    # (-10,0); two lines meet both ends there, so each end has degree 3.
    arc = {"kind": "arc", "cx": 0.0, "cy": 0.0, "radius": 10.0,
           "start_rad": 0.0, "sweep_rad": math.pi}
    segs = [arc,
            _line(10, 0, 20, 0), _line(10, 0, 20, 10),
            _line(-10, 0, -20, 0), _line(-10, 0, -20, 10)]
    tools = _tools({"P.CATPart::草图.1": {"elements": segs}})
    note = tools._touching_loops_note(_sketch())
    assert "TOUCHING LOOPS" in note
    assert "(10, 0)" in note and "(-10, 0)" in note


def test_the_note_is_wired_into_both_no_material_replies() -> None:
    import inspect

    assert inspect.getsource(PartDesignTools._pocket).count(
        "_touching_loops_note(sketch, sketch_name)") == 1
    assert inspect.getsource(PartDesignTools._pocket_two_sided).count(
        "_touching_loops_note(sketch, sketch_name)") == 1
