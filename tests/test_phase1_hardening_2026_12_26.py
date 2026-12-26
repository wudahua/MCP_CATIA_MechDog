# -*- coding: utf-8 -*-
"""Offline unit tests for Phase 1 hardening (2026-12-26).

Covers:
  1. catia_get_extreme_point prefers the body's tip-feature reference and falls
     back cleanly to the body reference when Shapes.Item is absent or fails.
  2. catia_get_bounding_box(body=..., method='mesh') hides visible sibling
     solid bodies temporarily during STL export, restores them in finally
     (including when export raises), and never marks conn.visibility_dirty.
  3. catia_server_info states connection_attempted=False and clarifies why
     connected is false when no session is attached.
  4. catia_set_view retries once when the first readback exceeds angle
     tolerance and does not retry when the first readback matches.
  5. catia_diagnose publishes known_release_differences with
     applicable_to_this_install resolved for release 30 vs 32 vs unknown.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from catia_mcp.tools.diagnostics import DiagnosticsTools
from catia_mcp.tools.export import ExportTools
from catia_mcp.tools.measurement import MeasurementTools, _hide_other_bodies


# ── 1. catia_get_extreme_point tip-feature reference ──────────────────────
def _extreme_setup(body, create_ref_fn):
    part = SimpleNamespace(
        Name="P1.CATPart",
        Parent=SimpleNamespace(Name="P1.CATPart", GetWorkbench=lambda _n: object()),
        CreateReferenceFromObject=create_ref_fn,
    )
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        get_active_part=lambda: part,
    )
    tools = MeasurementTools(conn)
    tools._measurable_body = lambda _p, _b: (body, "main_body")
    seen_refs: list[object] = []

    def fake_extreme(_part, _spa, ref, axis, _tol):
        seen_refs.append(ref)
        val = 10.0 if axis.startswith("+") else -10.0
        return {
            "axis": axis,
            "extreme_mm": val,
            "readings": [{"plane_mm": 20.0, "gap_mm": 10.0},
                         {"plane_mm": 25.0, "gap_mm": 15.0}],
            "bracket_mm": 0.0,
            "probes": 2,
            "proved": True,
        }

    tools._extreme_along = fake_extreme
    tools._mesh_export = lambda _p, _limit=None: (
        [-10.0, -10.0, -10.0], [10.0, 10.0, 10.0], [], 24, ""
    )
    return tools, seen_refs


def test_extreme_point_uses_tip_feature_reference():
    tip = SimpleNamespace(Name="Pad.Tip")
    shapes = SimpleNamespace(Count=2, Item=lambda i: tip if i == 2 else SimpleNamespace(Name="Old"))
    body = SimpleNamespace(Name="MainBody", Shapes=shapes)
    tools, seen_refs = _extreme_setup(body, lambda obj: ("REF", obj))

    payload = tools._extreme_point(axis="+y")["data"]
    assert payload["reference_source"] == "tip_feature"
    assert payload["reference_feature"] == "Pad.Tip"
    assert seen_refs == [("REF", tip)]


def test_extreme_point_falls_back_to_body_when_tip_item_fails():
    def bad_item(_i):
        raise RuntimeError("Item failed")

    shapes = SimpleNamespace(Count=1, Item=bad_item)
    body = SimpleNamespace(Name="MainBody", Shapes=shapes)
    tools, seen_refs = _extreme_setup(body, lambda obj: ("REF", obj))

    payload = tools._extreme_point(axis="-y")["data"]
    assert payload["reference_source"] == "body"
    assert "reference_feature" not in payload
    assert seen_refs == [("REF", body)]


# ── 2. sibling body isolation in _part_bbox_of_body ───────────────────────
class _FakeVisSelection:
    def __init__(self, state_map: dict[int, int]):
        self._state = dict(state_map)
        self._selected = None
        self.events: list[tuple[str, int]] = []
        self.VisProperties = self

    def Clear(self):
        self._selected = None

    def Add(self, node):
        self._selected = node

    def GetShow(self):
        return (0, self._state[id(self._selected)])

    def SetShow(self, state):
        self._state[id(self._selected)] = int(state)
        self.events.append((self._selected.Name, int(state)))


class _Bodies:
    def __init__(self, items):
        self._items = list(items)
        self.Count = len(self._items)

    def Item(self, idx):
        return self._items[idx - 1]


def test_hide_other_bodies_hides_only_visible_siblings():
    target = SimpleNamespace(Name="MainBody")
    vis_sib = SimpleNamespace(Name="Body2")
    hid_sib = SimpleNamespace(Name="Body3")
    sel = _FakeVisSelection({id(target): 0, id(vis_sib): 0, id(hid_sib): 1})
    part = SimpleNamespace(Bodies=_Bodies([target, vis_sib, hid_sib]))

    records, info = _hide_other_bodies(part, target, sel)
    assert info == {
        "bodies_total": 3,
        "sibling_bodies": 2,
        "hidden": 1,
        "readable": True,
        "failed": 0,
    }
    assert records == [(vis_sib, 0)]
    assert sel._state[id(target)] == 0
    assert sel._state[id(vis_sib)] == 1
    assert sel._state[id(hid_sib)] == 1


def test_part_bbox_named_body_restores_siblings_and_skips_dirty_flag():
    target = SimpleNamespace(Name="MainBody", Shapes=SimpleNamespace(Count=1))
    sibling = SimpleNamespace(Name="Body2", Shapes=SimpleNamespace(Count=1))
    sel = _FakeVisSelection({id(target): 0, id(sibling): 0})
    dirty: set[str] = set()
    conn = SimpleNamespace(
        hso=sel,
        visibility_dirty=dirty,
        refresh_display=lambda: None,
    )
    part = SimpleNamespace(
        Parent=SimpleNamespace(Name="Multi.CATPart"),
        Bodies=_Bodies([target, sibling]),
        HybridBodies=SimpleNamespace(Count=0),
    )
    tools = MeasurementTools(conn)
    observed: dict[str, int] = {}

    def fake_mesh_corners(_p):
        observed["sibling_during_export"] = sel._state[id(sibling)]
        observed["target_during_export"] = sel._state[id(target)]
        return [[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]], 12, ""

    tools._mesh_corners = fake_mesh_corners
    reply = json.loads(tools._part_bbox_of_body(part, "mesh", target, named_body=True))

    assert observed == {"sibling_during_export": 1, "target_during_export": 0}
    assert sel._state[id(sibling)] == 0, "sibling must be restored after export"
    assert dirty == set(), "temporary export isolation must not mark visibility_dirty"
    assert reply["sibling_bodies_isolated"]["hidden"] == 1
    assert "temporarily hidden" in reply["box_scope"]


def test_part_bbox_named_body_restores_siblings_when_export_raises():
    target = SimpleNamespace(Name="MainBody", Shapes=SimpleNamespace(Count=1))
    sibling = SimpleNamespace(Name="Body2", Shapes=SimpleNamespace(Count=1))
    sel = _FakeVisSelection({id(target): 0, id(sibling): 0})
    conn = SimpleNamespace(hso=sel, visibility_dirty=set(), refresh_display=lambda: None)
    part = SimpleNamespace(
        Parent=SimpleNamespace(Name="Multi.CATPart"),
        Bodies=_Bodies([target, sibling]),
        HybridBodies=SimpleNamespace(Count=0),
    )
    tools = MeasurementTools(conn)

    def boom(_p):
        raise RuntimeError("export failed")

    tools._mesh_corners = boom
    with pytest.raises(RuntimeError, match="export failed"):
        tools._part_bbox_of_body(part, "mesh", target, named_body=True)
    assert sel._state[id(sibling)] == 0


# ── 3. catia_server_info disconnected semantics ───────────────────────────
def test_server_info_clarifies_connection_not_attempted():
    conn = SimpleNamespace(is_connected=False)
    tools = DiagnosticsTools(conn)
    tools.tool_count = 164
    res = tools.execute("catia_server_info", {})
    assert res["ok"] is True
    catia = res["data"]["catia"]
    assert catia["connected"] is False
    assert catia["connection_attempted"] is False
    assert "intentionally does not open a COM connection" in catia["note"]


# ── 4. catia_set_view single retry on mismatch ────────────────────────────
class _RetryViewpoint:
    def __init__(self):
        self.puts: list[tuple[list[float], list[float]]] = []
        self._last_sight = None
        self._last_up = None
        self.ProjectionMode = 0

    def PutSightDirection(self, v):
        self._last_sight = list(v)

    def PutUpDirection(self, v):
        self._last_up = list(v)
        self.puts.append((self._last_sight, self._last_up))


class _RetryViewer:
    def __init__(self):
        self.reframed = 0

    def Reframe(self):
        self.reframed += 1


def _make_export_with_reads(reads: list[tuple[list[float], list[float]]]):
    vp = _RetryViewpoint()
    viewer = _RetryViewer()
    window = SimpleNamespace(ActiveViewer=viewer)
    viewer.Viewpoint3D = vp
    conn = SimpleNamespace(ensure_connected=lambda: None,
                           active_window=window,
                           app=SimpleNamespace(ActiveWindow=window))
    tools = ExportTools(conn)
    it = iter(reads)
    tools._view_directions = lambda _vp: next(it)
    return tools, vp, viewer


def test_set_view_retries_once_on_mismatch_and_succeeds():
    tools, vp, viewer = _make_export_with_reads([
        ([0.0, 0.9, 0.4359], [0.0, -0.4359, 0.9]),  # ~25 deg off
        ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),         # exact on retry
    ])
    reply = tools.execute("catia_set_view", {"view": "front"})["message"]
    assert len(vp.puts) == 2
    assert viewer.reframed == 2
    assert "retried once and the camera matched" in reply
    assert "the camera took them" in reply


def test_set_view_does_not_retry_when_first_readback_matches():
    tools, vp, viewer = _make_export_with_reads([
        ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    ])
    reply = tools.execute("catia_set_view", {"view": "front"})
    assert len(vp.puts) == 1
    assert viewer.reframed == 1
    assert "retried once" not in reply


# ── 5. catia_diagnose known_release_differences ───────────────────────────
def test_diagnose_release_differences_flag_by_release():
    b30 = DiagnosticsTools._capability_summary(catia_release=30)["known_release_differences"]
    b32 = DiagnosticsTools._capability_summary(catia_release="V5-6R2022 (B32)")["known_release_differences"]
    unk = DiagnosticsTools._capability_summary()["known_release_differences"]

    assert len(b30) == 2
    assert all(item["applicable_to_this_install"] is False for item in b30)
    assert all(item["applicable_to_this_install"] is True for item in b32)
    assert all(item["applicable_to_this_install"] is None for item in unk)
    tools_listed = {item["tool"] for item in b30}
    assert "catia_gsd_multi_section_surface" in tools_listed
    assert "catia_hole(threaded=true)" in tools_listed
