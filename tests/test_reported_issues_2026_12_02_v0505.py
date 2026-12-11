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

from catia_mcp.results import ArgumentRejected, CodedError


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
        # 0.3.180: a "Face" that answers Angle is conical, one that answers
        # Radius is spherical, and one that answers neither is the torus a fillet
        # leaves - there is no "other" bucket left to put it in.
        {"type": "Face", "angle_deg": 90.0, "area_mm2": 2.0},
    ]
    census = _tools()._face_census(faces, raw_total=8)
    buckets = census["buckets"]
    assert buckets["planar"] == {"faces": 1, "area_mm2": 100.0,
                                 "evidence": "Face.Type", "inferred": False}
    assert buckets["cylindrical r=17"] == {"faces": 2, "area_mm2": 753.526,
                                           "evidence": "Face.Type",
                                           "inferred": False}
    assert buckets["cylindrical r=3"] == {"faces": 1, "area_mm2": 47.124,
                                          "evidence": "Face.Type",
                                          "inferred": False}
    assert buckets["toroidal"] == {"faces": 1, "area_mm2": 659.734,
                                   "evidence": "Face.Type", "inferred": False}
    assert buckets["cylindrical"]["faces"] == 1, \
        "a cylinder whose radius could not be read still counts"
    assert buckets["conical"] == {"faces": 1, "area_mm2": 2.0,
                                  "evidence": "Measurable.Angle",
                                  "inferred": True}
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


def test_a_mixed_group_names_each_edge_and_which_way_it_went():
    """§3.2 bullet 1: the counts are not enough - WHICH edge added?

    The per-edge readings are taken on the sequential path and used to be
    discarded. Two convex R15s and two concave ones read as "net 0.0000, 0.00x";
    naming them is what turns that number into a diagnosis.
    """
    note = _tools()._volume_note(
        -0.0, 6566.8162, split=(2, 2, 3283.4081, 3283.4081), edges=4,
        per_edge=[("Edge.15 (L28.0000|Pocket.1;2|Sketch.2;4)", 3283.4081, 3283.4091),
                  ("Edge.16 (L28.0000|Pocket.1;2|Sketch.2;2)", 3283.4081, 3283.4091),
                  ("Edge.17 (L28.0000|Pocket.1;1|Sketch.1;2)", -3283.4081, 3283.4091),
                  ("Edge.18 (L28.0000|Pocket.1;1|Sketch.1;4)", -3283.4081, 3283.4091)])

    assert "per edge:" in note
    assert "Edge.15 removed 3283.4081 (1.00x)" in note
    assert "Edge.17 added 3283.4081 (1.00x)" in note
    assert "no ratio" in note
    assert "0.00x" not in note


def test_a_one_sided_group_does_not_list_edges():
    """Thirty edges at 1.00x do not need thirty clauses: the ratio is the answer."""
    note = _tools()._volume_note(
        72.3699, 73.3938, split=(2, 0, 72.3699, 0.0), edges=2,
        per_edge=[("Edge.31 (L19.0000|Sketch.1;2|Pad.1;1)", 36.6969, 36.6969)])
    assert "per edge:" not in note


def test_a_partial_batch_puts_the_retry_advice_in_the_error_it_raises():
    """The sentence has to reach the CALLER, not just exist in a helper.

    `_retry_later_hint` is unit-tested on its own; what the report hit is the
    raised message, so this drives the whole path: 4 edges, 2 build, 2 fail on
    UpdateObject, and the CodedError has to carry the advice AND the fingerprints
    (Edge.N is renumbered by the next feature).
    """
    class _Feature:
        def __init__(self, ref):            # noqa: ANN001 - test double
            self.ref = ref

    class _Part:
        def Update(self) -> None:
            raise RuntimeError("(-2147352567, '发生意外。', (0, 'CATIAPart', "
                               "'方法 Update 失败', 0, None))")

        def UpdateObject(self, feature) -> None:   # noqa: ANN001 - test double
            if feature.ref.startswith("bad"):
                raise RuntimeError("(-2147352567, '发生意外。', (0, 'CATIAPart', "
                                   "'方法 UpdateObject 失败', 0, None))")

    tools = _tools()
    tools._solid_volume_mm3 = lambda part, body=None: 1000.0   # type: ignore[assignment]
    tools._remove_created = lambda features: None              # type: ignore[assignment]

    names = ["Edge.30 (L31.0000|Sketch.1;2|Pad.1;1)",
             "Edge.31 (L31.0000|Sketch.1;1|Pad.1;1)",
             "Edge.32 (L31.0000|Sketch.1;2|Pad.1;2)",
             "Edge.33 (L31.0000|Sketch.1;1|Pad.1;2)"]
    refs = ["ok0", "ok1", "bad2", "bad3"]

    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            3.0, names, refs, add=lambda ref: _Feature(ref), part=_Part(),
            body=object(), estimates=[36.6969] * 4)

    message = str(caught.value)
    assert caught.value.code == "PARTIAL_EDGES_FAILED"
    assert caught.value.modified is True
    assert "NOT FINAL" in message
    assert "Edge.32 (L31.0000|Sketch.1;2|Pad.1;2)" in message, \
        "the fingerprint has to be in the raised message"
    assert "Edge.30" not in message.split("NOT FINAL")[1], \
        "only the edges that failed on UpdateObject get the advice"
    assert caught.value.data["rejected"] == [names[2], names[3]]


