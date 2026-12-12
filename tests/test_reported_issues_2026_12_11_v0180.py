"""The 2026-12-11 report (0.3.179 acceptance, ten items) - what was changed.

Each test names the measurement it stands on. The CATIA-side numbers live in
scripts/b30_v0535_pad_limit_mode_verify.py (pad limit modes, 9/9) and
scripts/b30_v0534..0536 (up_to_surface, pattern list); these are the parts that
can be proved without a document.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.part_design import PartDesignTools
from catia_mcp.tools.sketcher import SketcherTools


def _schema(name: str) -> dict:
    tools = PartDesignTools(connection=None)
    return [entry for entry in tools.get_tool_definitions()
            if entry["name"] == name][0]["inputSchema"]


# ── Q1: the pad stops on a face instead of at a length ──────────────────────


def test_through_all_is_now_a_mode_not_a_refusal() -> None:
    properties = _schema("catia_pad")["properties"]
    text = properties["through_all"]["description"]
    assert "limit_mode='up_to_next'" in text
    # The 0.3.179 refusal is gone; what replaces it is a mode plus its limit.
    assert "REFUSED" not in text
    assert "THROUGH_ALL_NO_MATERIAL" in text
    # The measurement that decides it, with the two volumes that separate the
    # modes: the trimmed prism against going through.
    assert "2021.0331" in text and "5978.9669" in text


def test_limit_mode_lists_three_modes_and_says_which_are_missing() -> None:
    mode = _schema("catia_pad")["properties"]["limit_mode"]
    assert mode["enum"] == ["blind", "up_to_next", "up_to_plane"]
    text = mode["description"]
    for word in ("up_to_last", "up_thru_next", "up_to_surface"):
        assert word in text, word
    assert "2021.0331" in text


def test_pad_extents_accepts_a_mode_without_a_height() -> None:
    assert PartDesignTools._pad_extents({"through_all": True}) == (
        False, 0.0, 0.0, None, "normal", False)
    assert PartDesignTools._pad_extents(
        {"limit_mode": "up_to_next", "direction": "reverse"})[4] == "reverse"
    assert PartDesignTools._pad_extents(
        {"limit_mode": "up_to_plane", "limit_plane": "xy"})[3] is None


@pytest.mark.parametrize("args, code", [
    ({"limit_mode": "up_to_next", "height": 5.0}, "BAD_ARGUMENT"),
    ({"limit_mode": "up_to_next", "limit1": 2.0}, "BAD_ARGUMENT"),
    ({"limit_mode": "up_to_next", "symmetric": True}, "BAD_ARGUMENT"),
    ({"limit_mode": "up_to_plane"}, "BAD_ARGUMENT"),
    ({"limit_mode": "up_to_last"}, "BAD_ARGUMENT"),
    ({"through_all": True, "limit_mode": "up_to_plane",
      "limit_plane": "xy"}, "BAD_ARGUMENT"),
])
def test_pad_extents_refuses_two_answers_to_one_question(args, code) -> None:
    with pytest.raises(ArgumentRejected) as caught:
        PartDesignTools._pad_extents(args)
    assert caught.value.code == code


def test_an_unknown_mode_names_the_measured_alternatives() -> None:
    with pytest.raises(ArgumentRejected) as caught:
        PartDesignTools._pad_extents({"limit_mode": "up_to_last"})
    data = caught.value.data
    assert data["modes"] == ["blind", "up_to_next", "up_to_plane"]
    # Each unavailable mode carries the number that ruled it out.
    assert "2021.0331" in data["not_available"]["up_to_last"]
    assert "up_to_surface" in data["not_available"]


def test_the_up_to_note_reports_the_distance_it_could_and_did_travel() -> None:
    tools = PartDesignTools(connection=SimpleNamespace(sketch_outlines={}))
    up_to = {"mode": "up_to_next", "distance": 60.0,
             "measurement": {"axis": "x", "plane_mm": 40.0, "low_mm": -20.0,
                             "high_mm": 20.0, "far_coord_for_side": -20.0},
             "direction": "reverse"}
    text = tools._up_to_note(SimpleNamespace(Name="草图.1"), up_to, 2021.0331)
    assert "60.000000" in text and "first face" in text
    assert "5978.9669" in text          # what going through would have added
    assert "up-to-last" in text


# ── Q4: a face's kind when Face.Type answers plain "Face" ───────────────────


@pytest.mark.parametrize("entry, kind, evidence", [
    ({"type": "PlanarFace"}, "planar", "Face.Type"),
    ({"type": "CylindricalFace", "radius_mm": 20.0}, "cylindrical",
     "Face.Type"),
    ({"type": "Face", "angle_deg": 360.0}, "conical", "Measurable.Angle"),
    ({"type": "Face", "radius_mm": 20.0}, "spherical", "Measurable.Radius"),
    ({"type": "Face"}, "toroidal",
     "Face.Type=Face, neither Radius nor Angle reads"),
])
def test_face_kind_comes_from_what_the_measurable_answers(entry, kind,
                                                          evidence) -> None:
    assert PartDesignTools._face_kind(entry) == (kind, evidence)


def test_the_census_no_longer_has_an_other_bucket() -> None:
    census = PartDesignTools._face_census([
        {"type": "PlanarFace", "area_mm2": 10.0},
        {"type": "CylindricalFace", "radius_mm": 5.0, "area_mm2": 20.0},
        {"type": "Face", "angle_deg": 360.0, "area_mm2": 30.0},
        {"type": "Face", "radius_mm": 3.0, "area_mm2": 40.0},
        {"type": "Face", "area_mm2": 50.0},
    ])
    buckets = census["buckets"]
    assert set(buckets) == {"planar", "cylindrical r=5", "conical", "spherical",
                            "toroidal"}
    assert not any(key.startswith("other") for key in buckets)
    assert buckets["conical"]["faces"] == 1
    assert buckets["conical"]["inferred"] is True
    assert buckets["planar"]["inferred"] is False
    assert "kind_note" in census and "2026-12-11" in census["kind_note"]


# ── Q3: geometric selectors for faces_to_remove ────────────────────────────


def test_a_cylinder_selector_matches_by_radius_with_a_scaled_tolerance() -> None:
    hit = {"kind": "cylindrical", "radius_mm": 113.85}
    assert PartDesignTools._selector_hits({"type": "cylinder",
                                           "radius": 113.85}, hit)
    # 0.5 % of 113.85 is 0.569 - inside; 1.0 mm is outside.
    assert PartDesignTools._selector_hits(
        {"type": "cylinder", "radius": 113.4}, hit)
    assert not PartDesignTools._selector_hits(
        {"type": "cylinder", "radius": 114.9}, hit)
    # An explicit tolerance wins over the default.
    assert PartDesignTools._selector_hits(
        {"type": "cylinder", "radius": 114.9, "radius_tolerance": 2.0}, hit)


def test_a_plane_selector_compares_the_line_not_the_arrow() -> None:
    facts = {"kind": "planar", "normal": [0.0, 1.0, 0.0], "centroid": [3.0, 5.35, 7.0]}
    assert PartDesignTools._selector_hits({"type": "plane",
                                           "normal": [0, 1, 0]}, facts)
    # The sign is not guaranteed outward, so -y is the same face.
    assert PartDesignTools._selector_hits({"type": "plane",
                                           "normal": [0, -1, 0]}, facts)
    assert not PartDesignTools._selector_hits({"type": "plane",
                                               "normal": [1, 0, 0]}, facts)
    assert PartDesignTools._selector_hits(
        {"type": "plane", "axis": "y", "offset": 5.35}, facts)
    assert not PartDesignTools._selector_hits(
        {"type": "plane", "axis": "y", "offset": 9.0}, facts)


def test_a_selector_with_an_offset_needs_an_axis() -> None:
    with pytest.raises(ArgumentRejected):
        PartDesignTools._selector_hits({"type": "plane", "offset": 5.0},
                                       {"kind": "planar", "centroid": [0, 0, 0]})


class _Meas:
    def __init__(self, radius, angle):
        self._radius, self._angle = radius, angle

    @property
    def Radius(self):
        if self._radius is None:
            raise AttributeError("no Radius")
        return self._radius

    @property
    def Angle(self):
        if self._angle is None:
            raise AttributeError("no Angle")
        return self._angle


class _Cell:
    def __init__(self, type_name, radius=None, angle=None):
        self.Type = type_name
        self.Reference = object()
        self._meas = _Meas(radius, angle)


class _Spa:
    def GetMeasurable(self, reference):
        for cell in _CELLS:
            if cell.Reference is reference:
                return cell._meas
        raise AttributeError("unknown reference")


_CELLS = [
    _Cell("PlanarFace"),
    _Cell("CylindricalFace", radius=113.85, angle=None),
    _Cell("CylindricalFace", radius=40.0, angle=None),
    _Cell("Face", radius=None, angle=360.0),
]


def test_a_selector_resolves_zero_one_and_many_matches() -> None:
    tools = PartDesignTools(connection=None)
    names, report = tools._select_faces(
        _Spa(), _CELLS, [{"type": "cylinder", "radius": 113.85}])
    assert names == ["Face.2"]
    assert report[0]["matched"] == 1 and report[0]["by"] == "geometry"

    # The cone can only be found through Angle - Face.Type says "Face".
    assert tools._select_faces(
        _Spa(), _CELLS, [{"type": "cone"}])[0] == ["Face.4"]

    with pytest.raises(ArgumentRejected) as caught:
        tools._select_faces(_Spa(), _CELLS,
                            [{"type": "cylinder", "radius": 500.0}])
    assert caught.value.code == "SELECTOR_NO_MATCH"
    assert "4 face(s)" in str(caught.value)


def test_an_ambiguity_is_refused_unless_match_all_is_asked() -> None:
    tools = PartDesignTools(connection=None)
    with pytest.raises(ArgumentRejected) as caught:
        tools._select_faces(_Spa(), _CELLS, [{"type": "cylindrical"}])
    assert caught.value.code == "SELECTOR_AMBIGUOUS"
    assert caught.value.data["matches"] == ["Face.2", "Face.3"]

    names, report = tools._select_faces(
        _Spa(), _CELLS, [{"type": "cylindrical", "match": "all"}])
    assert names == ["Face.2", "Face.3"]
    assert report[0]["matched"] == 2


def test_a_plain_name_still_passes_through_untouched() -> None:
    tools = PartDesignTools(connection=None)
    names, report = tools._select_faces(_Spa(), _CELLS, ["Face.1", "Face.4"])
    assert names == ["Face.1", "Face.4"]
    assert report == []


def test_the_shell_schema_documents_the_selector_and_its_refusals() -> None:
    text = _schema("catia_shell")["properties"]["faces_to_remove"]["description"]
    assert "geometric selector" in text.lower()
    assert "match" in text and "REFUSED" in text
    assert "113.85" in text


# ── Q5: an arc's direction is only refused when the caller stated one ──────


def _plan(segment: dict) -> list[dict]:
    sketcher = SketcherTools(connection=None)
    return [sketcher._plan_segment(1, segment)]


def test_an_arc_without_direction_is_never_refused_for_one() -> None:
    # centre + ends only, and here the short way round is CLOCKWISE - the shape
    # the report's SEG tables produce. 0.3.179 refused it for a direction the
    # caller never wrote ("5 of 18 segment(s) ask for an arc ... Nothing was
    # drawn"); the default is ccw, so the flag fires but nothing is refused.
    plan = _plan({"type": "arc", "center": [0, 0], "radius": 10,
                  "p1": [10, 0], "p2": [0, -10]})
    assert plan[0]["chosen_ccw"] is False
    assert plan[0]["reversed_direction"] is True
    assert plan[0]["direction_given"] is False
    assert SketcherTools._reversed_arcs(plan) == []


def test_a_stated_direction_that_cannot_be_drawn_is_refused() -> None:
    # (10,0) -> (0,-10) the short way is CLOCKWISE, so direction='ccw' asks for
    # the 270 degree arc and would be drawn reversed.
    plan = _plan({"type": "arc", "center": [0, 0], "radius": 10,
                  "p1": [10, 0], "p2": [0, -10], "direction": "ccw"})
    assert plan[0]["reversed_direction"] is True
    assert plan[0]["direction_given"] is True
    assert [index for index, _ in SketcherTools._reversed_arcs(plan)] == [1]

    # The same geometry with no direction is fine.
    plan = _plan({"type": "arc", "center": [0, 0], "radius": 10,
                  "p1": [10, 0], "p2": [0, -10]})
    assert SketcherTools._reversed_arcs(plan) == []


def test_major_true_keeps_a_stated_direction() -> None:
    plan = _plan({"type": "arc", "center": [0, 0], "radius": 10,
                  "p1": [10, 0], "p2": [0, -10], "direction": "ccw",
                  "major": True})
    assert plan[0]["sweep_deg"] == 270.0
    assert SketcherTools._reversed_arcs(plan) == []


# ── Q6: several seeds in one call ─────────────────────────────────────────


def test_circ_pattern_accepts_a_list_and_says_it_is_one_node_each() -> None:
    schema = _schema("catia_circ_pattern")["properties"]
    assert schema["feature_names"]["type"] == "array"
    text = schema["feature_names"]["description"]
    assert "ONE NODE PER NAME" in text
    assert "not be converted to a COM object" in text


def test_circ_pattern_refuses_a_non_list() -> None:
    tools = PartDesignTools(connection=None)
    with pytest.raises(ArgumentRejected):
        tools._circ_pattern_many({"feature_names": "凸台.1", "count": 4})


# ── Q8: close the sketch and delete it, in one call ───────────────────────


def test_delete_feature_has_close_first() -> None:
    properties = _schema("catia_delete_feature")["properties"]
    assert properties["close_first"]["type"] == "boolean"
    assert "SKETCH_IS_OPEN" in properties["close_first"]["description"]


# ── Q7: the vertex route's dead end ───────────────────────────────────────


def test_a_curved_solid_falls_back_to_the_mesh_instead_of_refusing() -> None:
    import inspect

    from catia_mcp.tools import measurement as measurement_module

    source = inspect.getsource(measurement_module.MeasurementTools._part_bbox_of_body)
    # The refusal is gone; the fallback says which route answered.
    assert ('code="UNSUPPORTED_CAPABILITY"'
            not in source.split("corners, triangles")[0])
    assert "found no vertex at all" in source


def test_extreme_point_keeps_the_axes_that_answered() -> None:
    """0.3.180's contract, and 0.3.183 did not relax it.

    Three things are pinned: one failing axis is recorded rather than aborting
    the call, "all" still says which ones could not be read, and a box is built
    only when every side answered. The variable that holds the missing axes is
    now ``still_unavailable`` (0.3.183 retries those axes with the near-field
    walk), so the third assertion follows the name rather than the old string.
    """
    import inspect

    from catia_mcp.tools import measurement as measurement_module

    source = inspect.getsource(measurement_module.MeasurementTools._extreme_point)
    assert "unavailable.append" in source
    assert "None of the six axes" in source
    # A box is only built when every side answered - after the near-field retry,
    # which is why the check names the post-retry list.
    assert "and not still_unavailable" in source
