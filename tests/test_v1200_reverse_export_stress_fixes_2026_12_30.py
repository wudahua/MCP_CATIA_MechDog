# -*- coding: utf-8 -*-
"""Offline unit tests for v1.20.0 reverse-export stress-test fixes.

Covers:
1. ``_read_sketch_profile_m`` excludes ``sketch.CenterLine`` even when CATIA
   reports ``TypeName == "Line2D"`` and ``Construction == False``.
2. ``_export_body_shapes`` emits ``revolve.axis`` from ``sketch.CenterLine``
   endpoints (origin-aligned horizontal/vertical and offset/tilted axes),
   falling back to ``RevoluteAxis.DisplayName`` when ``CenterLine`` is absent.
3. ``_export_body_shapes`` exports ``chamfer.angle`` (rad) for non-45°
   ``Mode=1`` chamfers, omits ``angle`` for standard 45° chamfers, and exports
   ``chamfer.distance2`` (m) for unequal ``Mode=0`` two-distance chamfers.
4. Exported ``chamfer`` and ``revolve`` nodes pass ``crosscad_ir.validate()``
   and lower cleanly to ``catia_chamfer`` / ``catia_shaft``.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest
from crosscad_ir import validate as cx_validate

from catia_mcp.crosscad import exporter as exp
from catia_mcp.crosscad.lowering.dressup import lower_chamfer
from catia_mcp.crosscad.lowering.revolve import lower_revolve


class _FakeCollection:
    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)
        self.Count = len(self._items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


class _FakeLine2D:
    def __init__(
        self,
        name: str,
        sp: tuple[float, float],
        ep: tuple[float, float],
        *,
        construction: bool = False,
    ) -> None:
        self.Name = name
        self._type_name = "Line2D"
        self.Construction = construction
        self.StartPoint = SimpleNamespace(_pt=sp)
        self.EndPoint = SimpleNamespace(_pt=ep)


class _FakeParam:
    def __init__(self, value: float) -> None:
        self.Value = value


class _FakeRef:
    def __init__(self, mid_mm: list[float], length_mm: float) -> None:
        self._mid_mm = mid_mm
        self._length_mm = length_mm


class _FakeMeasurable:
    def __init__(self, mid_mm: list[float], length_mm: float) -> None:
        self._mid_mm = mid_mm
        self.Length = length_mm
        self._edge_pts = [0.0, 0.0, 0.0, *mid_mm, 0.0, 0.0, 0.0]


class _FakeSpa:
    def GetMeasurable(self, ref: _FakeRef) -> _FakeMeasurable:
        return _FakeMeasurable(ref._mid_mm, ref._length_mm)


class _FakeSystemService:
    def Evaluate(self, _src: str, _lang: int, fn: str, args: list[Any]) -> Any:
        if fn == "cx_typename":
            return getattr(args[0], "_type_name", "Unknown")
        if fn == "cx_pt2d":
            return list(args[0]._pt)
        if fn == "cx_is_centerline":
            sk, g = args
            cl = getattr(sk, "CenterLine", None)
            if cl is None:
                return False
            return bool(g is cl or (cl.Name and cl.Name == getattr(g, "Name", "")))
        if fn == "cx_centerline_pts":
            sk = args[0]
            cl = getattr(sk, "CenterLine", None)
            if cl is None:
                return []
            sp = cl.StartPoint._pt
            ep = cl.EndPoint._pt
            return [sp[0], sp[1], ep[0], ep[1]]
        if fn == "cx_edge_pts":
            return list(args[0]._edge_pts)
        raise ValueError(f"Unhandled VB helper: {fn}")


class _FakeApp:
    def __init__(self) -> None:
        self.SystemService = _FakeSystemService()


def _make_ctx() -> dict[str, Any]:
    return {
        "nodes": [],
        "warnings": [],
        "gaps": [],
        "used_ids": set(),
        "sketch_name_to_id": {},
        "sketch_frames": {},
        "name_to_node_id": {},
        "schema_version": "crosscad-ir/1.4",
    }


def test_read_sketch_profile_excludes_non_construction_centerline() -> None:
    app = _FakeApp()
    axis_line = _FakeLine2D("CenterLine.1", (-50.0, 0.0), (80.0, 0.0), construction=False)
    l1 = _FakeLine2D("Line.1", (0.0, 10.0), (20.0, 10.0))
    l2 = _FakeLine2D("Line.2", (20.0, 10.0), (20.0, 30.0))
    l3 = _FakeLine2D("Line.3", (20.0, 30.0), (0.0, 30.0))
    l4 = _FakeLine2D("Line.4", (0.0, 30.0), (0.0, 10.0))
    sketch = SimpleNamespace(
        Name="sk_rev",
        CenterLine=axis_line,
        GeometricElements=_FakeCollection([l1, l2, l3, l4, axis_line]),
    )

    entities, warns = exp._read_sketch_profile_m(app, sketch)
    assert warns == []
    assert len(entities) == 1
    assert entities[0]["kind"] == "rectangle"
    assert entities[0]["width"] == pytest.approx(0.02)
    assert entities[0]["height"] == pytest.approx(0.02)


def test_read_sketch_profile_excludes_centerline_via_name_fallback() -> None:
    class _FailingVBApp:
        class _SS:
            def Evaluate(self, _src: str, _lang: int, fn: str, args: list[Any]) -> Any:
                if fn == "cx_is_centerline":
                    raise RuntimeError("VB evaluate unavailable")
                if fn == "cx_typename":
                    return getattr(args[0], "_type_name", "Unknown")
                if fn == "cx_pt2d":
                    return list(args[0]._pt)
                raise ValueError(fn)

        SystemService = _SS()

    axis_in_ge = _FakeLine2D("Line.Axis", (-10.0, 0.0), (40.0, 0.0), construction=False)
    axis_ref = _FakeLine2D("Line.Axis", (-10.0, 0.0), (40.0, 0.0), construction=False)
    prof_line = _FakeLine2D("Line.Prof", (0.0, 5.0), (10.0, 5.0))
    sketch = SimpleNamespace(
        Name="sk_rev",
        CenterLine=axis_ref,
        GeometricElements=_FakeCollection([prof_line, axis_in_ge]),
    )

    entities, _ = exp._read_sketch_profile_m(_FailingVBApp(), sketch)
    assert len(entities) == 1
    assert entities[0]["kind"] == "line"
    assert entities[0]["y1"] == pytest.approx(0.005)


@pytest.mark.parametrize(
    ("cl_pts", "expected_axis"),
    [
        ((-50.0, 0.0, 80.0, 0.0), {"x1": -0.05, "y1": 0.0, "x2": 0.08, "y2": 0.0}),
        ((0.0, -10.0, 0.0, 40.0), {"x1": 0.0, "y1": -0.01, "x2": 0.0, "y2": 0.04}),
        ((10.0, 20.0, 40.0, 60.0), {"x1": 0.01, "y1": 0.02, "x2": 0.04, "y2": 0.06}),
    ],
)
def test_export_revolve_uses_sketch_centerline_axis(
    monkeypatch: pytest.MonkeyPatch,
    cl_pts: tuple[float, float, float, float],
    expected_axis: dict[str, float],
) -> None:
    app = _FakeApp()
    axis_line = _FakeLine2D("CenterLine.1", cl_pts[:2], cl_pts[2:], construction=False)
    l1 = _FakeLine2D("Line.1", (0.0, 10.0), (10.0, 10.0))
    l2 = _FakeLine2D("Line.2", (10.0, 10.0), (10.0, 20.0))
    l3 = _FakeLine2D("Line.3", (10.0, 20.0), (0.0, 20.0))
    l4 = _FakeLine2D("Line.4", (0.0, 20.0), (0.0, 10.0))
    sk = SimpleNamespace(
        Name="sk_rev",
        CenterLine=axis_line,
        GeometricElements=_FakeCollection([l1, l2, l3, l4, axis_line]),
    )
    shaft = SimpleNamespace(
        Name="Shaft.1",
        _type_name="Shaft",
        Sketch=sk,
        FirstAngle=_FakeParam(360.0),
        RevoluteAxis=SimpleNamespace(DisplayName="ignored"),
    )
    body = SimpleNamespace(Shapes=_FakeCollection([shaft]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    sk_node, rev_node = ctx["nodes"]
    assert sk_node["profile"] == [{"kind": "rectangle", "cx": 0.005, "cy": 0.015, "width": 0.01, "height": 0.01}]
    assert rev_node["type"] == "revolve"
    assert rev_node["axis"] == expected_axis

    doc = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": ctx["nodes"],
    }
    res = cx_validate(doc)
    assert res.errors == []

    lowered = lower_revolve(rev_node, {"sketch_frames": ctx["sketch_frames"]})
    assert lowered[0]["tool"] == "catia_shaft"
    if cl_pts == (-50.0, 0.0, 80.0, 0.0):
        assert lowered[0]["args"]["axis"] == "horizontal"
    elif cl_pts == (0.0, -10.0, 0.0, 40.0):
        assert lowered[0]["args"]["axis"] == "vertical"
    else:
        assert lowered[0]["args"]["axis_point"] == [10.0, 20.0, 0.0]
        assert lowered[0]["args"]["axis_vector"] == [0.6, 0.8, 0.0]


def test_export_revolve_falls_back_when_centerline_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    l1 = _FakeLine2D("Line.1", (0.0, 5.0), (5.0, 5.0))
    l2 = _FakeLine2D("Line.2", (5.0, 5.0), (5.0, 10.0))
    l3 = _FakeLine2D("Line.3", (5.0, 10.0), (0.0, 10.0))
    l4 = _FakeLine2D("Line.4", (0.0, 10.0), (0.0, 5.0))
    sk = SimpleNamespace(Name="sk_v", GeometricElements=_FakeCollection([l1, l2, l3, l4]))
    groove = SimpleNamespace(
        Name="Groove.1",
        _type_name="Groove",
        Sketch=sk,
        FirstAngle=_FakeParam(360.0),
        RevoluteAxis=SimpleNamespace(DisplayName="V Direction"),
    )
    body = SimpleNamespace(Shapes=_FakeCollection([groove]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    assert ctx["nodes"][1]["axis"] == {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.05}


def test_export_chamfer_mode1_angle_and_mode0_distance2() -> None:
    app = _FakeApp()
    ref = _FakeRef([-6.0, 0.0, -7.0], 37.699112)
    ch_30 = SimpleNamespace(
        Name="Chamfer.30",
        _type_name="Chamfer",
        Mode=1,
        Length1=_FakeParam(3.0),
        Angle=_FakeParam(30.0),
        Propagation=1,
        ElementsToChamfer=_FakeCollection([ref]),
    )
    ch_45 = SimpleNamespace(
        Name="Chamfer.45",
        _type_name="Chamfer",
        Mode=1,
        Length1=_FakeParam(2.0),
        Angle=_FakeParam(45.0),
        Propagation=1,
        ElementsToChamfer=_FakeCollection([ref]),
    )
    ch_2d = SimpleNamespace(
        Name="Chamfer.2D",
        _type_name="Chamfer",
        Mode=0,
        Length1=_FakeParam(4.0),
        Length2=_FakeParam(2.5),
        Propagation=0,
        ElementsToChamfer=_FakeCollection([ref]),
    )
    ch_2d_eq = SimpleNamespace(
        Name="Chamfer.2DEq",
        _type_name="Chamfer",
        Mode=0,
        Length1=_FakeParam(2.0),
        Length2=_FakeParam(2.0),
        Propagation=1,
        ElementsToChamfer=_FakeCollection([ref]),
    )
    body = SimpleNamespace(Shapes=_FakeCollection([ch_30, ch_45, ch_2d, ch_2d_eq]))

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    n30, n45, n2d, n2d_eq = ctx["nodes"]

    assert n30["distance"] == pytest.approx(0.003)
    assert n30["angle"] == pytest.approx(round(math.radians(30.0), 9))
    assert "distance2" not in n30

    assert n45["distance"] == pytest.approx(0.002)
    assert "angle" not in n45
    assert "distance2" not in n45

    assert n2d["distance"] == pytest.approx(0.004)
    assert n2d["distance2"] == pytest.approx(0.0025)
    assert n2d["propagate_tangent"] is True
    assert "angle" not in n2d

    assert n2d_eq["distance"] == pytest.approx(0.002)
    assert "distance2" not in n2d_eq

    low_30 = lower_chamfer(n30, {})
    assert low_30[0]["tool"] == "catia_chamfer"
    assert low_30[0]["args"]["length"] == pytest.approx(3.0)
    assert low_30[0]["args"]["angle"] == pytest.approx(30.0)

    low_2d = lower_chamfer(n2d, {})
    assert low_2d[0]["tool"] == "catia_chamfer"
    assert low_2d[0]["args"]["length"] == pytest.approx(4.0)
    assert low_2d[0]["args"]["length2"] == pytest.approx(2.5)
    assert low_2d[0]["args"]["propagation"] == "tangency"


def _make_rect_sketch(name: str = "sk_rect") -> SimpleNamespace:
    l1 = _FakeLine2D("Line.1", (0.0, 0.0), (10.0, 0.0))
    l2 = _FakeLine2D("Line.2", (10.0, 0.0), (10.0, 10.0))
    l3 = _FakeLine2D("Line.3", (10.0, 10.0), (0.0, 10.0))
    l4 = _FakeLine2D("Line.4", (0.0, 10.0), (0.0, 0.0))
    return SimpleNamespace(Name=name, GeometricElements=_FakeCollection([l1, l2, l3, l4]))


def _make_extrude(
    name: str,
    vb_type: str,
    sk: SimpleNamespace,
    dim1: float,
    dim2: float,
    *,
    is_sym: bool = False,
    dir_ori: int = 0,
    sl_mode: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        Name=name,
        _type_name=vb_type,
        Sketch=sk,
        FirstLimit=SimpleNamespace(LimitMode=0, Dimension=_FakeParam(dim1)),
        SecondLimit=SimpleNamespace(LimitMode=sl_mode, Dimension=_FakeParam(dim2)),
        IsSymmetric=is_sym,
        DirectionOrientation=dir_ori,
    )


def test_export_extrude_second_limit_equal_symmetric(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    sk = _make_rect_sketch("sk_sym2")
    pkt = _make_extrude("Pocket.1", "Pocket", sk, 11.8, 11.8, is_sym=False, dir_ori=0)
    body = SimpleNamespace(Shapes=_FakeCollection([pkt]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    node = ctx["nodes"][1]
    assert node["end"] == "mid_plane"
    assert node["depth"] == pytest.approx(0.0236)
    assert node["reversed"] is False

    doc = {
        "schema_version": "crosscad-ir/1.4",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": ctx["nodes"],
    }
    assert cx_validate(doc).errors == []


def test_export_extrude_second_limit_only_flips_direction(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    sk = _make_rect_sketch("sk_rev2")
    pad = _make_extrude("Pad.1", "Pad", sk, 0.0, 15.0, is_sym=False, dir_ori=0)
    body = SimpleNamespace(Shapes=_FakeCollection([pad]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    node = ctx["nodes"][1]
    assert node["end"] == "blind"
    assert node["depth"] == pytest.approx(0.015)
    assert node["reversed"] is True


def test_export_extrude_asymmetric_second_limit_emits_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    sk = _make_rect_sketch("sk_asym")
    pkt = _make_extrude("Pocket.Asym", "Pocket", sk, 10.0, 4.0, is_sym=False, dir_ori=0)
    body = SimpleNamespace(Shapes=_FakeCollection([pkt]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert len(ctx["gaps"]) == 1
    assert ctx["gaps"][0]["code"] == "EXTRUDE_ASYMMETRIC_SECOND_LIMIT"
    assert all(n["type"] != "extrude" for n in ctx["nodes"])


def test_export_extrude_one_sided_blind_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _FakeApp()
    sk = _make_rect_sketch("sk_one")
    pad = _make_extrude("Pad.One", "Pad", sk, 12.0, 0.0, is_sym=False, dir_ori=1)
    body = SimpleNamespace(Shapes=_FakeCollection([pad]))
    monkeypatch.setattr(exp, "read_absolute_axes", lambda _a, _s: [([0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0])])

    ctx = _make_ctx()
    exp._export_body_shapes(app, SimpleNamespace(), _FakeSpa(), body, ctx)
    assert ctx["gaps"] == []
    node = ctx["nodes"][1]
    assert node["end"] == "blind"
    assert node["depth"] == pytest.approx(0.012)
    assert node["reversed"] is True


def test_symmetric_pocket_auto_flip_false_still_cuts_opposite_half() -> None:
    """Mid-plane cut requests BOTH sides; primary side air must check opposite half."""
    import json

    from catia_mcp.tools.part_design.sketch_features import PartDesignSketchFeaturesMixin

    class _FakePocket:
        def __init__(self) -> None:
            self.Name = "Pocket.Sym"
            self.DirectionOrientation = 0
            self.FirstLimit = SimpleNamespace(LimitMode=0)

    class _FakeSF:
        def __init__(self) -> None:
            self.created: list[_FakePocket] = []

        def AddNewPocket(self, _sketch: Any, _half: float) -> _FakePocket:
            p = _FakePocket()
            self.created.append(p)
            return p

    sf = _FakeSF()
    part = SimpleNamespace(ShapeFactory=sf, InWorkObject=None)
    body = SimpleNamespace(Name="PartBody")
    volumes = [1000.0]

    class _Harness(PartDesignSketchFeaturesMixin):
        def __init__(self) -> None:
            self.conn = SimpleNamespace(
                ensure_connected=lambda: None,
                get_active_part=lambda: part,
                refresh_display=lambda: None,
            )

        def _prepare_body(self, _part: Any) -> Any:
            return body

        def _insert_plan(self, _part: Any, _body: Any, _after: Any) -> None:
            return None

        def _get_last_sketch(self, _name: Any) -> Any:
            return SimpleNamespace(Name="sk_cav")

        def _refuse_open_curves(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def _open_tolerance(self, _args: Any) -> float:
            return 0.01

        def _volume_probe(self, _part: Any, _body: Any) -> tuple[float, str]:
            return volumes[0], ""

        def _update_placed(self, _part: Any, feat: _FakePocket, _insert: Any) -> None:
            # Primary DirectionOrientation==1 cuts air; opposite (0) cuts 120 mm³.
            volumes[0] = 880.0 if feat.DirectionOrientation == 0 else 1000.0
            return None

        def _settle(self, _part: Any, _body: Any, before: float, expect: str) -> tuple[float, bool]:
            assert expect == "subtract"
            return volumes[0], volumes[0] < before

        def _body_volume_mm3(self, _part: Any, _body: Any) -> float:
            return volumes[0]

        def _pocket_extent(self, _through: bool, depth: float, sym: bool) -> str:
            return f"mid_plane {depth}" if sym else f"{depth}"

        def _pocket_area_note(self, *_args: Any) -> str:
            return ""

    h = _Harness()
    raw = h._pocket({
        "depth": 23.6,
        "direction": "reverse",
        "symmetric": True,
        "auto_flip": False,
    })
    res = json.loads(raw) if isinstance(raw, str) else raw
    assert res["ok"] is True
    assert res["data"]["mirror"] is None
    assert res["data"]["removed_mm3"] == pytest.approx(120.0)
    assert len(sf.created) == 1
    assert sf.created[0].DirectionOrientation == 0


