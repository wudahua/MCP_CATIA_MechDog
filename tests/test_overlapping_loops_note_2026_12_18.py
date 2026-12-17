"""2026-12-17 report, issue 6: overlapping loops in one sketch.

The report's P07 keyway: D12 circle + top rectangle in ONE sketch closed with a
warning, then pocketed to NO_MATERIAL - and the pocket reply said only "check
the profile is closed" (the census/touching notes were read off a dead handle
after the rollback, so they all came out empty; measured on B30 2026-12-18:
dead handles answer 草图.2, the pre-rename auto id, while the record is keyed by
the original name).

No 2D boolean is needed: measured on B30 2026-12-18 on a 50x30x15 block, a D12
circle + 12x10 overlapping rectangle as two sketches, one 15 mm symmetric pocket
each, removed 1500.724 mm3 against 1500.724 mm3 analytic union. These tests pin
the reply changes:
  * `_overlapping_loops_note` names the pair and gives the own-sketch union
    route; disjoint loops and holes-in-a-plate say nothing;
  * the notes accept the pre-rollback name so a dead handle cannot blank them;
  * the pocket/pad NO_MATERIAL paths pass that name;
  * the close-sketch warning gives the same route.
"""
from __future__ import annotations

import inspect

from catia_mcp.tools.part_design import PartDesignTools

DOC = "Part1.CATPart"


class _Doc:
    Name = DOC


class _Conn:
    def __init__(self, record):
        self.active_document = _Doc()
        self.sketch_outlines = {f"{DOC}::KeySlot": record}


class _DeadSketch:
    """What a sketch handle reads after the rollback: the pre-rename id."""

    Name = "草图.2"


RECORD = {
    "elements": [
        {"kind": "circle", "cx": 25, "cy": 12, "radius": 6},
        {"kind": "rectangle", "x1": 19, "y1": 14, "x2": 31, "y2": 24},
    ]
}


def _tools(record):
    return PartDesignTools(_Conn(record))


def test_overlap_note_names_the_pair_and_the_union_route() -> None:
    note = _tools(RECORD)._overlapping_loops_note(_DeadSketch(), "KeySlot")
    assert "OVERLAPPING LOOPS" in note
    assert "circle" in note and "rectangle" in note
    assert "OWN sketch" in note
    assert "1500.724" in note
    assert "1 pair(s)" in note


def test_disjoint_loops_get_no_overlap_note() -> None:
    record = {"elements": [
        {"kind": "circle", "cx": 5, "cy": 5, "radius": 2},
        {"kind": "rectangle", "x1": 20, "y1": 20, "x2": 30, "y2": 30},
    ]}
    assert _tools(record)._overlapping_loops_note(_DeadSketch(), "KeySlot") == ""


def test_a_loop_inside_another_is_a_hole_not_an_overlap() -> None:
    record = {"elements": [
        {"kind": "rectangle", "x1": 0, "y1": 0, "x2": 50, "y2": 50},
        {"kind": "circle", "cx": 25, "cy": 25, "radius": 5},
    ]}
    assert _tools(record)._overlapping_loops_note(_DeadSketch(), "KeySlot") == ""


def test_a_missing_record_says_nothing() -> None:
    assert _tools({})._overlapping_loops_note(_DeadSketch(), "KeySlot") == ""


def test_notes_use_the_pre_rollback_name_not_the_dead_handle() -> None:
    tools = _tools(RECORD)
    # _DeadSketch.Name = 草图.2 is what a dead handle answers; with today's
    # signature the helpers returned "" (measured on B30 2026-12-18)
    census = tools._contour_census(_DeadSketch(), "KeySlot")
    assert "D12" in census and "12 x 10" in census
    assert tools._contour_census(_DeadSketch()) == ""
    note = tools._overlapping_loops_note(_DeadSketch(), "KeySlot")
    assert "OVERLAPPING LOOPS" in note
    assert tools._overlapping_loops_note(_DeadSketch()) == ""


def test_pocket_no_material_paths_pass_the_pre_rollback_name() -> None:
    one = inspect.getsource(PartDesignTools._pocket)
    assert "_contour_census(sketch, sketch_name)" in one
    assert "_touching_loops_note(sketch, sketch_name)" in one
    assert "_overlapping_loops_note(sketch, sketch_name)" in one
    assert "_material_offset_hint(sketch, sketch_name)" in one
    assert one.index('sketch_name = getattr(sketch, "Name", None)') < one.index(
        "gone = self._remove_feature(part, pocket, body)")
    two = inspect.getsource(PartDesignTools._pocket_two_sided)
    assert "_contour_census(sketch, sketch_name)" in two
    assert "_overlapping_loops_note(sketch, sketch_name)" in two
    assert two.index('sketch_name = getattr(sketch, "Name", None)') < two.index(
        "gone = self._remove_feature(part, pocket, body)")


def test_pad_no_material_path_also_names_overlapping_loops() -> None:
    body = inspect.getsource(PartDesignTools._pad)
    assert "_overlapping_loops_note(sketch, sketch_name)" in body


def test_close_sketch_warning_gives_the_own_sketch_union_route() -> None:
    from catia_mcp.tools.sketcher import SketcherTools

    tools = SketcherTools(connection=None)
    tools._active_sketch = type("S", (), {"Name": "KeySlot"})()
    tools._note_element("circle", cx=25, cy=12, radius=6)
    tools._note_element("rectangle", x1=19, y1=14, x2=31, y2=24)
    warning = tools._loop_warning("KeySlot")
    assert "partially overlap" in warning
    assert "OWN sketch" in warning
    assert "1500.724" in warning
