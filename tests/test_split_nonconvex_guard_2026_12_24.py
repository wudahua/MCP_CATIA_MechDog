"""0.3.204: A1 runtime facts on catia_gsd_split and the non-convex cutter warning.

The 2026-12-23 report (GSD surface split anomalies) left one functional item
open after 0.3.203: the tool description explained the non-convex outline limit,
but the runtime reply never measured the result and never named the profile.
Measured on B30 2026-12-24 with a 100x100 planar base and a closed 7-point
notched spline extruded 20/20:

    reverse=false -> 6689.4983 mm2, 1 face, 5 boundary edges, and the warning
                     "extrusion of the CLOSED NON-CONVEX profile 'NotchCurve'"
    convex control -> 706.8430 mm2, 1 face, 1 boundary edge, warnings = []
"""
from __future__ import annotations

import types

import pytest


# ── the pure through-point convexity test ─────────────────────────────────


def test_closed_points_convex_separates_a_notch_from_a_convex_loop():
    from catia_mcp.tools.gsd import GSDTools

    convex = [[10, 10, 0], [50, 10, 0], [50, 50, 0], [10, 50, 0]]
    assert GSDTools._closed_points_convex(convex) is True

    notched = [[10, 10, 0], [25, 10, 0], [40, 25, 0], [55, 10, 0],
               [70, 10, 0], [70, 50, 0], [10, 50, 0]]
    assert GSDTools._closed_points_convex(notched) is False

    # Same loop rotated out of the XY plane: the test uses Newell's normal, so
    # it is not tied to a datum plane.
    tilted = [[x, z, -y] for x, y, z in notched]
    assert GSDTools._closed_points_convex(tilted) is False

    # Too few, named, collinear or degenerate: unknown, never a guess.
    assert GSDTools._closed_points_convex([[0, 0, 0], [1, 0, 0]]) is None
    assert GSDTools._closed_points_convex(["点.1", "点.2", "点.3"]) is None
    assert GSDTools._closed_points_convex(
        [[0, 0, 0], [1, 0, 0], [2, 0, 0], [3, 0, 0]]) is None


# ── record + split decoration through the real dispatch ────────────────────


class _SplitShape:
    def __init__(self) -> None:
        self.Name = "SplitN"


class _Factory:
    def AddNewHybridSplit(self, element, cutter, orientation):
        return _SplitShape()


def _split_tools(record=None, facts=(6689.4983, 1, 5)):
    from catia_mcp.tools.gsd import GSDTools

    conn = types.SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_part=lambda: types.SimpleNamespace(),
        active_document=types.SimpleNamespace(Name="PROBE204"),
        refresh_display=lambda: None,
        hso=None,
    )
    if record is not None:
        conn.gsd_shape_notes = {"PROBE204::CutSurf": record}
    tools = GSDTools(connection=None)
    tools.conn = conn
    tools._factory = lambda: _Factory()                      # type: ignore[method-assign]
    tools._ref = lambda name: ("ref", name)                 # type: ignore[method-assign]
    tools._cutter_gap = lambda elem, cutter: 0.0            # type: ignore[method-assign]
    tools._split_result_facts = lambda shape: facts         # type: ignore[method-assign]

    def finish(shape, name, message):
        return {
            "ok": True, "code": "OK", "tool": "catia_gsd_split",
            "message": message + f" Element: '{name}' in geometrical set 'GSD_Set'",
            "data": {"element": name, "geometrical_set": "GSD_Set"},
            "warnings": [],
        }

    tools._finish = finish                                  # type: ignore[method-assign]
    return tools


_EXTRUDE_RECORD = {
    "kind": "extrude",
    "profile": "NotchCurve",
    "profile_closed": True,
    "profile_convex": False,
    "direction": [0.0, 0.0, 1.0],
    "limit1": 20.0,
    "limit2": 20.0,
}


