"""0.3.171: the rest of the 2026-12-02 grabber report - F-4, F-7, F-9, F-10.

0.3.170 took the three P0s. What it left was a mix of one shipped falsehood and
three replies that had no arithmetic in them:

* F-4 - 0.3.170's own note said "no API in this build returns an edge's middle"
  and promised a `point_at_mid` field the code never wrote, while `samples` used
  that API on the same edges. Measured on B30 2026-12-03: 12/12 straight edges of
  a 30x30x20 block, and the 16 mm boss edge whose point_on_edge was x=80.000 (its
  own end) has its middle at x=88.000. The field exists now, and the note and the
  schema are pinned against each other.
* F-7 - a pad said "delta +40613.6" and nothing about what its own prism could
  hold. Measured: 800 mm2 x 40 mm with the prism clear of the body adds exactly
  +32000.0000; the same prism half over the body adds +16000.0000 - so a pad can
  never add more than profile x sweep, and the report's +8613.6 was a bigger
  profile, not material outside it.
* F-9 - centre + p1 + p2 fix a radius; the tool demanded one anyway and left an
  empty sketch behind.
* F-10 - "delete them with catia_delete_feature(names=[...])" is prose, not a
  call. `data.orphans` and `data.orphans_call` carry the real one, newest first.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected


def _pd():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


def _sk():
    from catia_mcp.tools.sketcher import SketcherTools

    return SketcherTools(connection=None)


class _Sketch:
    def __init__(self, name: str = "S1") -> None:
        self.Name = name


class _Conn:
    """Only what the two notes read: the active document and the draw record."""

    def __init__(self, elements, name: str = "S1",
                 document: str = "P.CATPart") -> None:
        self.active_document = SimpleNamespace(Name=document)
        self.sketch_outlines = {f"{document}::{name}": {"elements": elements}}


def _pad_note(elements, added: float, sweep: float = 40.0,
              name: str = "S1") -> str:
    tools = _pd()
    tools.conn = _Conn(elements, name)
    return tools._pad_profile_note(_Sketch(name), sweep, added)


RECT = {"kind": "rectangle", "x1": 0.0, "y1": 0.0, "x2": 40.0, "y2": 20.0}


# ── F-4: the middle of an edge ─────────────────────────────────────────


def test_the_note_no_longer_claims_the_middle_is_unreachable():
    note = _pd()._edge_coords_note(0)
    assert "point_at_mid" in note
    assert "not reachable" not in note
    assert "12/12" in note and "x=88.000" in note


def test_the_schema_and_the_runtime_note_name_the_same_two_fields():
    definition = [tool for tool in _pd().get_tool_definitions()
                  if tool["name"] == "catia_list_edges"][0]
    text = definition["inputSchema"]["properties"]["coords"]["description"]
    note = _pd()._edge_coords_note(0)
    for field in ("point_at_mid", "point_at_mid_unknown"):
        assert field in text, f"the schema has to list {field}"
        assert field in note, f"the reply has to list {field}"
    assert "refuse on an edge reference" not in text


def test_the_middle_is_read_from_the_edge_at_half_its_length():
    """The call `samples` already used: 50 % of the edge, as an object."""
    from catia_mcp.tools.part_design import _ProbePoints

    class _Factory:
        def __init__(self) -> None:
            self.calls = []

        def AddNewPointOnCurveFromPercent(self, edge, ratio, flag):  # noqa: N802
            self.calls.append((edge, ratio, flag))
            return SimpleNamespace(Name="P")

    class _Set:
        Name = "MCP_probe_points"

        def AppendHybridShape(self, shape) -> None:  # noqa: N802 - CATIA spelling
            self.appended = shape

    class _Sets:
        def Add(self):  # noqa: N802 - CATIA spelling
            return _Set()

    class _Part:
        def __init__(self) -> None:
            self.HybridShapeFactory = _Factory()
            self.HybridBodies = _Sets()
            self.InWorkObject = None

    part = _Part()
    probe = _ProbePoints(SimpleNamespace(), part)
    edge = object()
    probe.add_on_edge(edge, 0.5)
    assert part.HybridShapeFactory.calls == [(edge, 0.5, 0)]


# ── F-7: what the pad's own prism could hold ───────────────────────────


def test_a_pad_that_is_all_new_material_says_so():
    note = _pad_note([RECT], 32000.0)
    assert "800.000 mm2" in note and "32000.0 mm3" in note
    assert "100%" in note
    assert "WHOLE prism is new material" in note
    assert "sketch plane's offset" in note


def test_a_pad_that_merges_says_how_much_of_it_was_new():
    note = _pad_note([RECT], 24000.0)
    assert "75%" in note
    assert "overlapped material that was already there" in note
    assert "WHOLE prism" not in note


def test_a_pad_that_adds_more_than_its_prism_is_flagged_unverified():
    """Impossible by construction, so it is a disagreement about the profile."""
    note = _pad_note([RECT], 41000.0)
    assert "MORE than that" in note
    assert "UNVERIFIED" in note
    assert "catia_get_inertia" in note


def test_an_arc_in_the_profile_keeps_the_reply_silent():
    """The draw record holds an arc's points, not its area - so no number."""
    arc = {"kind": "arc", "cx": 0, "cy": 0, "radius": 5, "a1": 0, "a2": 90}
    assert _pad_note([RECT, arc], 32000.0) == ""


