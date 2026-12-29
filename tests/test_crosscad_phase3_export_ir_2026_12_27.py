# -*- coding: utf-8 -*-
"""Offline tests for CrossCAD-IR Phase 3 (``catia_export_ir``, tool #172)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from catia_mcp.crosscad.exporter import (
    _classify_sketch_ref,
    _detect_axis_aligned_rectangle,
    _slug_id,
    export_part_to_ir,
)
from catia_mcp.results import CodedError
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.planner import PlannerTools


def test_export_ir_registration_and_no_session() -> None:
    srv = CATIAMCPServer(profile="full")
    all_names = list(srv._tool_router.keys())
    assert "catia_export_ir" in all_names
    assert len(all_names) == 177
    assert len(srv.planner_tools.get_tool_definitions()) == 4
    assert "catia_export_ir" in PlannerTools.NO_SESSION


def test_export_helpers_id_ref_and_rectangle() -> None:
    used: set[str] = set()
    id1 = _slug_id("凸台.1", "pad", 1, used)
    id2 = _slug_id("凸台.1", "pad", 2, used)
    assert id1 != id2
    assert id1[0].isalpha()

    ref_front = _classify_sketch_ref([0.0, 0.0, 0.015], [1, 0, 0], [0, 1, 0])
    assert ref_front == {"datum": "front", "offset": 0.015}

    ref_oblique = _classify_sketch_ref([0.01, 0.0, 0.0], [1, 0, 0], [0, 0.70710678, 0.70710678])
    assert "plane" in ref_oblique

    lines = [
        ([-40.0, -30.0], [40.0, -30.0]),
        ([40.0, -30.0], [40.0, 30.0]),
        ([40.0, 30.0], [-40.0, 30.0]),
        ([-40.0, 30.0], [-40.0, -30.0]),
    ]
    rect = _detect_axis_aligned_rectangle(lines)
    assert rect == {"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.08, "height": 0.06}


def test_export_ir_invalid_args_fail_cleanly() -> None:
    with pytest.raises(CodedError) as e1:
        export_part_to_ir(None, {}, {"schema_version": "bad-version"})
    assert e1.value.code == "EXPORT_INVALID_INPUT"

    with pytest.raises(CodedError) as e2:
        export_part_to_ir(None, {}, {"format": "tarball"})
    assert e2.value.code == "EXPORT_INVALID_INPUT"


def test_export_ir_mocked_com_and_package_output(tmp_path: Path) -> None:
    class _Col:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        @property
        def Count(self) -> int:
            return len(self._items)

        def Item(self, idx: int) -> Any:
            return self._items[idx - 1]

    class _Dim:
        def __init__(self, val: float) -> None:
            self.Value = val

    class _Limit:
        def __init__(self, mode: int, dim: float) -> None:
            self.LimitMode = mode
            self.Dimension = _Dim(dim)

    class _Pt:
        def __init__(self, xy: list[float]) -> None:
            self.xy = xy

    class _Line:
        def __init__(self, sp: list[float], ep: list[float]) -> None:
            self.StartPoint = _Pt(sp)
            self.EndPoint = _Pt(ep)
            self.Construction = False

    class _Sk:
        def __init__(self) -> None:
            self.Name = "base_sk"
            self.GeometricElements = _Col([
                _Line([-40, -30], [40, -30]),
                _Line([40, -30], [40, 30]),
                _Line([40, 30], [-40, 30]),
                _Line([-40, 30], [-40, -30]),
            ])

    class _Pad:
        def __init__(self) -> None:
            self.Name = "Pad.1"
            self.Sketch = _Sk()
            self.FirstLimit = _Limit(0, 20.0)
            self.IsSymmetric = False
            self.DirectionOrientation = 0

    class _Fillet:
        def __init__(self) -> None:
            self.Name = "Fillet.1"
            self.Radius = _Dim(3.0)
            self.ObjectsToFillet = _Col(["edge_ref_1"])

    class _Measurable:
        Length = 20.0

    class _SPA:
        def GetMeasurable(self, _ref: Any) -> _Measurable:
            return _Measurable()

    class _SysSvc:
        def Evaluate(self, _script: str, _lang: int, fn: str, args: list[Any]) -> Any:
            if fn == "cx_typename":
                obj = args[0]
                if isinstance(obj, _Pad):
                    return "Pad"
                if isinstance(obj, _Fillet):
                    return "ConstRadEdgeFillet"
                if isinstance(obj, _Line):
                    return "Line2D"
                return "Unknown"
            if fn == "catia_mcp_axis":
                return [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0]
            if fn == "cx_pt2d":
                return args[0].xy
            if fn == "cx_edge_pts":
                return [40.0, 30.0, 0.0, 40.0, 30.0, 10.0, 40.0, 30.0, 20.0]
            raise AssertionError(fn)

    class _Conn:
        app = type("App", (), {"SystemService": _SysSvc()})()
        active_document = type("Doc", (), {"GetWorkbench": lambda self, _w: _SPA()})()

        def ensure_connected(self) -> None:
            pass

        def get_active_part(self) -> Any:
            return type("Part", (), {"MainBody": type("Body", (), {"Shapes": _Col([_Pad(), _Fillet()])})()})()

    class _Tool:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
            return self._payload

    router = {
        "catia_get_inertia": _Tool({
            "ok": True,
            "data": {"volume_mm3": 95961.4, "area_mm2": 15100.0, "center_of_gravity_mm": {"x": 0, "y": 0, "z": 10}},
        }),
        "catia_get_extreme_point": _Tool({
            "ok": True,
            "data": {"box": {"min": {"x": -40, "y": -30, "z": 0}, "max": {"x": 40, "y": 30, "z": 20}}},
        }),
    }

    pkg_dir = tmp_path / "pkg"
    res = export_part_to_ir(_Conn(), router, {"output_path": str(pkg_dir), "format": "package"})
    assert res["ok"] is True
    assert res["data"]["validation"]["ok"] is True
    assert (pkg_dir / "manifest.json").is_file()
    assert (pkg_dir / "model.ir.json").is_file()
    assert (pkg_dir / "baseline.json").is_file()
    manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_schema"] == "crosscad-package/1"
    ir = json.loads((pkg_dir / "model.ir.json").read_text(encoding="utf-8"))
    assert ir["source_cad"] == "catia"
    assert ir["extrude_direction_basis"] == "sketch_frame"
    assert "extensions_used" not in ir
    assert ir["nodes"][-1]["edges"][0]["near"] == [0.04, 0.03, 0.01]


def test_lower_extrude_through_all_omits_depth() -> None:
    from catia_mcp.crosscad.lowering.extrude import lower_extrude

    ctx: dict[str, Any] = {
        "sketch_frames": {"s1": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]}},
        "sketch_datum_hints": {"s1": "front"},
        "extrude_direction_basis": "sketch_frame",
    }
    steps = lower_extrude(
        {"id": "p1", "type": "extrude", "sketch": "s1", "operation": "cut", "end": "through_all", "reversed": False},
        ctx,
    )
    assert steps[0]["tool"] == "catia_pocket"
    assert steps[0]["args"]["through_all"] is True
    assert "depth" not in steps[0]["args"]
