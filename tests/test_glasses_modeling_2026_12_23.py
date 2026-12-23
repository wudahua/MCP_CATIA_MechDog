# -*- coding: utf-8 -*-
"""2026-12-23 Sport_Glasses_v0161 modelling run: MCP defects found while building.

Pinned here, all offline:
* ``catia_set_visibility`` on a solid BODY crashed with AttributeError
  ``'NoneType' object has no attribute 'Count'``: a body answers None for the
  GSD collections (HybridShapes / HybridSketches / HybridBodies) instead of
  raising. ``_solid_carriers`` and ``_hide_set_contents`` now skip None.
* ``catia_gsd_extrude`` on a raw sketch reference (or on the Extract of a
  multi-curve sketch) failed with a bare 'update failed'. Measured on B30
  2026-12-23: AddNewExtrude needs a 3D GSD curve/wire; a single-curve sketch's
  extract works, a multi-curve sketch's does not. The failure now names the
  cause and the extract/join recipe instead of the generic CATIA sentence.
* ``catia_gsd_sweep`` along a guide sketch holding SEVERAL curves failed the
  same way (two tangent arcs + a line); the same profile along one arc, or
  along the three curves extracted and joined, swept cleanly. The failure now
  says the guide has to be one curve.
* ``catia_gsd_split`` with a closed outline sketch as the cutter of a
  non-planar surface failed; extruding that outline into a surface and
  splitting by the surface worked (3146.53 mm2 kept). The split failure text
  and next_actions now carry that route.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from catia_mcp.results import PreconditionRejected
from catia_mcp.tools.gsd import GSDTools, _SPLIT_FAILURE_ACTIONS
from catia_mcp.tools.part_design import PartDesignTools


# ── catia_set_visibility on a body: None collections must not crash ─────────
class _NoneBody:
    """What a solid Body answers for the GSD collections on B30: None."""
    HybridShapes = None
    HybridSketches = None
    HybridBodies = None


def test_solid_carriers_skips_none_collections():
    assert PartDesignTools._solid_carriers(_NoneBody()) == []


def test_hide_set_contents_skips_none_collections():
    assert PartDesignTools._hide_set_contents(_NoneBody(), lambda node: None, 0) == 0


# ── catia_gsd_extrude failure guidance ───────────────────────────────────────
class _ExtrudeFactory:
    def AddNewDirectionByCoord(self, dx, dy, dz):
        return object()

    def AddNewExtrude(self, profile_ref, limit1, limit2, direction):
        return object()


def _tool(conn_factory):
    tools = GSDTools(connection=SimpleNamespace(ensure_connected=lambda: None))
    tools._ref = lambda name: object()
    tools._factory = conn_factory
    return tools


def test_extrude_failure_names_the_3d_curve_rule():
    tools = _tool(lambda: _ExtrudeFactory())

    def boom(*args, **kwargs):
        raise RuntimeError("CATIA rejected the feature (update failed) and it was "
                           "removed from the tree: 方法 UpdateObject 失败")

    tools._finish = boom
    with pytest.raises(PreconditionRejected) as caught:
        tools._extrude({"profile": "S04_Lens", "direction": [0, 0, 1], "limit1": 60})
    error = caught.value
    assert error.code == "EXTRUDE_PROFILE_NOT_CURVE"
    text = str(error)
    assert "3D GSD curve" in text
    assert "catia_gsd_extract" in text and "catia_gsd_join" in text
    assert "MULTI-curve" in text
    actions = " ".join(error.next_actions or [])
    assert "catia_gsd_join" in actions


def test_extrude_description_states_curve_requirement():
    defs = {d["name"]: d for d in GSDTools(connection=None).get_tool_definitions()}
    text = defs["catia_gsd_extrude"]["description"]
    assert "3D GSD CURVE" in text
    assert "catia_gsd_join" in text


# ── catia_gsd_sweep failure guidance ─────────────────────────────────────────
class _SweepFactory:
    def AddNewSweepExplicit(self, profile_ref, guide_ref):
        return object()


def test_sweep_failure_names_the_single_curve_guide_rule():
    tools = _tool(lambda: _SweepFactory())

    def boom(*args, **kwargs):
        raise RuntimeError("CATIA rejected the feature (update failed)")

    tools._finish = boom
    with pytest.raises(PreconditionRejected) as caught:
        tools._sweep({"profile": "S02_Section", "guide": "S01_Path_Top"})
    error = caught.value
    assert error.code == "SWEEP_GUIDE_NOT_SINGLE_CURVE"
    text = str(error)
    assert "one curve" in text.lower()
    assert "catia_gsd_extract" in text and "catia_gsd_join" in text
    assert "5351.16" in text  # the measured sweep area from the joined guide


def test_sweep_description_states_single_curve_guide():
    defs = {d["name"]: d for d in GSDTools(connection=None).get_tool_definitions()}
    text = defs["catia_gsd_sweep"]["description"]
    assert "GUIDE MUST BE ONE CURVE" in text
    assert "catia_gsd_join" in text


# ── catia_gsd_split: the extruded-surface route is documented ────────────────
def test_split_failure_actions_include_the_extruded_surface_route():
    joined = " ".join(_SPLIT_FAILURE_ACTIONS)
    assert "NON-PLANAR surface" in joined
    assert "catia_gsd_extrude" in joined and "catia_gsd_split" in joined
    assert "3146.53" in joined


def test_split_description_mentions_extruded_surface_trim():
    defs = {d["name"]: d for d in GSDTools(connection=None).get_tool_definitions()}
    text = defs["catia_gsd_split"]["description"]
    assert "TRIMMING A NON-PLANAR SURFACE" in text
    assert "catia_gsd_extrude" in text