def test_two_contours_are_summed_and_the_reply_says_so():
    other = {"kind": "rectangle", "x1": 10.0, "y1": 0.0, "x2": 25.0, "y2": 10.0}
    note = _pad_note([RECT, other], 32000.0)
    assert "2 contours" in note
    assert "950.000 mm2" in note, "800 + 150"
    assert "counted twice" in note


def test_a_sketch_the_record_does_not_hold_gets_no_arithmetic():
    tools = _pd()
    tools.conn = _Conn([RECT], name="S9")
    assert tools._pad_profile_note(_Sketch("S1"), 40.0, 32000.0) == ""


def test_a_sweep_of_zero_or_less_gets_no_arithmetic():
    assert _pad_note([RECT], 32000.0, sweep=0.0) == ""


# ── F-9: centre + two ends fix the radius ──────────────────────────────


def test_an_arc_with_centre_and_two_ends_needs_no_radius():
    plan = _sk()._plan_segment(2, {"type": "arc", "center": [0.0, 0.0],
                                   "p1": [10.0, 0.0], "p2": [0.0, 10.0],
                                   "direction": "ccw"})
    assert plan["radius"] == pytest.approx(10.0)
    assert plan["start"] == pytest.approx((10.0, 0.0))
    assert plan["end"] == pytest.approx((0.0, 10.0))
    assert plan["adjust"], "the derived radius is stated, not silent"
    assert "no radius was given" in plan["adjust"][0]
    assert "R10.000000" in plan["adjust"][0]


def test_each_end_may_be_a_whisker_off_the_other_radius():
    """1e-6 x max(radius) is the tolerance, the same rule the centre move uses."""
    plan = _sk()._plan_segment(2, {"type": "arc", "center": [0.0, 0.0],
                                   "p1": [10.0, 0.0], "p2": [0.0, 10.000004],
                                   "direction": "ccw"})
    assert plan["radius"] == pytest.approx(10.000002, abs=1e-6)


def test_two_ends_that_are_not_on_one_circle_are_refused_with_both_distances():
    with pytest.raises(ArgumentRejected) as caught:
        _sk()._plan_segment(1, {"type": "arc", "center": [0.0, 0.0],
                                "p1": [10.0, 0.0], "p2": [12.0, 0.0]})
    assert caught.value.code == "ARC_RADIUS_UNDERDETERMINED"
    message = str(caught.value)
    assert "10.000000" in message and "12.000000" in message
    assert "Nothing was drawn" in message


def test_an_end_that_is_the_centre_cannot_fix_a_radius():
    with pytest.raises(ArgumentRejected) as caught:
        _sk()._plan_segment(1, {"type": "arc", "center": [0.0, 0.0],
                                "p1": [0.0, 0.0], "p2": [10.0, 0.0]})
    assert caught.value.code == "ARC_RADIUS_UNDERDETERMINED"
    assert "IS the centre" in str(caught.value)


def test_a_missing_radius_without_two_ends_still_names_the_argument():
    """Angles do not fix a radius, so the old refusal stays - and names it."""
    with pytest.raises(ArgumentRejected) as caught:
        _sk()._plan_segment(1, {"type": "arc", "center": [0.0, 0.0],
                                "start_angle": 0, "end_angle": 90})
    assert caught.value.code == "BAD_ARGUMENT"
    assert "radius" in str(caught.value)


def test_a_radius_that_is_given_is_still_checked_against_the_ends():
    """The derived route must not disable the contradiction check."""
    with pytest.raises(ArgumentRejected) as caught:
        _sk()._plan_segment(1, {"type": "arc", "center": [0.0, 0.0],
                                "radius": 30.0, "p1": [-30.05, 0.0],
                                "p2": [30.05, 0.0]})
    assert caught.value.code == "ARC_RADIUS_MISMATCH"


# ── F-10: the orphan list and the call that removes it ─────────────────


def test_the_orphan_call_is_exact_and_newest_first():
    from catia_mcp.tools.planner import PlannerTools

    call = PlannerTools._orphans_call(["S_sp_y0p", "Datum_yz_-40"])
    assert call == "catia_delete_feature(names=['Datum_yz_-40', 'S_sp_y0p'])"


# ── the delete that answered "Deleted 1 element(s)" for a typo ─────────


def test_a_name_that_was_never_there_is_not_a_deletion():
    """Measured on B30 2026-12-03: names=['NoSuchFeature'] on a padded part
    answered "Deleted 1 element(s)" while 凸台.1 was still in the tree."""
    failed, names, gone, never = _pd()._classify_delete_failures(
        ["'NoSuchFeature' (No feature ... named 'NoSuchFeature')"],
        ["NoSuchFeature"], alive={"凸台.1"}, before={"凸台.1"})
    assert gone == 0
    assert never == ["NoSuchFeature"]
    assert names == ["NoSuchFeature"], "the refusal has to survive"
    assert "NoSuchFeature" in failed[0]


def test_a_name_taken_by_this_call_counts_as_deleted():
    _failed, names, gone, never = _pd()._classify_delete_failures(
        ["'S1' (No feature ... named 'S1')"], ["S1"],
        alive={"凸台.1"}, before={"凸台.1", "S1"})
    assert gone == 1 and never == [] and names == []


def test_a_name_that_is_still_there_stays_a_failure():
    _failed, names, gone, never = _pd()._classify_delete_failures(
        ["'S1' (SKETCH_CONSUMED_BY: ...)"], ["S1"],
        alive={"S1"}, before={"S1"})
    assert gone == 0 and never == [] and names == ["S1"]