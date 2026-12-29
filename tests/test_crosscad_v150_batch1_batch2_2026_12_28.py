# -*- coding: utf-8 -*-
"""Offline tests for v1.5.0 Batch 1 & Batch 2 (strict CrossCAD-IR Profile 1.2.0)."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import crosscad_ir
import pytest

from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.exporter import _read_sketch_profile_m, export_part_to_ir
from catia_mcp.crosscad.lowering.combine import lower_combine
from catia_mcp.crosscad.lowering.dressup import lower_shell
from catia_mcp.crosscad.lowering.extrude import lower_rib
from catia_mcp.crosscad.lowering.sketch import lower_sketch
from catia_mcp.crosscad.lowering.surface import lower_loft
from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.part_design.topology import PartDesignTopologyMixin


# ---------------------------------------------------------------------------
# Tool #174: catia_stiffener registration & counts
# ---------------------------------------------------------------------------


def test_stiffener_registration_and_counts() -> None:
    full = CATIAMCPServer(profile="full")
    core = CATIAMCPServer(profile="core")
    assert "catia_stiffener" in full._tool_router
    assert "catia_stiffener" in core._tool_router
    assert len(full._tool_router) == 177
    assert len(core._tool_router) == 84
    assert len(full.part_design_tools.get_tool_definitions()) == 34

    schema = next(
        t["inputSchema"]
        for t in full.part_design_tools.get_tool_definitions()
        if t["name"] == "catia_stiffener"
    )
    assert "thickness" in schema["required"]
    assert set(schema["properties"]["mode"]["enum"]) == {"from_side", "from_top"}


# ---------------------------------------------------------------------------
# Batch 1: lower_sketch curves (arc_3point, arc, ellipse, spline, slot)
# ---------------------------------------------------------------------------


def _mk_sketch_ctx() -> dict[str, Any]:
    return {"sketch_frames": {}, "sketch_datum_hints": {}, "sketch_offsets": {}, "warnings": []}


def test_lower_sketch_arc_3point_canonical_and_legacy() -> None:
    ctx = _mk_sketch_ctx()
    node = {
        "id": "sk_arc3",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            {"kind": "arc_3point", "x1": 0.01, "y1": 0.0, "xm": 0.0, "ym": 0.01, "x2": -0.01, "y2": 0.0},
            {"kind": "arc_3point", "start": [0.0, -0.01], "mid": [0.01, 0.0], "end": [0.0, 0.01]},
        ],
    }
    steps = lower_sketch(node, ctx)
    arcs = [s for s in steps if s["tool"] == "catia_sketch_arc"]
    assert len(arcs) == 2
    assert arcs[0]["args"]["cx"] == pytest.approx(0.0, abs=1e-6)
    assert arcs[0]["args"]["cy"] == pytest.approx(0.0, abs=1e-6)
    assert arcs[0]["args"]["radius"] == pytest.approx(10.0, abs=1e-6)
    assert arcs[0]["args"]["direction"] == "ccw"
    assert arcs[0]["args"]["major"] is False
    assert arcs[1]["args"]["radius"] == pytest.approx(10.0, abs=1e-6)


def test_lower_sketch_arc_endpoints_dir_and_major() -> None:
    ctx = _mk_sketch_ctx()
    node = {
        "id": "sk_arc",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            # CCW 90 deg -> minor
            {"kind": "arc", "cx": 0.0, "cy": 0.0, "x1": 0.01, "y1": 0.0, "x2": 0.0, "y2": 0.01, "dir": 1},
            # CW 270 deg -> major
            {"kind": "arc", "cx": 0.0, "cy": 0.0, "x1": 0.01, "y1": 0.0, "x2": 0.0, "y2": 0.01, "dir": -1},
        ],
    }
    steps = lower_sketch(node, ctx)
    arcs = [s for s in steps if s["tool"] == "catia_sketch_arc"]
    assert arcs[0]["args"]["direction"] == "ccw"
    assert arcs[0]["args"]["major"] is False
    assert arcs[1]["args"]["direction"] == "cw"
    assert arcs[1]["args"]["major"] is True


def test_lower_sketch_ellipse_d3_rotated() -> None:
    ctx = _mk_sketch_ctx()
    ang = math.radians(30.0)
    node = {
        "id": "sk_el",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            {
                "kind": "ellipse",
                "cx": 0.005,
                "cy": -0.002,
                "x1": 0.005 + 0.02 * math.cos(ang),
                "y1": -0.002 + 0.02 * math.sin(ang),
                "x2": 0.005 - 0.01 * math.sin(ang),
                "y2": -0.002 + 0.01 * math.cos(ang),
            }
        ],
    }
    steps = lower_sketch(node, ctx)
    el = next(s for s in steps if s["tool"] == "catia_sketch_ellipse")
    assert el["args"]["cx"] == pytest.approx(5.0, abs=1e-5)
    assert el["args"]["cy"] == pytest.approx(-2.0, abs=1e-5)
    assert el["args"]["major"] == pytest.approx(20.0, abs=1e-5)
    assert el["args"]["minor"] == pytest.approx(10.0, abs=1e-5)
    assert el["args"]["angle"] == pytest.approx(30.0, abs=1e-4)


def test_lower_sketch_spline_dedups_closed_and_separates_nurbs() -> None:
    ctx = _mk_sketch_ctx()
    node = {
        "id": "sk_sp",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            # Flat D18 closed spline with repeated endpoint -> should strip duplicate last point
            {
                "kind": "spline",
                "points": [0.0, 0.0, 0.01, 0.0, 0.01, 0.01, 0.0, 0.01, 0.0, 0.0],
                "closed": True,
            },
            # Both points AND NURBS control_points -> MUST NOT emit both
            {
                "kind": "spline",
                "points": [0.0, 0.0, 0.01, 0.005, 0.02, 0.0],
                "control_points": [[0.0, 0.0], [0.01, 0.01], [0.02, 0.0]],
                "knots": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                "degree": 2,
                "weights": [1.0, 1.0, 1.0],
                "closed": False,
            },
        ],
    }
    steps = lower_sketch(node, ctx)
    splines = [s for s in steps if s["tool"] == "catia_sketch_spline"]
    assert len(splines) == 2

    s_pts = splines[0]["args"]
    assert s_pts["closed"] is True
    assert "control_points" not in s_pts
    assert len(s_pts["points"]) == 4

    s_nurbs = splines[1]["args"]
    assert "points" not in s_nurbs
    assert len(s_nurbs["control_points"]) == 3
    assert s_nurbs["degree"] == 2
    assert s_nurbs["knots"] == [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]
    assert s_nurbs["weights"] == [1.0, 1.0, 1.0]


def test_lower_sketch_slot_d2_expands_to_two_lines_and_two_arcs() -> None:
    ctx = _mk_sketch_ctx()
    node = {
        "id": "sk_slot",
        "type": "sketch",
        "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
        "profile": [
            {"kind": "slot", "x1": -0.015, "y1": 0.0, "x2": 0.015, "y2": 0.0, "width": 0.012}
        ],
    }
    steps = lower_sketch(node, ctx)
    geom = [s for s in steps if s["tool"] in ("catia_sketch_line", "catia_sketch_arc")]
    assert [s["tool"] for s in geom] == [
        "catia_sketch_line",
        "catia_sketch_arc",
        "catia_sketch_line",
        "catia_sketch_arc",
    ]
    assert geom[1]["args"]["radius"] == pytest.approx(6.0, abs=1e-6)
    assert geom[3]["args"]["radius"] == pytest.approx(6.0, abs=1e-6)


# ---------------------------------------------------------------------------
# Batch 1: lower_shell + topology near selector
# ---------------------------------------------------------------------------


def test_lower_shell_remove_faces_and_legacy_fallback() -> None:
    s1 = lower_shell(
        {"id": "sh1", "thickness": 0.002, "remove_faces": [{"near": [0.0, 0.0, 0.02]}]},
        {},
    )
    assert s1[0]["tool"] == "catia_shell"
    assert s1[0]["args"]["thickness"] == pytest.approx(2.0)
    assert s1[0]["args"]["faces_to_remove"] == [{"near": [0.0, 0.0, 20.0], "near_tolerance": 2.0}]

    s2 = lower_shell(
        {"id": "sh2", "thickness": 0.003, "faces_to_remove": [{"near": [0.01, 0.0, 0.0]}]},
        {},
    )
    assert s2[0]["args"]["faces_to_remove"] == [{"near": [10.0, 0.0, 0.0], "near_tolerance": 2.0}]


def test_topology_selector_near_matches_position() -> None:
    sel = {"near": [0.0, 0.0, 20.0], "near_tolerance": 2.0}
    assert PartDesignTopologyMixin._selector_facts([sel])["position"] is True
    assert PartDesignTopologyMixin._selector_hits(sel, {"centroid": [0.5, -0.5, 20.2]}) is True
    assert PartDesignTopologyMixin._selector_hits(sel, {"centroid": [0.0, 0.0, 10.0]}) is False


# ---------------------------------------------------------------------------
# Batch 2: lower_loft, lower_rib, lower_combine + compiler multi-body
# ---------------------------------------------------------------------------


def test_lower_loft_and_guard() -> None:
    steps = lower_loft({"id": "lf1", "profiles": ["sk1", "sk2", "sk3"]}, {})
    assert steps == [{
        "id": "lf1",
        "node_id": "lf1",
        "tool": "catia_solid_loft",
        "args": {"sections": ["sk1", "sk2", "sk3"], "name": "lf1"},
        "expect": {"delta_volume_sign": "+"},
    }]
    with pytest.raises(ArgumentRejected):
        lower_loft({"id": "lf_bad", "profiles": ["sk1"]}, {})


def test_lower_rib_to_catia_stiffener() -> None:
    steps = lower_rib(
        {"id": "rib1", "sketch": "sk_r", "thickness": 0.004, "symmetric": True},
        {},
    )
    assert steps == [{
        "id": "rib1",
        "node_id": "rib1",
        "tool": "catia_stiffener",
        "args": {
            "sketch_name": "sk_r",
            "thickness": 4.0,
            "symmetric": True,
            "mode": "from_top",
            "name": "rib1",
        },
        "expect": {"delta_volume_sign": "+"},
    }]
    # Explicit legacy mode still honored
    steps_legacy = lower_rib(
        {"id": "rib2", "sketch": "sk_r", "thickness": 0.004, "mode": "from_side"},
        {},
    )
    assert steps_legacy[0]["args"]["mode"] == "from_side"


@pytest.mark.parametrize(
    ("raw_op", "expected"),
    [("add", "add"), ("subtract", "remove"), ("intersect", "intersect"), ("common", "intersect")],
)
def test_lower_combine_canonical_ops(raw_op: str, expected: str) -> None:
    steps = lower_combine(
        {"id": "c1", "main_body": "pad_m", "tool_bodies": ["pad_t"], "combine_type": raw_op},
        {"node_to_body": {"pad_m": "PartBody", "pad_t": "Body_pad_t"}},
    )
    assert steps == [{
        "id": "c1",
        "node_id": "c1",
        "tool": "catia_boolean",
        "args": {"operation": expected, "target_body": "PartBody", "tool_body": "Body_pad_t"},
        "expect": {},
    }]


def test_compiler_multibody_prescan_creates_tool_body_and_returns_to_partbody() -> None:
    ir = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.04, "height": 0.04}],
            },
            {"id": "pad_m", "type": "extrude", "sketch": "sk1", "operation": "boss", "end": "blind", "depth": 0.02},
            {
                "id": "sk2",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "circle", "cx": 0, "cy": 0, "radius": 0.008}],
            },
            {"id": "pad_t", "type": "extrude", "sketch": "sk2", "operation": "boss", "end": "blind", "depth": 0.03},
            {
                "id": "comb1",
                "type": "combine",
                "main_body": "pad_m",
                "tool_bodies": ["pad_t"],
                "combine_type": "subtract",
            },
        ],
    }
    assert crosscad_ir.validate(ir).errors == []
    plan = compile_ir_to_plan(ir)
    assert plan.ok
    tools = [s["tool"] for s in plan.steps]
    assert "catia_new_body" in tools
    new_idx = tools.index("catia_new_body")
    comb_idx = tools.index("catia_boolean")
    assert new_idx < comb_idx
    assert plan.steps[new_idx]["args"]["name"] == "Body_pad_t"
    assert plan.steps[comb_idx - 1]["tool"] == "catia_set_active_body"
    assert plan.steps[comb_idx - 1]["args"]["name"] == "PartBody"
    assert plan.steps[comb_idx]["args"] == {
        "operation": "remove",
        "target_body": "PartBody",
        "tool_body": "Body_pad_t",
    }


# ---------------------------------------------------------------------------
# Exporter mocked-COM tests for all Batch 1 & Batch 2 types + CloseSurface gap
# ---------------------------------------------------------------------------


class _Col:
    def __init__(self, items: list[Any]):
        self._items = list(items)

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


class _FakeApp:
    def __init__(self, types_map: dict[int, str], handlers: dict[str, Any] | None = None):
        self._types = types_map
        self._handlers = handlers or {}
        self.SystemService = SimpleNamespace(Evaluate=self._eval)

    def _eval(self, code: str, _lang: int, fn: str, params: list[Any]) -> Any:
        if fn == "cx_typename":
            return self._types.get(id(params[0]), type(params[0]).__name__)
        if fn in self._handlers:
            return self._handlers[fn](*params)
        raise RuntimeError(f"Unexpected VB call {fn}")


def _make_sketch(name: str, elems: list[Any]) -> Any:
    return SimpleNamespace(Name=name, GeometricElements=_Col(elems))


def _make_rect_elems(hx: float = 20.0, hy: float = 15.0) -> list[Any]:
    pts = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
    out = []
    for k in range(4):
        p0, p1 = pts[k], pts[(k + 1) % 4]
        out.append(SimpleNamespace(
            _kind="Line2D",
            Construction=False,
            StartPoint=SimpleNamespace(_xy=p0),
            EndPoint=SimpleNamespace(_xy=p1),
        ))
    return out


def _base_handlers(types_map: dict[int, str]) -> dict[str, Any]:
    return {
        "cx_pt2d": lambda pt: list(pt._xy),
        "cx_circ2d": lambda c: [c._cx, c._cy, c.Radius],
        "cx_param_ext": lambda c: list(c._ext),
        "cx_pt_at": lambda c, t: list(c._pt_fn(t)),
        "cx_el_center": lambda e: list(e._center),
        "cx_el_major": lambda e: list(e._major_vec),
        "cx_cog": lambda m: list(m._cog),
        "cx_plane_info": lambda m: list(m._plane),
        "cx_loft_sec": lambda hs, idx: hs._sections[idx - 1] if 1 <= idx <= len(hs._sections) else "",
    }


def _export_with_shapes(
    monkeypatch: pytest.MonkeyPatch,
    shapes: list[Any],
    types_map: dict[int, str],
    *,
    sk_frames: dict[str, tuple[list[float], list[float], list[float]]] | None = None,
    objects: dict[str, Any] | None = None,
    hybrid_shapes: dict[str, Any] | None = None,
    extra_handlers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    handlers = _base_handlers(types_map)
    if extra_handlers:
        handlers.update(extra_handlers)
    app = _FakeApp(types_map, handlers)
    hs_map = hybrid_shapes or {}
    body = SimpleNamespace(
        Name="PartBody",
        Shapes=_Col(shapes),
        HybridShapes=SimpleNamespace(Item=lambda n: hs_map[n]),
    )
    obj_map = objects or {}
    part = SimpleNamespace(
        MainBody=body,
        FindObjectByName=lambda n: obj_map[n],
    )
    spa = SimpleNamespace(GetMeasurable=lambda ref: ref)
    doc = SimpleNamespace(GetWorkbench=lambda _name: spa)
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        app=app,
        active_document=doc,
        get_active_part=lambda: part,
    )

    def _fake_axes(_app: Any, sketches: list[Any]) -> list[tuple[list[float], list[float], list[float]]]:
        out = []
        for sk in sketches:
            if sk_frames and sk.Name in sk_frames:
                out.append(sk_frames[sk.Name])
            else:
                out.append(([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]))
        return out

    monkeypatch.setattr("catia_mcp.crosscad.exporter.read_absolute_axes", _fake_axes)
    return export_part_to_ir(conn, {}, {"format": "ir", "include_baseline": False})["data"]


def test_read_sketch_profile_arc_ellipse_and_closed_spline() -> None:
    arc = SimpleNamespace(
        Construction=False,
        _ext=[0.0, math.pi * 0.5],
        _pt_fn=lambda t: (10.0 * math.cos(t), 10.0 * math.sin(t)),
    )
    el = SimpleNamespace(
        Construction=False,
        _center=(5.0, 0.0),
        _major_vec=(1.0, 0.0),
        MajorRadius=12.0,
        MinorRadius=6.0,
    )
    sp = SimpleNamespace(
        Construction=False,
        _ext=[0.0, 2.0 * math.pi],
        _pt_fn=lambda t: (20.0 * math.cos(t), 10.0 * math.sin(t)),
    )
    tmap = {id(arc): "Circle2D", id(el): "Ellipse2D", id(sp): "Spline2D"}
    app = _FakeApp(tmap, _base_handlers(tmap))
    sk = _make_sketch("sk_curves", [arc, el, sp])
    entities, warns = _read_sketch_profile_m(app, sk)
    assert warns == []
    kinds = [e["kind"] for e in entities]
    assert kinds == ["arc_3point", "ellipse", "spline"]
    assert entities[2]["closed"] is True
    # n_seg=48 closed spline drops the repeated closing point -> 48 points (96 floats)
    assert len(entities[2]["points"]) == 96
    assert entities[2]["points"][:2] != entities[2]["points"][-2:]


def test_export_batch1_shell_split_sweep_shaft_and_closesurface_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    tmap: dict[int, str] = {}

    rect_elems = _make_rect_elems()
    for e in rect_elems:
        tmap[id(e)] = "Line2D"
    sk_pad = _make_sketch("sk_pad", rect_elems)
    pad = SimpleNamespace(
        Name="Pad.1",
        Sketch=sk_pad,
        FirstLimit=SimpleNamespace(LimitMode=0, Dimension=SimpleNamespace(Value=20.0)),
        IsSymmetric=False,
        DirectionOrientation=0,
    )
    tmap[id(pad)] = "Pad"

    fref = SimpleNamespace(_cog=[0.0, 0.0, 20.0])
    shell = SimpleNamespace(
        Name="Shell.1",
        InternalThickness=SimpleNamespace(Value=2.0),
        FacesToRemove=_Col([fref]),
    )
    tmap[id(shell)] = "Shell"

    split = SimpleNamespace(
        Name="Split.1",
        Surface=SimpleNamespace(_plane=[0.0, 0.0, 10.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]),
        SplittingSide=1,
    )
    tmap[id(split)] = "Split"

    c_prof = SimpleNamespace(Construction=False, _ext=[0.0, 2.0 * math.pi], _cx=0.0, _cy=0.0, Radius=4.0)
    tmap[id(c_prof)] = "Circle2D"
    sk_prof = _make_sketch("sk_prof", [c_prof])
    p_line = SimpleNamespace(Construction=False, StartPoint=SimpleNamespace(_xy=(0.0, 0.0)), EndPoint=SimpleNamespace(_xy=(30.0, 0.0)))
    tmap[id(p_line)] = "Line2D"
    sk_path = _make_sketch("sk_path", [p_line])
    rib_sw = SimpleNamespace(Name="Rib.1", Sketch=sk_prof, CenterCurve=sk_path)
    slot_sw = SimpleNamespace(Name="Slot.1", Sketch=sk_prof, CenterCurve=SimpleNamespace(Name="sk_path"))
    tmap[id(rib_sw)] = "Rib"
    tmap[id(slot_sw)] = "Slot"

    shaft = SimpleNamespace(
        Name="Shaft.1",
        Sketch=sk_pad,
        FirstAngle=SimpleNamespace(Value=360.0),
        RevoluteAxis=SimpleNamespace(DisplayName="Vertical"),
    )
    tmap[id(shaft)] = "Shaft"

    cs = SimpleNamespace(Name="CloseSurface.1")
    tmap[id(cs)] = "CloseSurface"

    data = _export_with_shapes(
        monkeypatch,
        [pad, shell, split, rib_sw, slot_sw, shaft, cs],
        tmap,
        objects={"sk_path": sk_path},
    )
    ir = data["ir"]
    assert crosscad_ir.validate(ir).errors == []
    node_types = [n["type"] for n in ir["nodes"]]
    assert "shell" in node_types
    assert "surface_planar" in node_types and "surface_cut" in node_types
    assert node_types.count("sweep") == 2
    assert "revolve" in node_types
    sh_node = next(n for n in ir["nodes"] if n["type"] == "shell")
    assert sh_node["remove_faces"] == [{"near": [0.0, 0.0, 0.02]}]
    rev_node = next(n for n in ir["nodes"] if n["type"] == "revolve")
    assert rev_node["axis"] == {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.05}
    sw_ops = [n["operation"] for n in ir["nodes"] if n["type"] == "sweep"]
    assert sw_ops == ["boss", "cut"]
    assert any(g["code"] == "CLOSE_SURFACE_SWEEP_UNREADABLE" for g in data["gaps"])


def test_export_batch2_loft_stiffener_and_combine(monkeypatch: pytest.MonkeyPatch) -> None:
    tmap: dict[int, str] = {}

    c1 = SimpleNamespace(Construction=False, _ext=[0.0, 2.0 * math.pi], _cx=0.0, _cy=0.0, Radius=10.0)
    c2 = SimpleNamespace(Construction=False, _ext=[0.0, 2.0 * math.pi], _cx=0.0, _cy=0.0, Radius=18.0)
    tmap[id(c1)] = "Circle2D"
    tmap[id(c2)] = "Circle2D"
    sk1 = _make_sketch("sk_l1", [c1])
    sk2 = _make_sketch("sk_l2", [c2])

    loft_proxy = SimpleNamespace(Name="Loft.1")
    tmap[id(loft_proxy)] = "AnyObject"
    hs_loft = SimpleNamespace(_sections=["sk_l1", "sk_l2"])
    tmap[id(hs_loft)] = "HybridShapeLoft"

    r_line = SimpleNamespace(Construction=False, StartPoint=SimpleNamespace(_xy=(10.0, 35.0)), EndPoint=SimpleNamespace(_xy=(35.0, 10.0)))
    tmap[id(r_line)] = "Line2D"
    sk_stf = _make_sketch("sk_stf", [r_line])
    stf = SimpleNamespace(
        Name="Stiffener.1",
        Sketch=sk_stf,
        Thickness=SimpleNamespace(Value=4.0),
        IsSymmetric=True,
        IsFromTop=False,
    )
    tmap[id(stf)] = "Stiffener"

    t_rect = _make_rect_elems(5.0, 5.0)
    for e in t_rect:
        tmap[id(e)] = "Line2D"
    sk_tool = _make_sketch("sk_tool", t_rect)
    tool_pad = SimpleNamespace(
        Name="Pad.Tool",
        Sketch=sk_tool,
        FirstLimit=SimpleNamespace(LimitMode=0, Dimension=SimpleNamespace(Value=10.0)),
        IsSymmetric=False,
        DirectionOrientation=0,
    )
    tmap[id(tool_pad)] = "Pad"
    tool_body = SimpleNamespace(Name="ToolBody", Shapes=_Col([tool_pad]))
    comb = SimpleNamespace(Name="Remove.1", Body=tool_body)
    tmap[id(comb)] = "Remove"

    data = _export_with_shapes(
        monkeypatch,
        [loft_proxy, stf, comb],
        tmap,
        sk_frames={"sk_l2": ([0.0, 0.0, 30.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])},
        objects={"sk_l1": sk1, "sk_l2": sk2},
        hybrid_shapes={"Loft.1": hs_loft},
    )
    ir = data["ir"]
    assert data["gaps"] == []
    assert crosscad_ir.validate(ir).errors == []
    node_types = [n["type"] for n in ir["nodes"]]
    assert "loft" in node_types
    assert "rib" in node_types
    assert "combine" in node_types
    rib = next(n for n in ir["nodes"] if n["type"] == "rib")
    assert rib["thickness"] == pytest.approx(0.004)
    assert rib["symmetric"] is True
    assert "mode" not in rib
    tool_ext = next(n for n in ir["nodes"] if n["type"] == "extrude")
    assert tool_ext["merge_result"] is False
    comb_node = next(n for n in ir["nodes"] if n["type"] == "combine")
    assert comb_node["combine_type"] == "subtract"
