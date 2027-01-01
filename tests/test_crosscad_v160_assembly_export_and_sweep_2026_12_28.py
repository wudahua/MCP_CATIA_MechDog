# -*- coding: utf-8 -*-
"""Offline tests for v1.6.0: bbox fallback, multi-segment sweep, row_major, and assembly export."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import crosscad_ir
import pytest

from catia_mcp.crosscad.assembly_exporter import (
    _catia_pose_to_row_major_m,
    _match_face_by_display_name,
    _parse_display_name,
    export_assembly_to_ir,
)
from catia_mcp.crosscad.executor import _measure_tight_bbox_mm, _resolve_child_ir_path
from catia_mcp.crosscad.exporter import _build_baseline_from_tools, export_part_to_ir
from catia_mcp.crosscad.lowering.assembly import lower_component
from catia_mcp.results import CodedError


# ---------------------------------------------------------------------------
# 1. row_major / column_major transform handling
# ---------------------------------------------------------------------------


def test_lower_component_transposes_row_major_and_preserves_column_major() -> None:
    # +90 deg Z in row_major: P_parent = [[0,-1,0],[1,0,0],[0,0,1]] * P_local + T
    tf_rm = [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.1, 0.05, 0.02, 1.0]
    steps_rm = lower_component(
        {"id": "c1", "type": "component", "source": {"path": "parts/a.ir.json"}, "transform": tf_rm},
        {},
    )
    pose_rm = next(s for s in steps_rm if s["tool"] == "catia_set_component_transform")
    # Column-major for CATIA: [0, 1, 0, -1, 0, 0, 0, 0, 1, ...]
    assert pose_rm["args"]["transform_13"] == [
        0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.1, 0.05, 0.02, 1.0
    ]

    steps_cm = lower_component(
        {
            "id": "c2",
            "type": "component",
            "source": {"path": "parts/a.ir.json"},
            "transform": tf_rm,
            "rotation_order": "column_major",
        },
        {},
    )
    pose_cm = next(s for s in steps_cm if s["tool"] == "catia_set_component_transform")
    assert pose_cm["args"]["transform_13"] == tf_rm


def test_catia_pose_to_row_major_m_roundtrips_with_lower_component() -> None:
    # CATIA column-major for +90 deg Z, T=(10, 20, 30) mm
    catia_12 = [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 10.0, 20.0, 30.0]
    rm_13 = _catia_pose_to_row_major_m(catia_12)
    assert rm_13 == [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.01, 0.02, 0.03, 1.0]
    steps = lower_component(
        {
            "id": "c",
            "type": "component",
            "source": {"path": "parts/x.ir.json"},
            "transform": rm_13,
            "rotation_order": "row_major",
        },
        {},
    )
    back = next(s for s in steps if s["tool"] == "catia_set_component_transform")["args"]["transform_13"]
    assert back[:9] == catia_12[:9]
    assert back[9:12] == [0.01, 0.02, 0.03]
    assert back[12] == 1.0


# ---------------------------------------------------------------------------
# 2. Tight bbox fallback to catia_get_bounding_box
# ---------------------------------------------------------------------------


class _StubTool:
    def __init__(self, reply: dict[str, Any]):
        self._reply = reply

    def execute(self, _name: str, _args: dict[str, Any]) -> dict[str, Any]:
        return self._reply


def test_bbox_fallback_in_executor_and_exporter() -> None:
    router = {
        "catia_get_inertia": _StubTool({
            "ok": True,
            "data": {
                "volume_mm3": 1000.0,
                "area_mm2": 600.0,
                "center_of_gravity_mm": [0.0, 0.0, 5.0],
                "inertia_matrix_kg_m2": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
            },
        }),
        "catia_get_extreme_point": _StubTool({"ok": True, "data": {"box": None}}),
        "catia_get_bounding_box": _StubTool({
            "ok": True,
            "data": {"min": {"x": -10.0, "y": -15.0, "z": 0.0}, "max": {"x": 50.0, "y": 15.0, "z": 20.0}},
        }),
    }
    tb = _measure_tight_bbox_mm(router)
    assert tb == {
        "min": {"x": -10.0, "y": -15.0, "z": 0.0},
        "max": {"x": 50.0, "y": 15.0, "z": 20.0},
        "conservative": True,
    }

    base = _build_baseline_from_tools(router)
    assert base is not None
    assert base.get("bbox_is_conservative") is True
    assert "tight_bbox_m" not in base


# ---------------------------------------------------------------------------
# 3. Assembly DisplayName / face matching helpers
# ---------------------------------------------------------------------------


def test_parse_display_name_and_face_matching() -> None:
    assert _parse_display_name("Product1/BLOCK.1/!Axis:(Selection_RSur:(Face:(Brp:(Pocket.1;0:(Brp:(Sketch.2;1)));Z0)))") == (
        "BLOCK.1",
        "Selection_RSur:(Face:(Brp:(Pocket.1;0:(Brp:(Sketch.2;1)));Z0))",
        True,
    )
    assert _parse_display_name("Product1/PIN.1/!Selection_RSur:(Face:(Brp:(Pad.1;1)))") == (
        "PIN.1",
        "Selection_RSur:(Face:(Brp:(Pad.1;1)))",
        False,
    )
    faces = [
        {"nls": "Selection_RSur:(Face:(Brp:(Pad.1;1)))", "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 7},
        {"nls": "Selection_RSur:(Face:(Brp:(Pad.1;2)))", "cog_mm": [0.0, 0.0, 20.0], "geometry_name": 7},
    ]
    assert _match_face_by_display_name(faces, "Selection_RSur:(Face:(Brp:(Pad.1;2)))") == faces[1]
    assert _match_face_by_display_name(faces, "Prefix:(Brp:(Pad.1;1)):Suffix") == faces[0]
    assert _match_face_by_display_name(faces, "Selection_RSur:(Face:(Brp:(Unknown.9;1)))") is None


# ---------------------------------------------------------------------------
# 4. Mocked-COM export_assembly_to_ir (all 8 mate types, package, gaps)
# ---------------------------------------------------------------------------


class _Col:
    def __init__(self, items: list[Any]):
        self._items = list(items)

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


def _make_cst(name: str, ctype: int, disp1: str, disp2: str | None = None, *, orient: int = 1, dim: float | None = None) -> Any:
    els = [SimpleNamespace(DisplayName=disp1)]
    if disp2 is not None:
        els.append(SimpleNamespace(DisplayName=disp2))
    obj = SimpleNamespace(
        Name=name,
        Type=ctype,
        Orientation=orient,
        GetConstraintElement=lambda idx: els[idx - 1],
    )
    if dim is not None:
        obj.Dimension = SimpleNamespace(Value=dim)
    return obj


def test_export_assembly_to_ir_all_mates_package_and_subasm_gap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    part_a_doc = SimpleNamespace(Name="BLOCK.CATPart", FullName=r"C:\tmp\BLOCK.CATPart", Part=object())
    part_b_doc = SimpleNamespace(Name="PIN.CATPart", FullName=r"C:\tmp\PIN.CATPart", Part=object())
    sub_doc = SimpleNamespace(Name="SUB.CATProduct", FullName=r"C:\tmp\SUB.CATProduct")

    comp_a = SimpleNamespace(Name="BLOCK.1", ReferenceProduct=SimpleNamespace(Parent=part_a_doc), Position=object())
    comp_b = SimpleNamespace(Name="PIN.1", ReferenceProduct=SimpleNamespace(Parent=part_b_doc), Position=object())
    comp_sub = SimpleNamespace(Name="SUB.1", ReferenceProduct=SimpleNamespace(Parent=sub_doc), Position=object())

    csts = [
        _make_cst("Fix.1", 0, "Root/BLOCK.1/!Root/BLOCK.1/"),
        _make_cst("Conc.1", 2, "Root/BLOCK.1/!Axis:(Face:(Brp:(Cyl.1;1)))", "Root/PIN.1/!Axis:(Face:(Brp:(Cyl.2;1)))", orient=2),
        _make_cst("Coinc.1", 20, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Bot.2;1))", orient=1),
        _make_cst("Dist.1", 1, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Bot.2;1))", orient=0, dim=15.0),
        _make_cst("Par.1", 8, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Bot.2;1))"),
        _make_cst("Perp.1", 11, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Cyl.2;1))"),
        _make_cst("Tan.1", 4, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Cyl.2;1))"),
        _make_cst("Ang.1", 6, "Root/BLOCK.1/!Face:(Brp:(Top.1;1))", "Root/PIN.1/!Face:(Brp:(Bot.2;1))", orient=0, dim=30.0),
    ]

    root_prod = SimpleNamespace(
        Products=_Col([comp_a, comp_b, comp_sub]),
        Connections=lambda _kind: _Col(csts),
    )
    asm_doc = SimpleNamespace(Name="Root.CATProduct", Product=root_prod)
    conn = SimpleNamespace(ensure_connected=lambda: None, app=object(), active_document=asm_doc)

    # Mock poses: comp_a identity, comp_b +90 deg Z at (0, 0, 25) mm
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter.batch_positions",
        lambda _a, _p, _c: [
            [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
            [0, 1, 0, -1, 0, 0, 0, 0, 1, 0, 0, 25],
            [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0],
        ],
    )
    dummy_part_graph = {
        "schema_version": "crosscad-ir/1.2",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sk1",
                "type": "sketch",
                "frame": {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0]},
                "profile": [{"kind": "rectangle", "cx": 0, "cy": 0, "width": 0.02, "height": 0.02}],
            },
            {"id": "pad1", "type": "extrude", "sketch": "sk1", "operation": "boss", "end": "blind", "depth": 0.01},
        ],
    }
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter._export_part_doc_to_graph",
        lambda _app, _doc, schema_version="crosscad-ir/1.2": {
            "graph": dummy_part_graph,
            "warnings": [],
            "gaps": [],
            "schema_version": schema_version,
        },
    )
    fake_faces = {
        id(part_a_doc): [
            {"nls": "Face:(Brp:(Cyl.1;1))", "cog_mm": [0.0, 0.0, 10.0], "geometry_name": 4},
            {"nls": "Face:(Brp:(Top.1;1))", "cog_mm": [0.0, 0.0, 20.0], "geometry_name": 7},
        ],
        id(part_b_doc): [
            {"nls": "Face:(Brp:(Cyl.2;1))", "cog_mm": [0.0, 0.0, 20.0], "geometry_name": 4},
            {"nls": "Face:(Brp:(Bot.2;1))", "cog_mm": [0.0, 0.0, 0.0], "geometry_name": 7},
        ],
    }
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter._enumerate_part_faces",
        lambda _app, pdoc: fake_faces[id(pdoc)],
    )

    pkg_dir = tmp_path / "asm_pkg"
    # Verify auto-dispatch from export_part_to_ir -> export_assembly_to_ir
    res = export_part_to_ir(conn, {}, {"format": "package", "output_path": str(pkg_dir), "include_baseline": False})
    data = res["data"]
    assert data["document_type"] == "assembly"
    ir = data["ir"]
    assert ir["document_type"] == "assembly"
    assert "-0.0" not in json.dumps(ir)
    assert crosscad_ir.validate(ir).errors == []
    assert len(data["parts"]) == 2
    assert any(g["code"] == "EMPTY_SUBASSEMBLY" for g in data["gaps"])

    # Components precede all mates
    node_types = [n["type"] for n in ir["nodes"]]
    assert node_types == ["component", "component"] + ["mate"] * 8

    # Check row_major +90 deg Z transpose on PIN.1
    pin_node = ir["nodes"][1]
    assert pin_node["rotation_order"] == "row_major"
    assert pin_node["transform"] == [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.025, 1.0]

    # Check all 8 mate types & origin_anchor_verified on [0,0,0]
    mates = [n for n in ir["nodes"] if n["type"] == "mate"]
    assert [m["mate_type"] for m in mates] == [
        "lock", "concentric", "coincident", "distance", "parallel", "perpendicular", "tangent", "angle"
    ]
    coinc = mates[2]
    assert coinc["alignment"] == "anti_aligned"
    assert coinc["sides"][1]["anchor"]["origin_anchor_verified"] is True
    assert mates[3]["value"] == pytest.approx(0.015)
    assert "distance" not in mates[3]
    assert mates[7]["value"] == pytest.approx(math.radians(30.0), rel=1e-6)
    assert "angle" not in mates[7]

    # Verify official crosscad-package/1 layout (assemblies/*.ir.json + parts/*.ir.json)
    manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["package_version"] == "crosscad-package/1"
    assert manifest["kind"] == "assembly"
    entry_rel = manifest["entry"]
    assert entry_rel.startswith("assemblies/") and entry_rel.endswith(".ir.json")
    assert (pkg_dir / entry_rel).is_file()
    assert manifest["component_count"] == 2
    assert manifest["mate_count"] == 8
    assert len(manifest["assemblies"]) == 1
    assert len(manifest["parts"]) == 2
    # Child path resolves cleanly from assemblies/ subdirectory
    resolved_part = _resolve_child_ir_path("parts/block.ir.json", pkg_dir / "assemblies")
    assert resolved_part == (pkg_dir / "parts" / "block.ir.json").resolve()
    assert resolved_part.is_file()


def test_export_assembly_empty_raises_coded_error() -> None:
    empty_asm = SimpleNamespace(
        Name="Empty.CATProduct",
        Product=SimpleNamespace(Products=_Col([])),
    )
    conn = SimpleNamespace(ensure_connected=lambda: None, app=object(), active_document=empty_asm)
    with pytest.raises(CodedError) as exc:
        export_assembly_to_ir(conn, {}, {})
    assert exc.value.code == "EXPORT_EMPTY_GRAPH"
