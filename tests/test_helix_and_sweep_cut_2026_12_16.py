"""catia_helix and catia_sweep_cut - the thread route of the 2026-12-16 report.

P0-1 of that report: 162 tools, none of them could make a helix or sweep a
closed profile along one, so an M6x0.25 screw stayed a bare 6 mm rod (V +2.38 %
against the spec, area -21.21 %).

Measured on B30 2026-12-16 before these tools were written:
  * HybridShapeFactory.AddNewHelix(axis, invert, start, pitch, height, clockwise,
    startAngle, taperAngle, taperOutward) exists in CATGSMIDLItfTypeLib.tlb;
    R3 / pitch 0.75 / height 4.5 gave a 113.1868 mm curve = sqrt((2piR)^2+p^2)*6.
  * Part Design Rib/Slot do NOT accept a GSD centre curve here: AddNewSlot /
    AddNewRib with a GSD line or helix answer "type mismatch", the *FromRef
    variants answer "method failed". A SKETCH centre curve works (measured:
    rib +848.23 mm3, slot -848.23 mm3 on a 60x20x20 block).
  * GSD AddNewSweepExplicit(profile, guide) works with a SINGLE closed curve
    (circle or closed-spline sketch) and with a GSD Join, but a 3-line sketch
    fails UpdateObject - same triangle as 3D lines joined into one curve sweeps.
  * sweep -> CloseSurface -> boolean remove on a 20x20x8 block: 3200.0 ->
    3150.49 mm3.

Everything here is offline: schema, validation-before-connection, envelope.
"""
from __future__ import annotations

import inspect

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.tools.gsd import GSDTools


def _tool(name: str) -> dict:
    for definition in GSDTools(connection=None).get_tool_definitions():
        if definition["name"] == name:
            return definition
    raise AssertionError(f"{name} is not registered")


# ── schema ───────────────────────────────────────────────────────────────
def test_helix_schema_names_the_two_ways_to_say_the_wind() -> None:
    props = _tool("catia_helix")["inputSchema"]["properties"]
    assert "pitch" in props and "turns" in props
    assert "radius" in props and "height" in props
    required = _tool("catia_helix")["inputSchema"]["required"]
    assert set(required) == {"radius", "height"}
    description = _tool("catia_helix")["description"]
    assert "catia_sweep_cut" in description     # points at the cut route


def test_sweep_cut_schema_has_both_profile_forms() -> None:
    props = _tool("catia_sweep_cut")["inputSchema"]["properties"]
    assert "profile" in props and "profile_points" in props and "guide" in props
    assert _tool("catia_sweep_cut")["inputSchema"]["required"] == ["guide"]


# ── validation happens BEFORE CATIA is touched ───────────────────────────
def test_helix_refuses_a_wind_that_is_not_said() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected, match="pitch"):
        tools.execute("catia_helix", {"radius": 3.0, "height": 6.0})


def test_helix_refuses_both_pitch_and_turns() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected):
        tools.execute("catia_helix", {"radius": 3, "height": 6,
                                      "pitch": 0.75, "turns": 8})


def test_helix_refuses_a_non_positive_radius() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected, match="radius"):
        tools.execute("catia_helix", {"radius": 0, "height": 6, "pitch": 0.75})


def test_sweep_cut_refuses_when_both_or_neither_profile_form_is_given() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected):
        tools.execute("catia_sweep_cut", {"guide": "H"})
    with pytest.raises(ArgumentRejected):
        tools.execute("catia_sweep_cut", {"guide": "H", "profile": "P",
                                          "profile_points": [[0, 0, 0]]})


def test_sweep_cut_refuses_a_guide_that_is_missing() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected, match="guide"):
        tools.execute("catia_sweep_cut", {"profile": "P"})


def test_sweep_cut_refuses_a_polygon_with_fewer_than_three_points() -> None:
    tools = GSDTools(connection=None)
    with pytest.raises(ArgumentRejected, match="at least 3"):
        tools.execute("catia_sweep_cut", {
            "guide": "H", "profile_points": [[0, 0, 0], [1, 0, 0]]})


# ── the shape of the success reply: the operation envelope ───────────────
def test_both_tools_return_the_operation_envelope() -> None:
    helix = inspect.getsource(GSDTools._helix)
    cut = inspect.getsource(GSDTools._sweep_cut)
    for body, tool in ((helix, "catia_helix"), (cut, "catia_sweep_cut")):
        assert '"ok": True' in body
        assert '"code": "OK"' in body
        assert f'"tool": "{tool}"' in body
        assert '"modified": True' in body
        assert '"data": data' in body


# ── the measured facts the tools rest on are written down ────────────────
def test_sweep_cut_says_what_it_does_and_that_nothing_was_removed() -> None:
    body = inspect.getsource(GSDTools._sweep_cut)
    assert "AddNewSweepExplicit" in body
    assert "catia_new_body" in body and "catia_boolean" in body
    assert "removed NOTHING" in body


def test_helix_checks_its_own_length_against_the_analytic_one() -> None:
    body = inspect.getsource(GSDTools._helix)
    assert "AddNewHelix" in body
    assert "expected_length" in body
    assert "_cone_helix_length" in body
    helper = inspect.getsource(GSDTools._cone_helix_length)
    assert "math.hypot(2 * math.pi * radius, pitch)" in helper


def test_cone_helix_length_matches_the_measured_taper_values() -> None:
    """B30 2026-12-23: AddNewHelix takes iTaperAngle in DEGREES.

    Measured on R3 / pitch0.75 / height4.5 (6 turns): taper 5 deg with
    iTaperOutward=true gave 120.6031 mm (radius grows by height*tan5),
    with false 105.7729 mm (shrinks); -5 deg with false grows again;
    15 deg false gave 90.4917 mm; no taper 113.1868 mm.
    """
    assert GSDTools._cone_helix_length(3.0, 4.5, 0.75, 0.0, False) == pytest.approx(113.1868, abs=1e-4)
    assert GSDTools._cone_helix_length(3.0, 4.5, 0.75, 5.0, True) == pytest.approx(120.6031, abs=1e-4)
    assert GSDTools._cone_helix_length(3.0, 4.5, 0.75, 5.0, False) == pytest.approx(105.7729, abs=1e-4)
    assert GSDTools._cone_helix_length(3.0, 4.5, 0.75, -5.0, False) == pytest.approx(120.6031, abs=1e-4)
    assert GSDTools._cone_helix_length(3.0, 4.5, 0.75, 15.0, False) == pytest.approx(90.4917, abs=1e-4)
    # 0.3.195 passed radians where CATIA reads degrees; the source must not
    # convert the taper to radians again.
    body = inspect.getsource(GSDTools._helix)
    assert "taper = math.radians" not in body
    assert "taper_degree" in body
