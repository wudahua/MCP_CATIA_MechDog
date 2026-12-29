# -*- coding: utf-8 -*-
"""Offline unit tests for v1.12.0 engineering fixes.

Covers:
  * ``_batch_edge_sweep`` parsing, construction filtering parity, length
    validation, and graceful fallback to Python ``_edge_table``.
  * ``audit_assembly_records`` nested path preservation vs flat assemblies.
  * ``_plan_closeup_visibility`` and mocked ``_capture_interference_closeups``
    for 2-instance shared sub-assemblies (isolates the colliding instance and
    restores Show/NoShow and RGB in ``finally``).
  * ``_project_point_onto_plane`` exact orthogonal projection for 5° / 15°
    drafted face centroids.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from catia_mcp.assembly_audit import audit_assembly_records
from catia_mcp.crosscad.exporter import _project_point_onto_plane
from catia_mcp.tools.assembly.audit import AssemblyAuditMixin, _plan_closeup_visibility
from catia_mcp.tools.part_design.dressup_anchors import _batch_edge_sweep, _valid_edge_length


class _FakeSel:
    def __init__(self, count: int) -> None:
        self.Count = count


class _FakeSysService:
    def __init__(self, payload: Any = None, error: Exception | None = None) -> None:
        self._payload = payload
        self._error = error

    def Evaluate(self, _src: str, _lang: int, _fn: str, _args: list[Any]) -> Any:
        if self._error is not None:
            raise self._error
        return self._payload


class _FakeApp:
    def __init__(self, payload: Any = None, error: Exception | None = None) -> None:
        self.SystemService = _FakeSysService(payload=payload, error=error)


def test_batch_edge_sweep_parsing_and_validation() -> None:
    nls_1 = "Selection_REdge:(Edge:(Face:(Brp:(Pad.1;1);None:());Face:(Brp:(Pad.1;2);None:())))"
    nls_2 = "Selection_REdge:(Edge:(Face:(Brp:(Hole.1;1);None:())))"
    payload = [
        5,  # raw_total (includes 3 filtered construction edges)
        2,  # kept
        "Line",
        nls_1,
        40.0,
        "Circle",
        nls_2,
        2e7,  # invalid SPA placeholder (> 1e5) -> None
    ]
    res = _batch_edge_sweep(_FakeApp(payload), _FakeSel(5), object(), read_lengths=True)
    assert res is not None
    raw_total, rows = res
    assert raw_total == 5
    assert len(rows) == 2
    assert rows[0]["name"] == "Edge.1"
    assert rows[0]["type"] == "Line"
    assert rows[0]["bounded_by"] == ["Pad.1;1", "Pad.1;2"]
    assert rows[0]["length"] == pytest.approx(40.0)
    assert rows[0]["fingerprint"] == "L40.0000|Pad.1;1|Pad.1;2"

    assert rows[1]["name"] == "Edge.2"
    assert rows[1]["length"] is None
    assert rows[1]["fingerprint"] == "L?|Hole.1;1"

    assert _valid_edge_length(0.0) is None
    assert _valid_edge_length(-1.0) is None
    assert _valid_edge_length(1e6) is None
    assert _valid_edge_length(12.5) == pytest.approx(12.5)


def test_batch_edge_sweep_graceful_fallback() -> None:
    assert _batch_edge_sweep(None, _FakeSel(3), object()) is None
    assert _batch_edge_sweep(_FakeApp(error=RuntimeError("CATScript disabled")), _FakeSel(3), object()) is None
    assert _batch_edge_sweep(_FakeApp([1]), _FakeSel(1), object()) is None
    assert _batch_edge_sweep(_FakeApp([]), _FakeSel(0), object()) == (0, [])


def test_audit_assembly_records_preserves_nested_paths_only() -> None:
    records = [
        {
            "name": "Pin.1",
            "path": "Sub.1/Pin.1",
            "part_number": "Pin",
            "volume_mm3": 100.0,
            "bbox": {"min": {"x": 0, "y": 0, "z": 0}, "max": {"x": 10, "y": 10, "z": 10}},
        },
        {
            "name": "Pin.1",
            "path": "Sub.2/Pin.1",
            "part_number": "Pin",
            "volume_mm3": 100.0,
            "bbox": {"min": {"x": 50, "y": 0, "z": 0}, "max": {"x": 60, "y": 10, "z": 10}},
        },
        {
            "name": "Base.1",
            "path": "Base.1",
            "part_number": "Base",
            "volume_mm3": 200.0,
            "bbox": {"min": {"x": 55, "y": 0, "z": 0}, "max": {"x": 70, "y": 10, "z": 10}},
        },
    ]
    report = audit_assembly_records(records, verify_overlaps=False)
    assert report["issues"]
    pair = report["issues"][0]["pair"]
    assert set(pair) == {"Sub.2/Pin.1", "Base.1"}
    pin_bom = next(row for row in report["bom"] if row["part_number"] == "Pin")
    assert pin_bom["instances"] == ["Sub.1/Pin.1", "Sub.2/Pin.1"]
    base_bom = next(row for row in report["bom"] if row["part_number"] == "Base")
    assert base_bom["instances"] == ["Base.1"]


def test_plan_closeup_visibility_nested_shared_subassembly() -> None:
    top_names = ["Sub.1", "Sub.2", "Base.1"]
    leaf_paths = ["Sub.1/Pin.1", "Sub.1/Washer.1", "Sub.2/Pin.1", "Sub.2/Washer.1", "Base.1"]
    plan = _plan_closeup_visibility(top_names, leaf_paths, ("Sub.2/Pin.1", "Base.1"))
    assert plan["hide_tops"] == ["Sub.1"]
    assert set(plan["keep_tops"]) == {"Sub.2", "Base.1"}
    assert plan["hide_inner_leaves"] == ["Sub.2/Washer.1"]
    assert plan["show_leaves"] == ["Sub.2/Pin.1", "Base.1"]


def test_capture_interference_closeups_nested_restores_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ops: list[tuple[str, str, Any]] = []

    class _Prod:
        def __init__(self, name: str, children: list[_Prod] | None = None) -> None:
            self.Name = name
            self._children = children or []
            self.Products = _ProdList(self._children)

    class _ProdList:
        def __init__(self, items: list[_Prod]) -> None:
            self._items = items
            self.Count = len(items)

        def Item(self, idx: int) -> _Prod:
            return self._items[idx - 1]

    class _VisProps:
        def __init__(self, sel: _Sel) -> None:
            self._sel = sel
            self.show: dict[str, int] = {}
            self.rgb: dict[str, tuple[int, int, int]] = {}

        def GetShow(self) -> tuple[int, int]:
            nm = self._sel.current.Name if self._sel.current else ""
            return (0, self.show.get(nm, 0))

        def SetShow(self, code: int) -> None:
            key = self._sel.current.Name if self._sel.current else ""
            self.show[key] = code
            ops.append(("show", key, code))

        def GetRealColor(self, *args: Any) -> tuple[int, int, int, int]:
            return (0, 120, 130, 140)

        def SetRealColor(self, r: int, g: int, b: int, _inh: int) -> None:
            key = self._sel.current.Name if self._sel.current else ""
            self.rgb[key] = (r, g, b)
            ops.append(("rgb", key, (r, g, b)))

    class _Sel:
        def __init__(self) -> None:
            self.current: Any = None
            self.VisProperties = _VisProps(self)

        def Clear(self) -> None:
            self.current = None

        def Add(self, obj: Any) -> None:
            self.current = obj

    class _Doc:
        def __init__(self) -> None:
            self.Selection = _Sel()

    sub1_pin = _Prod("Pin.1")
    sub1_w = _Prod("Washer.1")
    sub2_pin = _Prod("Pin.1")
    sub2_w = _Prod("Washer.1")
    sub1 = _Prod("Sub.1", [sub1_pin, sub1_w])
    sub2 = _Prod("Sub.2", [sub2_pin, sub2_w])
    base = _Prod("Base.1")
    root = _Prod("Top", [sub1, sub2, base])
    doc = _Doc()

    class _FakeConn:
        def __init__(self) -> None:
            self.app = None

    class _FakeExporter:
        def __init__(self, _conn: Any) -> None:
            pass

        def _screenshot(self, path: str, **_kw: Any) -> None:
            Path(path).write_bytes(b"fake-jpg")

    import catia_mcp.tools.export as export_mod

    monkeypatch.setattr(export_mod, "ExportTools", _FakeExporter)

    mixin = AssemblyAuditMixin()
    mixin.conn = _FakeConn()  # type: ignore[attr-defined]
    report = {
        "issues": [
            {
                "pair": ["Sub.2/Pin.1", "Base.1"],
                "status": "true_interference",
                "penetration_depth_mm": 1.25,
            }
        ]
    }
    captured = mixin._capture_interference_closeups(doc, root, report, str(tmp_path), top_k=1)
    assert len(captured) == 1
    assert captured[0]["pair"] == ["Sub.2/Pin.1", "Base.1"]
    assert Path(captured[0]["image_path"]).is_file()
    # Sub.1 must be hidden at top level, and RGB colors must be restored at the end
    assert ("show", "Sub.1", 1) in ops
    assert ("rgb", "Pin.1", (229, 57, 53)) in ops
    assert ("rgb", "Base.1", (30, 136, 229)) in ops
    assert doc.Selection.VisProperties.show.get("Sub.1") == 0
    assert doc.Selection.VisProperties.rgb.get("Pin.1") == (120, 130, 140)
    assert doc.Selection.VisProperties.rgb.get("Base.1") == (120, 130, 140)


def test_project_point_onto_plane_draft_angles() -> None:
    # 5-degree tilted face centroid on +X plane x=20 mm
    p5 = [18.718389, 0.0, 14.648878]
    proj5 = _project_point_onto_plane(p5, [20.0, -20.0, 0.0], [1.0, 0.0, 0.0])
    assert proj5 == pytest.approx([20.0, 0.0, 14.648878], abs=1e-9)

    # 15-degree tilted face centroid on -Y plane y=-20 mm
    p15 = [0.0, -16.15, 13.8]
    proj15 = _project_point_onto_plane(p15, [0.0, -20.0, 0.0], [0.0, -1.0, 0.0])
    assert proj15 == pytest.approx([0.0, -20.0, 13.8], abs=1e-9)

    # Degenerate normal leaves point unchanged
    assert _project_point_onto_plane([1.0, 2.0, 3.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]) == [
        1.0,
        2.0,
        3.0,
    ]
