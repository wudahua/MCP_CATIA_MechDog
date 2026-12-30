# -*- coding: utf-8 -*-
"""Offline tests for v1.19.1 Direction 2 hardening + Direction 1 Profile 1.4.0 export."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import crosscad_ir as cx
import pytest

from catia_mcp.crosscad.executor import _measure_tight_bbox_mm
from catia_mcp.crosscad.exporter import (
    SUPPORTED_EXPORT_SCHEMA_VERSIONS,
    _build_mirror_export_node,
)
from catia_mcp.crosscad.v14_export import (
    build_attached_sketch_node,
    build_cosmetic_thread_node,
    build_driving_arc_sketch_node,
    build_hole_thread_dict,
    merge_user_pattern_into_hole_points,
)
from catia_mcp.crosscad.v14_runtime import resolve_through_thread_bounds
from catia_mcp.server import CATIAMCPServer

F_XY = {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}


def test_export_schema_enum_and_tool_count() -> None:
    assert "crosscad-ir/1.4" in SUPPORTED_EXPORT_SCHEMA_VERSIONS
    srv = CATIAMCPServer(profile="full")
    assert len(srv._tool_router) == 177
    export_tool = next(
        t for t in srv._tool_router["catia_export_ir"].get_tool_definitions() if t["name"] == "catia_export_ir"
    )
    assert "crosscad-ir/1.4" in export_tool["inputSchema"]["properties"]["schema_version"]["enum"]


def test_measure_tight_bbox_hides_and_restores_hybrid_bodies() -> None:
    events: list[Any] = []
    hb1 = SimpleNamespace(Name="GSD_Set")
    mb = SimpleNamespace(Name="PartBody")

    class _VisProps:
        def SetShow(self, state: int) -> None:
            events.append(("set_show", state, list(sel.items)))

    class _Sel:
        def __init__(self) -> None:
            self.items: list[str] = []

        def Clear(self) -> None:
            self.items.clear()

        def Add(self, obj: Any) -> None:
            self.items.append(obj.Name)

        @property
        def VisProperties(self) -> _VisProps:
            return _VisProps()

    sel = _Sel()

    class _HBs:
        Count = 1

        def Item(self, idx: int) -> Any:
            return hb1

    class _Sys:
        def Evaluate(self, code: str, kind: int, fn: str, args: list[Any]) -> int:
            # GSD_Set starts visible (0), MainBody starts visible (0)
            return 0

    app = SimpleNamespace(SystemService=_Sys())
    doc = SimpleNamespace(Selection=sel, Application=app)
    part = SimpleNamespace(Parent=doc, HybridBodies=_HBs(), MainBody=mb)

    class _FailingTool:
        def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("boom")

    res = _measure_tight_bbox_mm({"catia_get_extreme_point": _FailingTool()}, part=part)
    assert res is None
    # Hidden before call (1), then restored to 0 even after exception
    assert ("set_show", 1, ["GSD_Set"]) in events
    assert ("set_show", 0, ["GSD_Set"]) in events


def test_resolve_through_thread_bounds_finds_caps_and_span() -> None:
    faces = [
        {"name": "Face.1", "type": "plane", "centroid": [0.0, 0.0, 26.0], "normal": [0.0, 0.0, 1.0]},
        {"name": "Face.2", "type": "plane", "centroid": [0.0, 0.0, 6.0], "normal": [0.0, 0.0, -1.0]},
        {"name": "Face.3", "type": "cylinder", "centroid": [0.0, 0.0, 16.0], "radius_mm": 5.0, "axis": [0.0, 0.0, 1.0]},
        {"name": "Face.4", "type": "plane", "centroid": [50.0, 50.0, 100.0], "normal": [0.0, 0.0, 1.0]},
    ]
    res = resolve_through_thread_bounds(faces, faces[2], [5.0, 0.0, 16.0])
    assert res is not None
    cap, depth = res
    assert cap["name"] == "Face.1"
    assert depth == pytest.approx(20.0)


def test_v14_export_builders_pass_strict_schema_validation() -> None:
    # 1. hole.thread (blind + through)
    th_blind = build_hole_thread_dict(
        drill_diameter_m=0.0085,
        hole_depth_m=0.015,
        is_through=False,
        thread_diameter_mm=10.0,
        thread_pitch_mm=1.5,
        thread_depth_mm=12.0,
        thread_side_code=0,
    )
    assert th_blind is not None and th_blind["designation"] == "M10x1.5"
    g_h = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "b1", "type": "box", "ref": {"datum": "front", "offset": 0.0}, "width": 0.04, "depth": 0.04, "height": 0.02},
            {"id": "h1", "type": "hole", "point": [0.008, 0.006, 0.02], "axis": [0.0, 0.0, -1.0], "diameter": 0.0085, "depth": 0.015, "through": False, "thread": th_blind},
        ],
    }
    rep = cx.validate(g_h, profile="1.4")
    assert rep.ok and rep.warnings == [], rep.to_dict()

    # Invalid major <= drill returns None
    assert build_hole_thread_dict(
        drill_diameter_m=0.01,
        hole_depth_m=0.015,
        is_through=False,
        thread_diameter_mm=10.0,
        thread_pitch_mm=1.5,
        thread_depth_mm=12.0,
    ) is None

    # 2. cosmetic_thread (Node #40)
    th_node = build_cosmetic_thread_node(
        "th_1",
        major_diameter_mm=10.0,
        pitch_mm=1.5,
        depth_mm=12.0,
        side_code=0,
        cyl_cog_mm=[0.0, 0.0, 18.0],
        cyl_radius_mm=5.0,
        cyl_axis=[0.0, 0.0, 1.0],
        limit_pt_mm=[0.0, 0.0, 26.0],
        limit_normal=[0.0, 0.0, 1.0],
    )
    assert th_node["placement"] == "external"
    assert math.sqrt(sum(c * c for c in th_node["face"]["near"])) > 1e-4
    g_ct = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {"id": "sk1", "type": "sketch", "frame": F_XY, "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.01}]},
            {"id": "p1", "type": "extrude", "sketch": "sk1", "operation": "boss", "end": "blind", "depth": 0.026},
            th_node,
        ],
    }
    rep_ct = cx.validate(g_ct, profile="1.4")
    assert rep_ct.ok and rep_ct.warnings == [], rep_ct.to_dict()

    # 3. UserPattern -> hole.points[] (Case B: single-circle cut extrude)
    nodes_mp = [
        {"id": "b1", "type": "box", "ref": {"datum": "front", "offset": 0.0}, "width": 0.08, "depth": 0.05, "height": 0.012},
        {
            "id": "sk_h",
            "type": "sketch",
            "frame": {"origin": [-0.025, -0.015, 0.012], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
            "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.006}],
        },
        {"id": "pkt_h", "type": "extrude", "sketch": "sk_h", "operation": "cut", "end": "through_all", "reversed": True},
    ]
    assert merge_user_pattern_into_hole_points(
        nodes_mp,
        seed_id="pkt_h",
        loc_points_m=[[0.025, -0.015, 0.012], [0.025, 0.015, 0.012], [-0.025, 0.015, 0.012]],
    )
    assert len(nodes_mp) == 2 and nodes_mp[1]["type"] == "hole" and len(nodes_mp[1]["points"]) == 4
    g_mp = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": nodes_mp,
    }
    rep_mp = cx.validate(g_mp, profile="1.4")
    assert rep_mp.ok and rep_mp.warnings == [], rep_mp.to_dict()

    # 4. driving_radius arc + curve_normal & point_on_curve attached sketches
    sk_path = build_driving_arc_sketch_node(
        "sk_path",
        origin_m=[0.0, 0.0, 0.0],
        xdir=[1.0, 0.0, 0.0],
        ydir=[0.0, 1.0, 0.0],
        center_2d_m=(0.0, 0.0),
        radius_m=0.08,
        start_deg=0.0,
        end_deg=60.0,
        ref={"datum": "front", "offset": 0.0},
    )
    sk_prof = build_attached_sketch_node(
        "sk_prof",
        attach_kind="curve_normal",
        curve_id="sk_path",
        ratio=0.0,
        normal_offset_m=0.0,
        frame_origin_m=[0.08, 0.0, 0.0],
        frame_xdir=[0.0, 0.0, 1.0],
        frame_ydir=[1.0, 0.0, 0.0],
        profile=[{"kind": "arc_3point", "x1": -0.015, "y1": 0.0, "xm": 0.0, "ym": 0.002, "x2": 0.015, "y2": 0.0}],
    )
    sk_win = build_attached_sketch_node(
        "sk_win",
        attach_kind="point_on_curve",
        curve_id="sk_path",
        ratio=0.375,
        normal_offset_m=0.015,
        frame_origin_m=[0.08776855558857224, 0.03635492607468353, 0.0],
        frame_xdir=[-0.3826834323650898, 0.9238795325112867, 0.0],
        frame_ydir=[0.0, 0.0, 1.0],
        profile=[{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.01, "height": 0.008}],
    )
    g_att = {
        "schema_version": "crosscad-ir/1.4",
        "profile_version": "1.4.0",
        "units": "meters",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [sk_path, sk_prof, sk_win],
    }
    rep_att = cx.validate(g_att, profile="1.4")
    assert rep_att.ok and rep_att.warnings == [], rep_att.to_dict()


def test_build_mirror_export_node_emits_mirror_body_for_v14() -> None:
    node = _build_mirror_export_node("mirror_4", "top", ["comb_3"], "crosscad-ir/1.4")
    assert node == {
        "id": "mirror_4",
        "type": "mirror_body",
        "plane": {"datum": "top"},
        "bodies": ["comb_3"],
        "merge_solids": True,
    }
