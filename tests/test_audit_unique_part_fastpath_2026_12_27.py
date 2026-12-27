# -*- coding: utf-8 -*-
"""Offline tests for v0.8.1 unique-part single-export broadphase + mesh cache unification."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.assembly.audit import _bbox_from_transformed_verts, _unique_verts
from catia_mcp.tools.measurement import MeasurementTools


def _write_box_stl(path: Path, x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> None:
    """Write a 12-triangle binary STL for an axis-aligned box."""
    v = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3),
        (1, 2, 6), (1, 6, 5),
    ]
    with open(path, "wb") as fh:
        fh.write(b"unit test box stl".ljust(80, b"\0"))
        fh.write(struct.pack("<I", len(faces)))
        for i0, i1, i2 in faces:
            fh.write(struct.pack("<fff", 0.0, 0.0, 1.0))
            for idx in (i0, i1, i2):
                fh.write(struct.pack("<fff", *v[idx]))
            fh.write(struct.pack("<H", 0))


class _FakePosition:
    def __init__(self, comps: list[float]) -> None:
        self._comps = comps

    def GetComponents(self, arr: list[float]) -> list[float]:
        return list(self._comps)


class _FakeDoc:
    def __init__(self, name: str, full_name: str, saved: bool = True) -> None:
        self.Name = name
        self.FullName = full_name
        self.Saved = saved

    def Activate(self) -> None:
        pass


class _FakeCollection:
    def __init__(self, items: list[object]) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> object:
        return self._items[idx - 1]


class _FakeChild:
    def __init__(self, name: str, doc: _FakeDoc, comps: list[float]) -> None:
        self.Name = name
        self.ReferenceProduct = SimpleNamespace(Parent=doc)
        self.Position = _FakePosition(comps)
        self.Products = _FakeCollection([])


def _rot_z_comps(deg: float, tx: float, ty: float, tz: float) -> list[float]:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return [c, s, 0.0, -s, c, 0.0, 0.0, 0.0, 1.0, tx, ty, tz]


def _make_assembly_env(tmp_path: Path, *, saved: bool = True, n_per_part: int = 6):
    p1 = tmp_path / "PartA.CATPart"
    p2 = tmp_path / "PartB.CATPart"
    p1.write_bytes(b"catpart-a")
    p2.write_bytes(b"catpart-b")
    doc_a = _FakeDoc("PartA.CATPart", str(p1), saved=saved)
    doc_b = _FakeDoc("PartB.CATPart", str(p2), saved=saved)

    children = []
    inertia_leaves = []
    for i in range(n_per_part):
        angle = 90.0 if i % 2 else 0.0
        tx = i * 40.0
        nm = f"PartA.{i + 1}"
        children.append(_FakeChild(nm, doc_a, _rot_z_comps(angle, tx, 0.0, 0.0)))
        inertia_leaves.append({
            "name": nm,
            "path": nm,
            "component": "PartA",
            "volume_mm3": 100.0,
            "area_mm2": 140.0,
            "center_of_gravity_mm": [tx, 0.0, 0.0],
        })
    for i in range(n_per_part):
        tx = i * 40.0 + 3.0
        nm = f"PartB.{i + 1}"
        children.append(_FakeChild(nm, doc_b, _rot_z_comps(0.0, tx, 0.0, 0.0)))
        inertia_leaves.append({
            "name": nm,
            "path": nm,
            "component": "PartB",
            "volume_mm3": 64.0,
            "area_mm2": 96.0,
            "center_of_gravity_mm": [tx, 0.0, 0.0],
        })

    product = SimpleNamespace(Name="Root", Products=_FakeCollection(children))
    root_doc = _FakeDoc("Root.CATProduct", str(tmp_path / "Root.CATProduct"), saved=True)
    root_doc.Product = product

    class _FakeSystemService:
        def Evaluate(self, script, lang, fn_name, args):
            return list(args[0]._comps)

    conn = SimpleNamespace(
        app=SimpleNamespace(ActiveDocument=root_doc, SystemService=_FakeSystemService()),
        active_document=root_doc,
        documents=SimpleNamespace(Open=lambda path: None),
        audit_mesh_cache={},
        ensure_connected=lambda: None,
    )
    return conn, product, doc_a, doc_b, inertia_leaves


def test_bbox_from_transformed_verts_handles_90deg_rotation():
    tris = [(None, [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 2.0, 4.0)])]
    uverts = _unique_verts(tris)
    assert len(uverts) == 3
    rot_z90 = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    bbox = _bbox_from_transformed_verts(uverts, rot_z90, [5.0, 10.0, -1.0])
    assert bbox is not None
    assert bbox["min"]["x"] == pytest.approx(3.0, abs=1e-9)
    assert bbox["max"]["x"] == pytest.approx(5.0, abs=1e-9)
    assert bbox["min"]["y"] == pytest.approx(10.0, abs=1e-9)
    assert bbox["max"]["y"] == pytest.approx(20.0, abs=1e-9)
    assert bbox["min"]["z"] == pytest.approx(-1.0, abs=1e-9)
    assert bbox["max"]["z"] == pytest.approx(3.0, abs=1e-9)


def test_unique_part_stl_fastpath_exports_once_per_unique_part_and_caches(tmp_path, monkeypatch):
    conn, product, doc_a, doc_b, inertia_leaves = _make_assembly_env(tmp_path)
    export_calls: list[str] = []
    box_calls: list[str] = []

    def fake_inertia(self, doc=None):
        return json.dumps({"components": inertia_leaves})

    def fake_export_stl(self, doc, stl_path):
        export_calls.append(doc.Name)
        if doc is doc_a:
            _write_box_stl(Path(stl_path), -5.0, -2.0, -2.0, 5.0, 2.0, 2.0)
        else:
            _write_box_stl(Path(stl_path), -2.0, -2.0, -2.0, 2.0, 2.0, 2.0)

    def fake_box(self, doc, method="auto"):
        box_calls.append(method)
        return json.dumps({"components": []})

    monkeypatch.setattr(MeasurementTools, "_assembly_inertia", fake_inertia)
    monkeypatch.setattr(MeasurementTools, "_export_stl", fake_export_stl)
    monkeypatch.setattr(MeasurementTools, "_assembly_box", fake_box)

    asm = AssemblyTools(conn)
    asm._require_active_product = lambda: product

    res1 = asm._assembly_audit({"bbox_method": "auto", "max_pairs": 200})
    d1 = res1["data"]
    cs1 = d1["clearance_summary"]
    assert export_calls == ["PartA.CATPart", "PartB.CATPart"]
    assert box_calls == []
    assert cs1["bbox_source"] == "unique_part_stl_cache"
    assert cs1["unique_parts_exported"] == 2
    assert cs1["mesh_cache"] == {"hits": 0, "misses": 2, "cached_parts": 2}
    assert isinstance(cs1["broadphase_elapsed_s"], float)
    assert cs1["true_interferences"] == 6

    # Pass 2: both unique parts hit session audit_mesh_cache -> zero new STL exports!
    export_calls.clear()
    res2 = asm._assembly_audit({"bbox_method": "auto", "max_pairs": 200})
    cs2 = res2["data"]["clearance_summary"]
    assert export_calls == []
    assert box_calls == []
    assert cs2["bbox_source"] == "unique_part_stl_cache"
    assert cs2["unique_parts_exported"] == 0
    assert cs2["mesh_cache"] == {"hits": 2, "misses": 0, "cached_parts": 2}
    assert cs2["true_interferences"] == cs1["true_interferences"]


def test_vertices_method_and_export_failure_fallback_to_com_assembly_box(tmp_path, monkeypatch):
    conn, product, _doc_a, _doc_b, inertia_leaves = _make_assembly_env(tmp_path, n_per_part=1)
    box_calls: list[str] = []

    def fake_inertia(self, doc=None):
        return json.dumps({"components": inertia_leaves})

    def fake_export_fail(self, doc, stl_path):
        raise RuntimeError("boom")

    def fake_box(self, doc, method="auto"):
        box_calls.append(method)
        return json.dumps({
            "components": [
                {
                    "name": "PartA.1",
                    "path": "PartA.1",
                    "min": {"x": -5.0, "y": -2.0, "z": -2.0},
                    "max": {"x": 5.0, "y": 2.0, "z": 2.0},
                },
                {
                    "name": "PartB.1",
                    "path": "PartB.1",
                    "min": {"x": 1.0, "y": -2.0, "z": -2.0},
                    "max": {"x": 5.0, "y": 2.0, "z": 2.0},
                },
            ]
        })

    monkeypatch.setattr(MeasurementTools, "_assembly_inertia", fake_inertia)
    monkeypatch.setattr(MeasurementTools, "_export_stl", fake_export_fail)
    monkeypatch.setattr(MeasurementTools, "_assembly_box", fake_box)

    asm = AssemblyTools(conn)
    asm._require_active_product = lambda: product

    res_verts = asm._assembly_audit({"bbox_method": "vertices"})
    cs_v = res_verts["data"]["clearance_summary"]
    assert box_calls == ["vertices"]
    assert cs_v["bbox_source"] == "com_assembly_box"

    box_calls.clear()
    res_fb = asm._assembly_audit({"bbox_method": "auto"})
    cs_fb = res_fb["data"]["clearance_summary"]
    assert box_calls == ["auto"]
    assert cs_fb["bbox_source"] == "com_assembly_box"


def test_warm_audit_mesh_cache_from_doc(tmp_path):
    from catia_mcp.tools.measurement.mesh_analysis import warm_audit_mesh_cache_from_doc

    part = tmp_path / "Bracket.CATPart"
    part.write_bytes(b"catpart")
    prod = tmp_path / "Asm.CATProduct"
    prod.write_bytes(b"catprod")

    calls: list[tuple[str, str]] = []

    class _DocWithExport:
        def ExportData(self, path: str, fmt: str) -> None:
            calls.append((path, fmt))
            _write_box_stl(Path(path), 0.0, 0.0, 0.0, 10.0, 5.0, 2.0)

    conn = SimpleNamespace(
        app=SimpleNamespace(DisplayFileAlerts=True),
        audit_mesh_cache={},
    )
    doc = _DocWithExport()
    assert warm_audit_mesh_cache_from_doc(conn, doc, str(part)) is True
    assert len(conn.audit_mesh_cache) == 1
    assert calls and calls[0][1] == "stl"
    assert conn.app.DisplayFileAlerts is True
    assert not Path(calls[0][0]).exists()

    # No-op for .CATProduct or docs without ExportData
    assert warm_audit_mesh_cache_from_doc(conn, doc, str(prod)) is False
    assert warm_audit_mesh_cache_from_doc(conn, SimpleNamespace(), str(part)) is False

