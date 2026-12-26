"""0.3.174 - F-8's irregular layout and F-11's exact envelope.

Two claims, both measured on B30 2026-12-03, and both of them are things the
2026-12-02 report had listed as missing capabilities:

* F-8: `catia_user_pattern` places a HOLE on arbitrary points - the seed is kept,
  so N points give N+1 bores (three non-grid points around one D8.5 bore: four
  bores, 1702.3505 mm3 added, four r=4.25 faces, three tree elements).
* F-11: `catia_get_extreme_point` answers the exact extreme, which neither the
  mesh box nor GSD's AddNewExtremum can do. The route is a plane outside the solid
  plus its minimum distance, which equals (plane - extreme) exactly.

The fakes here are a solid that occupies one interval per axis, so the geometry
the tool reads is arithmetic the test can check by hand.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.results import ArgumentRejected, CodedError
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools


# --------------------------------------------------------------- the fake solid
class _Plane:
    """A datum plane whose offset can be written, like HybridShapePlaneOffset."""

    def __init__(self, axis: str) -> None:
        self.axis = axis
        self.Offset = SimpleNamespace(Value=0.0)


class _Factory:
    def __init__(self) -> None:
        self.planes: list[_Plane] = []

    def AddNewPlaneOffset(self, base, offset, reverse):  # noqa: N802, ARG002
        plane = _Plane(getattr(base, "axis", "?"))
        plane.Offset.Value = float(offset)
        self.planes.append(plane)
        return plane


class _BasePlane:
    def __init__(self, axis: str) -> None:
        self.axis = axis


class _Measurable:
    def __init__(self, plane: _Plane, intervals: dict[str, tuple[float, float]],
                 never_touch: bool = False):
        self.plane = plane
        self.intervals = intervals
        self.never_touch = never_touch

    def GetMinimumDistance(self, body) -> float:  # noqa: N802, ARG002
        low, high = self.intervals[self.plane.axis]
        where = float(self.plane.Offset.Value)
        distance = max(0.0, low - where, where - high)
        # A solver that never answers 0 is the only way to reach NO_MATERIAL: the
        # seed probes land on the near face by construction.
        return distance + 0.5 if self.never_touch else distance


class _Spa:
    def __init__(self, intervals: dict[str, tuple[float, float]],
                 never_touch: bool = False):
        self.intervals = intervals
        self.never_touch = never_touch

    def GetMeasurable(self, reference):  # noqa: N802
        return _Measurable(reference, self.intervals, self.never_touch)


class _Body:
    def __init__(self, shapes: int = 1) -> None:
        self.Shapes = SimpleNamespace(Count=shapes)
        self.Name = "零件几何体"


class _Part:
    def __init__(self, intervals: dict[str, tuple[float, float]],
                 shapes: int = 1, never_touch: bool = False) -> None:
        self.intervals = intervals
        self._body = _Body(shapes)
        self.HybridShapeFactory = _Factory()
        self.OriginElements = SimpleNamespace(PlaneYZ=_BasePlane("x"),
                                              PlaneZX=_BasePlane("y"),
                                              PlaneXY=_BasePlane("z"))
        self.Parent = SimpleNamespace(
            GetWorkbench=lambda name: _Spa(intervals, never_touch))
        self.Name = "Fake.CATPart"
        self.updated = 0

    @property
    def MainBody(self):  # noqa: N802 - CATIA spelling
        return self._body

    def CreateReferenceFromObject(self, obj):  # noqa: N802
        return obj

    def UpdateObject(self, obj) -> None:  # noqa: N802, ARG002
        self.updated += 1


class _Conn:
    def __init__(self, part: _Part) -> None:
        self.part = part
        self.app = None

    def ensure_connected(self) -> None:
        return None

    def get_active_part(self) -> _Part:
        return self.part


def _tools(part: _Part) -> MeasurementTools:
    return MeasurementTools(_Conn(part))


def _payload(raw) -> dict:
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if isinstance(parsed, dict) and "ok" in parsed and isinstance(parsed.get("data"), dict):
        return parsed["data"]
    return parsed


BOX = {"x": (0.0, 40.0), "y": (0.0, 30.0), "z": (0.0, 20.0)}


# ----------------------------------------------------------------- F-11: the tool
def test_a_box_comes_back_exact_on_every_side():
    answer = _payload(_tools(_Part(BOX)).execute("catia_get_extreme_point",
                                                 {"axis": "all"}))
    assert answer["box"]["min"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert answer["box"]["max"] == {"x": 40.0, "y": 30.0, "z": 20.0}
    assert answer["box"]["dimensions"] == {"length_x": 40.0, "length_y": 30.0,
                                           "length_z": 20.0}
    assert answer["proved"] is True
    assert answer["method"] == "plane_gap_subtraction"


def test_the_answer_is_the_solid_and_not_the_mesh():
    """The mesh route cannot reach 26.457513 on a rotated ellipse; this can."""
    exact_x = 26.457513110645905
    part = _Part({"x": (-exact_x, exact_x), "y": (-17.320508, 17.320508),
                  "z": (0.0, 20.0)})
    answer = _payload(_tools(part).execute("catia_get_extreme_point",
                                           {"axis": "+x"}))
    assert answer["extremes"][0]["extreme_mm"] == pytest.approx(26.457513,
                                                               abs=1e-6)
    assert answer["extremes"][0]["bracket_mm"] == 0.0
    assert answer["extremes"][0]["probes"] > 1


def test_one_plane_is_created_and_reused_not_one_per_probe():
    part = _Part(BOX)
    _tools(part).execute("catia_get_extreme_point", {"axis": "all"})
    # Six axes, one plane each - not one per probe.
    assert len(part.HybridShapeFactory.planes) == 6
    assert part.updated > 20


def test_each_axis_uses_the_datum_plane_whose_normal_matches():
    part = _Part(BOX)
    _tools(part).execute("catia_get_extreme_point", {"axis": "all"})
    used = [(plane.axis) for plane in part.HybridShapeFactory.planes]
    assert used == ["x", "x", "y", "y", "z", "z"]


def test_a_body_far_from_the_origin_is_still_found():
    """No scanning: gap(0) is the distance to the near face, so +-gap(0) lands on it.

    An earlier version doubled outward from the datum and stepped over this body:
    samples at 512 then 1024 walked straight past x 500..540.
    """
    part = _Part({"x": (500.0, 540.0), "y": (-30.0, 0.0), "z": (1000.0, 1010.0)})
    answer = _payload(_tools(part).execute("catia_get_extreme_point",
                                           {"axis": "all"}))
    assert answer["box"]["max"] == {"x": 540.0, "y": 0.0, "z": 1010.0}
    assert answer["box"]["min"] == {"x": 500.0, "y": -30.0, "z": 1000.0}


def test_an_empty_body_is_refused_before_any_plane_is_made():
    part = _Part(BOX, shapes=0)
    with pytest.raises(Exception) as caught:
        _tools(part).execute("catia_get_extreme_point", {"axis": "+z"})
    assert "solid" in str(caught.value).lower()
    assert part.HybridShapeFactory.planes == []


def test_a_solver_that_never_answers_zero_is_refused_with_the_numbers():
    part = _Part(BOX, never_touch=True)
    with pytest.raises(CodedError) as caught:
        _tools(part).execute("catia_get_extreme_point", {"axis": "+z"})
    assert caught.value.code == "NO_MATERIAL"
    assert "Nothing was changed" in str(caught.value)


@pytest.mark.parametrize("axis", ["q", "+w", "z", "alll", "x+"])
def test_an_unknown_axis_lists_the_ones_that_exist(axis):
    with pytest.raises(ArgumentRejected) as caught:
        _tools(_Part(BOX)).execute("catia_get_extreme_point", {"axis": axis})
    assert "+x, -x, +y, -y, +z, -z, all" in str(caught.value)


@pytest.mark.parametrize("tolerance", [0, -1, 5, 1.5])
def test_a_tolerance_wider_than_a_measurement_is_refused(tolerance):
    with pytest.raises(ArgumentRejected) as caught:
        _tools(_Part(BOX)).execute("catia_get_extreme_point",
                                   {"axis": "+z", "tolerance_mm": tolerance})
    assert "tolerance_mm" in str(caught.value)


def test_the_reply_says_the_two_probes_are_the_proof():
    answer = _payload(_tools(_Part(BOX)).execute("catia_get_extreme_point",
                                                 {"axis": "+z"}))
    row = answer["extremes"][0]
    assert len(row["readings"]) == 2
    assert row["readings"][0]["plane_mm"] != row["readings"][1]["plane_mm"]
    for reading in row["readings"]:
        assert reading["plane_mm"] - reading["gap_mm"] == pytest.approx(20.0,
                                                                       abs=1e-9)


def test_the_description_no_longer_claims_there_is_no_exact_route():
    text = [tool for tool in MeasurementTools(None).get_tool_definitions()
            if tool["name"] == "catia_get_bounding_box"][0]["description"]
    assert "THE EXACT BOX IS A DIFFERENT TOOL" in text
    assert "catia_get_extreme_point" in text
    # The old sentence said 'exact' could not be had at all; it is now scoped to
    # this tool's own method list rather than the whole API.
    assert "So 'exact' is not a method this API can be given" in text


def test_the_extreme_description_names_the_numbers_it_was_measured_with():
    text = [tool for tool in MeasurementTools(None).get_tool_definitions()
            if tool["name"] == "catia_get_extreme_point"][0]["description"]
    assert "26.457513" in text and "26.4111" in text
    assert "0.001465" in text          # what bisection got wrong
    assert "SUBTRACTION" in text


# -------------------------------------------------------------------- F-8: text
def test_the_user_pattern_description_states_the_seed_arithmetic():
    text = [tool for tool in PartDesignTools(None).get_tool_definitions()
            if tool["name"] == "catia_user_pattern"][0]["description"]
    assert "N points give N+1" in text
    assert "1702.3505" in text
    assert "300 mm" in text          # the control that proved the seed survives


def test_the_hole_description_points_at_user_pattern_for_irregular_layouts():
    text = [tool for tool in PartDesignTools(None).get_tool_definitions()
            if tool["name"] == "catia_hole"][0]["description"]
    assert "catia_user_pattern" in text
    assert "N points give N+1" in text


def test_the_rect_pattern_description_names_both_routes():
    text = [tool for tool in PartDesignTools(None).get_tool_definitions()
            if tool["name"] == "catia_rect_pattern"][0]["description"]
    assert "A LAYOUT THAT IS NOT A GRID IS catia_user_pattern" in text