def test_one_built_edge_is_not_measured_against_three_edges_allowance():
    """Measured 2026-12-02 on B30: 2 convex rim edges refused, 1 concave built.

    The reply compared that one edge's 203.8717 mm3 with the SUM of the three
    requested edges' 611.6152 and answered 0.33x - a wrong number, and then
    blamed "mixed signs" for a group in which only one edge had a sign at all.
    """
    class _Feature:
        def __init__(self, ref):            # noqa: ANN001 - test double
            self.ref = ref

    class _Part:
        def Update(self) -> None:
            raise RuntimeError("方法 Update 失败")

        def UpdateObject(self, feature) -> None:   # noqa: ANN001 - test double
            if feature.ref.startswith("bad"):
                raise RuntimeError("方法 UpdateObject 失败")

    tools = _tools()
    # one read before the batch, then per edge: before/before/before, and
    # one AFTER only for the edge that built
    volumes = [1000.0, 1000.0, 796.1283, 796.1283, 796.1283]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]
    tools._remove_created = lambda features: None                     # type: ignore[assignment]

    names = ["Edge.13 (L38.0000|Pocket.1;2|Sketch.2;3)",
             "Edge.22 (L38.0000|Sketch.2;1|Pad.1;1)",
             "Edge.24 (L38.0000|Sketch.2;3|Pad.1;1)"]
    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            5.0, names, ["ok0", "bad1", "bad2"], add=lambda ref: _Feature(ref),
            part=_Part(), body=object(), estimates=[203.8717] * 3)

    message = str(caught.value)
    assert "account for 203.8717" in message, "the built edge's own allowance"
    assert "1.00x" in message
    assert "0.33x" not in message
    assert "MIXED SIGNS" not in message, "one sign is not mixed signs"
    assert message.index("[volume:") < message.index("Rejected:"), \
        "the number comes before the prose about what failed"
    assert "for.. NOT FINAL" not in message, "one period, not two"


def test_the_fallback_path_lists_both_signs_edge_by_edge():
    """Where the per-edge readings exist, they are printed - wiring included.

    The batch rebuild fails, the retry builds one convex edge and one concave
    one, and the third refuses. The reply has to name which built edge removed
    and which added; the counts alone do not say.
    """
    class _Feature:
        def __init__(self, ref):            # noqa: ANN001 - test double
            self.ref = ref

    class _Part:
        def Update(self) -> None:
            raise RuntimeError("方法 Update 失败")

        def UpdateObject(self, feature) -> None:   # noqa: ANN001 - test double
            if feature.ref.startswith("bad"):
                raise RuntimeError("方法 UpdateObject 失败")

    tools = _tools()
    volumes = [1000.0, 1000.0, 900.0, 900.0, 940.0, 940.0]
    tools._solid_volume_mm3 = lambda part, body=None: volumes.pop(0)  # type: ignore[assignment]
    tools._remove_created = lambda features: None                     # type: ignore[assignment]

    names = ["Edge.1 (L38.0000|Sketch.1;3|Pad.1;2)",
             "Edge.6 (L38.0000|Pocket.1;2|Sketch.2;1)",
             "Edge.9 (L38.0000|Sketch.2;2|Pad.1;1)"]
    with pytest.raises(CodedError) as caught:
        tools._apply_fillets(
            5.0, names, ["ok0", "ok1", "bad2"], add=lambda ref: _Feature(ref),
            part=_Part(), body=object(), estimates=[90.0, 45.0, 30.0])

    message = str(caught.value)
    assert "per edge:" in message
    assert "Edge.1 removed 100.0000 (1.11x)" in message
    assert "Edge.6 added 40.0000 (0.89x)" in message
    assert "no ratio" in message
