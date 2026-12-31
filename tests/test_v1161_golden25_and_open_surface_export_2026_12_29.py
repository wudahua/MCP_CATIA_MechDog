# -*- coding: utf-8 -*-
"""Offline tests for golden_suite 25 scenarios and Profile 1.3 open surface_offset export."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from crosscad_ir import validate as cx_validate

from catia_mcp.crosscad import exporter

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_golden():
    spec = importlib.util.spec_from_file_location("golden_suite_25", REPO_ROOT / "scripts" / "golden_suite.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_golden_suite_has_25_scenarios() -> None:
    gs = _load_golden()
    assert len(gs.SCENARIOS) >= 25
    names = [nm for nm, _fn in gs.SCENARIOS]
    for req in (
        "23_l4_cold_start_atomic_batch_and_conflict_guard",
        "24_nonrect_surface_planar_offset_and_export_roundtrip",
        "25_nested_subasm_6dof_probe_and_l4_edit",
    ):
        assert req in names


def test_build_open_surface_offset_node_sign() -> None:
    n_pos = exporter._build_open_surface_offset_node(
        "sf_off", "sf_1", 5.0, [0.0, 0.0, 0.0], [0.0, 0.0, 5.0], [0.0, 0.0, 1.0]
    )
    assert n_pos == {
        "id": "sf_off",
        "type": "surface_offset",
        "surface": "sf_1",
        "distance": 0.005,
        "reversed": False,
        "closed": False,
    }
    assert "reverse" not in n_pos

    n_neg = exporter._build_open_surface_offset_node(
        "sf_off", "sf_1", 12.0, [0.0, 0.0, 0.0], [0.0, 0.0, -12.0], [0.0, 0.0, 1.0]
    )
    assert n_neg["reversed"] is True
    assert "reverse" not in n_neg
    assert n_neg["distance"] == pytest.approx(0.012)
    assert n_neg["closed"] is False


class _FakeVal:
    def __init__(self, v: float) -> None:
        self.Value = v


class _FakeRef:
    def __init__(self, name: str) -> None:
        self.DisplayName = name
        self.Name = name


class _FakeShape:
    def __init__(self, name: str, vb_type: str, **attrs) -> None:
        self.Name = name
        self._vb_type = vb_type
        for k, v in attrs.items():
            setattr(self, k, v)

    def GetCuttingElem(self, idx: int):
        assert idx == 1
        return self._cutter


class _FakeCollection:
    def __init__(self, items: list) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int):
        return self._items[idx - 1]


class _FakeMeas:
    def __init__(self, area_m2: float, cog_mm: list[float], plane_info: list[float] | None = None) -> None:
        self.Area = area_m2
        self._cog = cog_mm
        self._plane = plane_info or []


class _FakePart:
    def __init__(self, shapes: list[_FakeShape]) -> None:
        hb = type("HB", (), {"Name": "GSD_Set", "HybridShapes": _FakeCollection(shapes)})()
        self.HybridBodies = _FakeCollection([hb])
        self.MainBody = type("MB", (), {"Shapes": _FakeCollection([])})()

    def CreateReferenceFromObject(self, obj):
        return obj

    def FindObjectByName(self, name: str):
        return _FakeRef(name)


class _FakeSpa:
    def __init__(self, meas_map: dict[str, _FakeMeas]) -> None:
        self._map = meas_map

    def GetMeasurable(self, obj):
        return self._map[obj.Name]


def _fake_vb_eval(_app, fn: str, args: list):
    if fn == "cx_typename":
        return args[0]._vb_type
    if fn == "cx_cog":
        return args[0]._cog
    if fn == "cx_plane_info":
        return args[0]._plane
    raise AssertionError(f"Unexpected _vb_eval call: {fn}")


def test_export_gsd_open_surfaces_extrude_rect_and_validates_13() -> None:
    sf1 = _FakeShape(
        "sf_1",
        "HybridShapeExtrude",
        BeginOffset=_FakeVal(40.0),
        EndOffset=_FakeVal(0.0),
    )
    sf_off = _FakeShape(
        "sf_off",
        "HybridShapeOffset",
        OffsetValue=_FakeVal(5.0),
        OffsetedObject=_FakeRef("sf_1"),
    )
    part = _FakePart([sf1, sf_off])
    spa = _FakeSpa({
        "sf_1": _FakeMeas(0.0016, [0.0, 0.0, 0.0], [-20.0, -20.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]),
        "sf_off": _FakeMeas(0.0016, [0.0, 0.0, 5.0]),
    })
    ctx = {
        "nodes": [],
        "gaps": [],
        "used_ids": set(),
        "name_to_node_id": {},
        "sketch_frames": {},
        "schema_version": "crosscad-ir/1.1",
    }
    with patch.object(exporter, "_vb_eval", side_effect=_fake_vb_eval):
        exporter._export_gsd_open_surfaces(None, part, spa, ctx)

    assert ctx["gaps"] == []
    assert ctx["schema_version"] == "crosscad-ir/1.3"
    assert ctx["open_surface_baseline"]["surface_area_m2"] == pytest.approx(0.0016)
    graph = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": ctx["nodes"],
    }
    rep = cx_validate(graph, profile="1.3")
    assert rep.ok is True, rep.to_dict()
    assert rep.errors == []
    assert [n["type"] for n in ctx["nodes"]] == ["sketch", "surface_planar", "surface_offset"]
    assert ctx["nodes"][2]["closed"] is False
    assert ctx["nodes"][2]["distance"] == pytest.approx(0.005)


def test_export_gsd_open_surfaces_split_sketch_and_validates_13() -> None:
    sf1 = _FakeShape("sf_1", "HybridShapeSplit", _cutter=_FakeRef("sk_sf"))
    sf_off = _FakeShape(
        "sf_off",
        "HybridShapeOffset",
        OffsetValue=_FakeVal(12.0),
        OffsetedObject=_FakeRef("sf_1"),
    )
    part = _FakePart([sf1, sf_off])
    spa = _FakeSpa({
        "sf_1": _FakeMeas(0.0028274334, [0.0, 0.0, 0.0]),
        "sf_off": _FakeMeas(0.0028274334, [0.0, 0.0, 12.0]),
    })
    ctx = {
        "nodes": [],
        "gaps": [],
        "used_ids": set(),
        "name_to_node_id": {},
        "sketch_frames": {},
        "schema_version": "crosscad-ir/1.1",
    }

    def _fake_export_sk(_app, _sk, _idx, c):
        c["nodes"].append({
            "id": "sk_sf",
            "type": "sketch",
            "ref": {"datum": "front", "offset": 0.0},
            "frame": {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]},
            "profile": [{"kind": "circle", "cx": 0.0, "cy": 0.0, "diameter": 0.06}],
        })
        c["sketch_frames"]["sk_sf"] = {"origin": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
        return "sk_sf", None

    with patch.object(exporter, "_vb_eval", side_effect=_fake_vb_eval), patch.object(
        exporter, "_export_sketch_node", side_effect=_fake_export_sk
    ):
        exporter._export_gsd_open_surfaces(None, part, spa, ctx)

    assert ctx["gaps"] == []
    assert ctx["schema_version"] == "crosscad-ir/1.3"
    graph = {
        "schema_version": "crosscad-ir/1.3",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": ctx["nodes"],
    }
    rep = cx_validate(graph, profile="1.3")
    assert rep.ok is True, rep.to_dict()
    assert [n["type"] for n in ctx["nodes"]] == ["sketch", "surface_planar", "surface_offset"]
    assert ctx["nodes"][2]["distance"] == pytest.approx(0.012)
