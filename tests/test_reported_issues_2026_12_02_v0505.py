"""0.3.168: the 2026-12-02 second-round report, items §3.1-§3.4 and §4.

The first round's P0s were confirmed fixed by the reporter (the over-cut guard
rolled a 4.12x fillet back with the volume unchanged, and rebuilding P01 with
the R3s before the R15s moved its volume from +1.02% to +0.0136%). What is
pinned here is what that round left:

* §3.1 a rejected edge that failed on UpdateObject is a TOPOLOGY refusal, and the
  reply has to say so - the reporter's 2 top-face edges refused at 31 mm and then
  built 2/2 at 0.99x once R15 trimmed them to 19 mm, and nothing said it;
* §3.2 a group of mixed signs has no usable ratio: four R15s (2 convex, 2
  concave) answered "net 0.0000 - 0.00x";
* §3.3 the census the report had to write itself: planar / cylindrical by
  radius / toroidal / other, count AND area per bucket;
* §3.4 resolve_only must not be refused by on_anchor_miss='fail' - it builds
  nothing, so "skip" is the only honest policy.
"""

from __future__ import annotations

import pytest

from catia_mcp.results import ArgumentRejected


def _tools():
    from catia_mcp.tools.part_design import PartDesignTools

    return PartDesignTools(connection=None)


# ── §3.1: the refusal that is about the topology ────────────────────────


def test_an_updateobject_refusal_says_it_can_be_retried_later():
    hint = _tools()._retry_later_hint([
        ("Edge.30 (L31.0000|Sketch.1;2|Pad.1;1)",
         "(-2147352567, '发生意外。', (0, 'CATIAPart', '方法 UpdateObject 失败'"),
        ("Edge.31 (L31.0000|Sketch.1;1|Pad.1;1)", "method removed no material"),
    ])
    assert "NOT FINAL" in hint
    assert "Edge.30 (L31.0000|Sketch.1;2|Pad.1;1)" in hint, \
        "the fingerprint has to travel with the advice - Edge.N is renumbered"
    assert "Edge.31" not in hint, "a geometric refusal is not made better by waiting"
    assert "19.0000 mm" in hint and "0.99x" in hint, "the measurement it rests on"


def test_a_geometric_refusal_gets_no_retry_advice():
    assert _tools()._retry_later_hint(
        [("Edge.5", "the radius does not fit this edge")]) == ""


# ── §3.2: mixed signs have no ratio ────────────────────────────────────


def test_a_mixed_group_publishes_the_split_and_no_ratio():
    note = _tools()._volume_note(
        -0.0, 6566.8162,
        split=(2, 2, 3283.4081, 3283.4081), edges=4)
    assert "net removed 0.0000 mm3" in note
    assert "2 edge(s) removed 3283.4081" in note
    assert "2 edge(s) added 3283.4081" in note
    assert "no ratio" in note
    assert "0.00x" not in note, "a ratio on a net of mixed signs is the bug"


def test_a_one_sided_group_keeps_its_ratio():
    note = _tools()._volume_note(72.3699, 73.3938,
                                 split=(2, 0, 72.3699, 0.0), edges=2)
    assert "removed 72.3699 mm3" in note
    assert "0.99x" in note
    assert "no ratio" not in note


def test_a_near_zero_net_across_several_edges_is_called_out():
    """The batch path has no per-edge volumes, so the note must not be a ratio."""
    note = _tools()._volume_note(0.0, 6566.8162, split=None, edges=4)
    assert "0.00x" in note
    assert "MIXED SIGNS" in note
    assert "one edge per call" in note


# ── §3.3: the census ───────────────────────────────────────────────────