def test_nonconvex_cutter_warns_and_reports_measured_result_facts():
    tools = _split_tools(_EXTRUDE_RECORD)
    reply = tools.execute("catia_gsd_split",
                          {"element": "BaseSurf", "cutter": "CutSurf",
                           "reverse": False, "name": "SplitN"})
    assert reply["ok"] is True
    assert reply["data"]["area_mm2"] == 6689.4983
    assert reply["data"]["faces"] == 1
    assert reply["data"]["edges"] == 5
    assert reply["data"]["nonconvex_cutter"] is True
    assert reply["data"]["cutter_profile"] == {
        "profile": "NotchCurve", "closed": True, "convex": False}
    assert "area 6689.4983 mm2, 1 face(s), 5 boundary edge(s)" in reply["message"]
    assert "CLOSED NON-CONVEX profile 'NotchCurve'" in reply["message"]
    assert "catia_gsd_thick_surface" in reply["message"]
    assert "catia_pad -> catia_boolean(remove)" in reply["message"]
    assert len(reply["warnings"]) == 1
    assert "NON-CONVEX" in reply["warnings"][0]


def test_convex_cutter_gets_facts_but_no_warning():
    record = dict(_EXTRUDE_RECORD, profile="ConvexCurve", profile_convex=True)
    tools = _split_tools(record, facts=(706.8430, 1, 1))
    reply = tools.execute("catia_gsd_split",
                          {"element": "BaseSurf", "cutter": "CutSurf",
                           "reverse": True, "name": "SplitC"})
    assert reply["data"]["area_mm2"] == 706.843
    assert reply["data"]["nonconvex_cutter"] is False
    assert reply["warnings"] == []
    assert "WARNING" not in reply["message"]
    assert "Result: area 706.8430 mm2, 1 face(s), 1 boundary edge(s)." in reply["message"]


def test_unknown_cutter_record_reports_unknown_not_a_convex_claim():
    tools = _split_tools(record=None)
    reply = tools.execute("catia_gsd_split",
                          {"element": "BaseSurf", "cutter": "CutSurf",
                           "name": "SplitU"})
    assert reply["data"]["area_mm2"] == 6689.4983
    assert "nonconvex_cutter" not in reply["data"]
    assert reply["warnings"] == []
    assert "WARNING" not in reply["message"]


def test_open_spline_or_non_extrude_cutter_is_not_flagged_as_nonconvex_extrusion():
    open_record = dict(_EXTRUDE_RECORD, profile_closed=False, profile_convex=False)
    tools = _split_tools(open_record)
    reply = tools.execute("catia_gsd_split",
                          {"element": "BaseSurf", "cutter": "CutSurf",
                           "name": "SplitO"})
    assert reply["data"]["nonconvex_cutter"] is False
    assert reply["warnings"] == []

    spline_cutter = {"kind": "spline", "closed": True, "convex": False,
                     "point_count": 7}
    tools = _split_tools(spline_cutter)
    reply = tools.execute("catia_gsd_split",
                          {"element": "BaseSurf", "cutter": "CutSurf",
                           "name": "SplitS"})
    assert "nonconvex_cutter" not in reply["data"]
    assert "WARNING" not in reply["message"]


def test_extrude_records_profile_provenance_for_a_closed_nonconvex_spline():
    from catia_mcp.tools.gsd import GSDTools

    tools = GSDTools(connection=None)
    tools.conn = types.SimpleNamespace(
        active_document=types.SimpleNamespace(Name="PROBE204"))
    tools._note_gsd_shape("NotchCurve", {"kind": "spline", "closed": True,
                                         "convex": False, "point_count": 7})
    result = {"data": {"element": "CutSurf"}}
    tools._note_extrude(result, None, "NotchCurve", [0, 0, 1], 20, 20)
    record = tools._get_gsd_shape("CutSurf")
    assert record["kind"] == "extrude"
    assert record["profile"] == "NotchCurve"
    assert record["profile_closed"] is True
    assert record["profile_convex"] is False


def test_split_description_documents_the_runtime_facts_and_warning():
    from catia_mcp.tools.gsd import GSDTools

    tool = next(d for d in GSDTools(connection=None).get_tool_definitions()
                if d["name"] == "catia_gsd_split")
    text = tool["description"]
    assert "RUNTIME FACTS (0.3.204)" in text
    assert "data.nonconvex_cutter=true" in text
    assert "area_mm2" in text and "boundary edge count" in text
    assert "reported unknown, not guessed" in text