def test_the_census_groups_by_type_and_radius_with_areas():
    faces = [
        {"type": "PlanarFace", "area_mm2": 100.0},
        {"type": "CylindricalFace", "radius_mm": 17.0, "area_mm2": 376.763},
        {"type": "CylindricalFace", "radius_mm": 17.0, "area_mm2": 376.763},
        {"type": "CylindricalFace", "radius_mm": 3.0, "area_mm2": 47.124},
        {"type": "ToroidalFace", "radius_mm": 15.0, "area_mm2": 659.734},
        {"type": "CylindricalFace", "area_mm2": 1.0},
        {"type": "Face", "area_mm2": 2.0},
    ]
    census = _tools()._face_census(faces, raw_total=8)
    buckets = census["buckets"]
    assert buckets["planar"] == {"faces": 1, "area_mm2": 100.0}
    assert buckets["cylindrical r=17"] == {"faces": 2, "area_mm2": 753.526}
    assert buckets["cylindrical r=3"] == {"faces": 1, "area_mm2": 47.124}
    assert buckets["toroidal"] == {"faces": 1, "area_mm2": 659.734}
    assert buckets["cylindrical"]["faces"] == 1, \
        "a cylinder whose radius could not be read still counts"
    assert buckets["other Face"]["faces"] == 1
    assert census["count"] == 7
    # 100 + 2 x 376.763 + 47.124 + 659.734 + 1 + 2
    assert census["total_area_mm2"] == pytest.approx(1563.384, abs=1e-3)
    assert "MERGES tangent faces" in census["note"]


def test_an_unknown_grouping_refuses_and_names_the_one_that_exists():
    tools = _tools()
    with pytest.raises(ArgumentRejected) as caught:
        tools._list_faces(group_by="colour")
    assert "radius" in str(caught.value)


# ── §3.4: resolve_only is a parse, not a batch ─────────────────────────


def test_resolve_only_defaults_to_skip_so_matched_rows_survive():
    tools = _tools()
    seen: dict = {}

    def fake(radius, specs, anchors, tol, propagation, **rest):  # noqa: ANN001
        seen.update(rest)
        return "rows"

    tools._edges_by_anchor = fake  # type: ignore[assignment]
    tools._fillet({"radius": 3, "edge_anchors": [[0, 0, 0], [1, 1, 1]],
                   "resolve_only": True})
    assert seen["resolve_only"] is True
    assert seen["on_miss"] == "skip"


def test_a_building_call_still_refuses_on_a_miss_by_default():
    tools = _tools()
    seen: dict = {}

    def fake(radius, specs, anchors, tol, propagation, **rest):  # noqa: ANN001
        seen.update(rest)
        return "built"

    tools._edges_by_anchor = fake  # type: ignore[assignment]
    tools._fillet({"radius": 3, "edge_anchors": [[0, 0, 0]]})
    assert seen["on_miss"] == "fail"


def test_an_explicit_on_anchor_miss_wins_even_in_resolve_only():
    tools = _tools()
    seen: dict = {}

    def fake(radius, specs, anchors, tol, propagation, **rest):  # noqa: ANN001
        seen.update(rest)
        return "rows"

    tools._edges_by_anchor = fake  # type: ignore[assignment]
    tools._fillet({"radius": 3, "edge_anchors": [[0, 0, 0]],
                   "resolve_only": True, "on_anchor_miss": "fail"})
    assert seen["on_miss"] == "fail"


# ── §4: the rebuild warning leads the reply ────────────────────────────


def test_a_rebuild_that_breaks_instances_says_so_first():
    """The detail was already there; the report still never saw it.

    2026-12-02 §4: rebuilding a part its assembly used broke 2 instances, and the
    paragraph explaining it sat at the end of a long sentence. It now leads.
    """
    from catia_mcp.tools.document import DocumentTools

    lead = DocumentTools(None)._rebuild_warning_lead(
        {"total": 2, "unreadable": 0, "assemblies": [{"document": "ASM"}]})
    assert lead.startswith("WARNING")
    assert "2 instance(s)" in lead
    assert "catia_replace_component" in lead
    assert DocumentTools(None)._rebuild_warning_lead(None) == ""
    assert DocumentTools(None)._rebuild_warning_lead(
        {"total": 0, "unreadable": 0, "assemblies": []}) == ""
