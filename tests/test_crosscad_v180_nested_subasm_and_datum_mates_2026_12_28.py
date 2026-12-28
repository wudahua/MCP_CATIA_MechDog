# -*- coding: utf-8 -*-
"""Offline unit tests for v1.8.0: recursive multi-level sub-assemblies and datum plane mates."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import crosscad_ir
import pytest

from catia_mcp.assembly_refs import match_datum_plane_anchor, resolve_lca_owner
from catia_mcp.crosscad.assembly_exporter import (
    _match_datum_plane_by_display_name,
    _parse_display_name_path,
    export_assembly_to_ir,
)
from catia_mcp.crosscad.executor import _resolve_nested_comp_path, execute_ir
from catia_mcp.crosscad.lowering.assembly import lower_mate
from catia_mcp.results import CodedError


class _Col:
    def __init__(self, items: list[Any]):
        self._items = list(items)

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


def _make_cst(name: str, ctype: int, disp1: str, disp2: str | None = None, *, orient: int = 0, dim: float | None = None) -> Any:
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


_DUMMY_PART_GRAPH: dict[str, Any] = {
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


# ---------------------------------------------------------------------------
# 1. DisplayName multi-level parser & datum plane matching
# ---------------------------------------------------------------------------


def test_parse_display_name_path_multilevel() -> None:
    assert _parse_display_name_path("TOP/BLOCK.1/!Part1/xy 平面") == (["BLOCK.1"], "Part1/xy 平面", False)
    assert _parse_display_name_path("TOP/SUB.1/BLOCK.1/!DatumPlanes/OffsetPlane15") == (
        ["SUB.1", "BLOCK.1"],
        "DatumPlanes/OffsetPlane15",
        False,
    )
    assert _parse_display_name_path("TOP/SUB.1/PIN.1/!Axis:(Face:(Brp:(Pad.1;1)))") == (
        ["SUB.1", "PIN.1"],
        "Face:(Brp:(Pad.1;1))",
        True,
    )
    assert _parse_display_name_path("no_bang_here") == ([], "", False)


def test_match_datum_plane_by_display_name_origin_and_gsd() -> None:
    planes = [
        {"name": "xy 平面", "hb_path": "Part1/xy 平面", "origin_mm": [0, 0, 0], "normal": [0, 0, 1], "is_origin": True},
        {"name": "yz 平面", "hb_path": "Part1/yz 平面", "origin_mm": [0, 0, 0], "normal": [1, 0, 0], "is_origin": True},
        {"name": "OffsetPlane15", "hb_path": "DatumPlanes/OffsetPlane15", "origin_mm": [0, 0, 15], "normal": [0, 0, 1], "is_origin": False},
    ]
    assert _match_datum_plane_by_display_name(planes, "Part1/xy 平面") == planes[0]
    assert _match_datum_plane_by_display_name(planes, "xy 平面") == planes[0]
    assert _match_datum_plane_by_display_name(planes, "OtherPart/yz 平面") == planes[1]
    assert _match_datum_plane_by_display_name(planes, "DatumPlanes/OffsetPlane15") == planes[2]
    assert _match_datum_plane_by_display_name(planes, "OffsetPlane15") == planes[2]
    # Never falsely match solid face BRep strings!
    assert _match_datum_plane_by_display_name(planes, "Selection_RSur:(Face:(Brp:(Pad.1;1)))") is None


def test_match_datum_plane_anchor_success_miss_and_tie() -> None:
    planes = [
        {"name": "xy 平面", "hb_path": "Part1/xy 平面", "origin_mm": [0.0, 0.0, 0.0], "normal": [0.0, 0.0, 1.0], "is_origin": True},
        {"name": "yz 平面", "hb_path": "Part1/yz 平面", "origin_mm": [0.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0], "is_origin": True},
        {"name": "OffsetPlane15", "hb_path": "DatumPlanes/OffsetPlane15", "origin_mm": [0.0, 0.0, 15.0], "normal": [0.0, 0.0, 1.0], "is_origin": False},
    ]
    hit_orig = match_datum_plane_anchor(planes, {"near": [0.0, 0.0, 0.0], "dir": [0.0, 0.0, 1.0]})
    assert hit_orig["name"] == "xy 平面"

    hit_gsd = match_datum_plane_anchor(planes, {"near": [0.0, 0.0, 15.0], "dir": [0.0, 0.0, 1.0]})
    assert hit_gsd["name"] == "OffsetPlane15"

    with pytest.raises(CodedError) as miss_exc:
        match_datum_plane_anchor(planes, {"near": [0.0, 0.0, 99.0], "dir": [0.0, 0.0, 1.0]})
    assert miss_exc.value.code == "ANCHOR_UNRESOLVED"

    tied_planes = [
        {"name": "P1", "hb_path": "HB/P1", "origin_mm": [0.0, 0.0, 10.0], "normal": [0.0, 0.0, 1.0], "is_origin": False},
        {"name": "P2", "hb_path": "HB/P2", "origin_mm": [0.0, 0.0, 10.0], "normal": [0.0, 0.0, 1.0], "is_origin": False},
    ]
    with pytest.raises(CodedError) as tie_exc:
        match_datum_plane_anchor(tied_planes, {"near": [0.0, 0.0, 10.0], "dir": [0.0, 0.0, 1.0]})
    assert tie_exc.value.code == "ANCHOR_UNRESOLVED"


# ---------------------------------------------------------------------------
# 2. Datum plane lowering & nested component path rewriting
# ---------------------------------------------------------------------------


def test_lower_mate_datum_plane_and_nested_component() -> None:
    node = {
        "id": "m_datum",
        "type": "mate",
        "mate_type": "coincident",
        "alignment": "aligned",
        "sides": [
            {
                "component": "base_1",
                "kind": "datum_plane",
                "anchor": {"near": [0.0, 0.0, 0.0], "kind": "datum_plane", "dir": [0.0, 0.0, 1.0], "origin_anchor_verified": True},
            },
            {
                "component": "sub_1/block_1",
                "kind": "datum_plane",
                "anchor": {"near": [0.0, 0.0, 0.015], "kind": "datum_plane", "dir": [0.0, 0.0, 1.0]},
            },
        ],
    }
    steps = lower_mate(node, {"component_ids": {"base_1", "sub_1"}})
    assert len(steps) == 1
    e1 = steps[0]["args"]["element1"]
    e2 = steps[0]["args"]["element2"]
    assert e1["component"] == "$base_1_add.data.component"
    assert e1["kind"] == "datum"
    assert e1["plane"] == "xy"
    assert "anchor" not in e1
    assert e2["component"] == "$sub_1_add.data.component/block_1"
    assert e2["kind"] == "datum"
    assert "plane" not in e2
    assert e2["anchor"]["near"] == [0.0, 0.0, 15.0]
    assert e2["anchor"]["dir"] == [0.0, 0.0, 1.0]


def test_resolve_lca_owner_sibling_and_cross_level() -> None:
    blk_ref = SimpleNamespace(Name="BLOCK")
    sub_ref = SimpleNamespace(Name="SUB", Products=SimpleNamespace(Item=lambda _n: SimpleNamespace(ReferenceProduct=blk_ref)))
    top_ref = SimpleNamespace(Name="TOP", Products=SimpleNamespace(Item=lambda _n: SimpleNamespace(ReferenceProduct=sub_ref)))

    lca_sib, name_sib, pfx_sib = resolve_lca_owner(top_ref, ["SUB.1", "BLOCK.1"], ["SUB.1", "PIN.1"])
    assert lca_sib is sub_ref and name_sib == "SUB" and pfx_sib == ["SUB.1"]

    lca_xl, name_xl, pfx_xl = resolve_lca_owner(top_ref, ["BASE.1"], ["SUB.1", "BLOCK.1"])
    assert lca_xl is top_ref and name_xl == "TOP" and pfx_xl == []


# ---------------------------------------------------------------------------
# 3. Multi-level (2- & 3-level) nested sub-assembly export + dedup + CLI validate
# ---------------------------------------------------------------------------


def test_export_multilevel_nested_subasm_with_datum_mates_and_cli_validate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    block_doc = SimpleNamespace(Name="BLOCK.CATPart", FullName=r"C:\tmp\BLOCK.CATPart", Part=object())
    pin_doc = SimpleNamespace(Name="PIN.CATPart", FullName=r"C:\tmp\PIN.CATPart", Part=object())
    base_doc = SimpleNamespace(Name="BASE.CATPart", FullName=r"C:\tmp\BASE.CATPart", Part=object())

    # Leaf sub-assembly SUB2 contains BLOCK + PIN with origin & GSD datum plane mates
    sub2_csts = [
        _make_cst("Fix.B", 0, "SUB2/BLOCK.1/!SUB2/BLOCK.1/"),
        _make_cst("Coinc.XY", 2, "SUB2/BLOCK.1/!BLOCK/xy 平面", "SUB2/PIN.1/!PIN/xy 平面", orient=0),
        _make_cst("Off.GSD", 1, "SUB2/BLOCK.1/!DatumPlanes/OffsetPlane15", "SUB2/PIN.1/!PIN/xy 平面", orient=0, dim=5.0),
    ]
    sub2_ref = SimpleNamespace(
        Name="SUB2",
        Products=_Col([
            SimpleNamespace(Name="BLOCK.1", ReferenceProduct=SimpleNamespace(Parent=block_doc), Position=object()),
            SimpleNamespace(Name="PIN.1", ReferenceProduct=SimpleNamespace(Parent=pin_doc), Position=object()),
        ]),
        Connections=lambda _k: _Col(sub2_csts),
    )
    sub2_doc = SimpleNamespace(Name="SUB2.CATProduct", FullName=r"C:\tmp\SUB2.CATProduct", Product=sub2_ref)
    sub2_ref.Parent = sub2_doc

    # Mid-level sub-assembly SUB1 contains SUB2.1
    sub1_ref = SimpleNamespace(
        Name="SUB1",
        Products=_Col([
            SimpleNamespace(Name="SUB2.1", ReferenceProduct=sub2_ref, Position=object()),
        ]),
        Connections=lambda _k: _Col([_make_cst("Fix.S2", 0, "SUB1/SUB2.1/!SUB1/SUB2.1/")]),
    )
    sub1_doc = SimpleNamespace(Name="SUB1.CATProduct", FullName=r"C:\tmp\SUB1.CATProduct", Product=sub1_ref)
    sub1_ref.Parent = sub1_doc

    # TOP contains BASE.1 + SUB1.1 + SUB1.2 (deduped!) + cross-level mate to SUB1.1/SUB2.1/BLOCK.1
    top_csts = [
        _make_cst("Fix.Base", 0, "TOP/BASE.1/!TOP/BASE.1/"),
        _make_cst("XL.Datum", 2, "TOP/BASE.1/!BASE/xy 平面", "TOP/SUB1.1/SUB2.1/BLOCK.1/!BLOCK/xy 平面", orient=0),
    ]
    top_ref = SimpleNamespace(
        Name="TOP",
        Products=_Col([
            SimpleNamespace(Name="BASE.1", ReferenceProduct=SimpleNamespace(Parent=base_doc), Position=object()),
            SimpleNamespace(Name="SUB1.1", ReferenceProduct=sub1_ref, Position=object()),
            SimpleNamespace(Name="SUB1.2", ReferenceProduct=sub1_ref, Position=object()),
        ]),
        Connections=lambda _k: _Col(top_csts),
    )
    top_doc = SimpleNamespace(Name="TOP.CATProduct", FullName=r"C:\tmp\TOP.CATProduct", Product=top_ref)
    top_ref.Parent = top_doc

    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter.batch_positions",
        lambda _a, _p, cnt: [[1, 0, 0, 0, 1, 0, 0, 0, 1, i * 10.0, 0.0, 0.0] for i in range(cnt)],
    )
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter._export_part_doc_to_graph",
        lambda _app, _doc, schema_version="crosscad-ir/1.2": {
            "graph": _DUMMY_PART_GRAPH,
            "warnings": [],
            "gaps": [],
            "schema_version": schema_version,
        },
    )
    fake_planes = {
        id(block_doc): [
            {"name": "xy 平面", "hb_path": "BLOCK/xy 平面", "origin_mm": [0, 0, 0], "normal": [0, 0, 1], "is_origin": True},
            {"name": "OffsetPlane15", "hb_path": "DatumPlanes/OffsetPlane15", "origin_mm": [0, 0, 15], "normal": [0, 0, 1], "is_origin": False},
        ],
        id(pin_doc): [
            {"name": "xy 平面", "hb_path": "PIN/xy 平面", "origin_mm": [0, 0, 0], "normal": [0, 0, 1], "is_origin": True},
        ],
        id(base_doc): [
            {"name": "xy 平面", "hb_path": "BASE/xy 平面", "origin_mm": [0, 0, 0], "normal": [0, 0, 1], "is_origin": True},
        ],
    }
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter._enumerate_part_datum_planes",
        lambda _app, pdoc: fake_planes[id(pdoc)],
    )

    pkg_dir = tmp_path / "nested_pkg"
    conn = SimpleNamespace(ensure_connected=lambda: None, app=object(), active_document=top_doc)
    res = export_assembly_to_ir(conn, {}, {"format": "package", "output_path": str(pkg_dir), "include_baseline": False})
    data = res["data"]
    assert data["gaps"] == []
    assert len(data["assemblies"]) == 2  # sub1 + sub2 (deduplicated!)
    assert len(data["parts"]) == 3  # base + block + pin
    assert "-0.0" not in json.dumps(data["ir"])

    # Cross-level mate in TOP resolves through 3 levels to sub1_1/sub2_1/block_1!
    top_mates = [n for n in data["ir"]["nodes"] if n["type"] == "mate"]
    xl = top_mates[1]
    assert xl["sides"][1]["component"] == "sub1_1/sub2_1/block_1"
    assert xl["sides"][1]["kind"] == "datum_plane"
    assert xl["sides"][1]["anchor"]["origin_anchor_verified"] is True

    # Validate manifest
    manifest = json.loads((pkg_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["subassembly_count"] == 2
    assert len(manifest["assemblies"]) == 3  # top + sub1 + sub2
    assert len(manifest["parts"]) == 3

    # Check SUB2 GSD datum plane anchor
    sub2_graph = json.loads((pkg_dir / "assemblies" / "sub2.ir.json").read_text(encoding="utf-8"))
    assert crosscad_ir.validate(sub2_graph).errors == []
    off_mate = next(n for n in sub2_graph["nodes"] if n["type"] == "mate" and n["mate_type"] == "distance")
    assert off_mate["sides"][0]["anchor"]["near"] == [0.0, 0.0, 0.015]
    assert off_mate["sides"][0]["anchor"]["dir"] == [0.0, 0.0, 1.0]
    assert "origin_anchor_verified" not in off_mate["sides"][0]["anchor"]

    # Official crosscad-ir CLI validate on package directory must exit 0!
    proc = subprocess.run(
        [sys.executable, "-m", "crosscad_ir.cli", "validate", str(pkg_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI validate failed: {proc.stdout}\n{proc.stderr}"


def test_export_subassembly_cycle_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    sub_ref = SimpleNamespace(Name="LOOP", Connections=lambda _k: _Col([]))
    sub_doc = SimpleNamespace(Name="LOOP.CATProduct", FullName=r"C:\tmp\LOOP.CATProduct", Product=sub_ref)
    sub_ref.Parent = sub_doc
    sub_ref.Products = _Col([SimpleNamespace(Name="LOOP.1", ReferenceProduct=sub_ref, Position=object())])
    monkeypatch.setattr(
        "catia_mcp.crosscad.assembly_exporter.batch_positions",
        lambda _a, _p, cnt: [[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0] for _ in range(cnt)],
    )
    conn = SimpleNamespace(ensure_connected=lambda: None, app=object(), active_document=sub_doc)
    with pytest.raises(CodedError) as exc:
        export_assembly_to_ir(conn, {}, {"include_baseline": False})
    assert exc.value.code == "EXPORT_EMPTY_GRAPH"


# ---------------------------------------------------------------------------
# 4. Recursive _execute_assembly_ir replay & nested ref resolution
# ---------------------------------------------------------------------------


def test_resolve_nested_comp_path_3_levels() -> None:
    step_outputs = {"sub1_1_add": {"data": {"component": "SUB1.1"}}}
    comp_step_to_node = {"sub1_1_add": "sub1_1"}
    comp_sub_maps = {
        "sub1_1": {
            "node_features": {"sub2_1": "SUB2.1"},
            "sub_node_maps": {
                "sub2_1": {
                    "node_features": {"block_1": "BLOCK.1"},
                    "sub_node_maps": {},
                }
            },
        }
    }
    assert (
        _resolve_nested_comp_path("$sub1_1_add.data.component/sub2_1/block_1", step_outputs, comp_step_to_node, comp_sub_maps)
        == "SUB1.1/SUB2.1/BLOCK.1"
    )


def test_execute_assembly_ir_recursive_subasm_and_tmp_lifecycle(tmp_path: Path) -> None:
    parts_dir = tmp_path / "parts"
    asm_dir = tmp_path / "assemblies"
    parts_dir.mkdir()
    asm_dir.mkdir()
    (parts_dir / "block.ir.json").write_text(json.dumps(_DUMMY_PART_GRAPH), encoding="utf-8")

    sub_graph = {
        "schema_version": "crosscad-ir/1.2",
        "document_type": "assembly",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "block_1",
                "type": "component",
                "source": {"path": "parts/block.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "rotation_order": "row_major",
            }
        ],
    }
    top_graph = {
        "schema_version": "crosscad-ir/1.2",
        "document_type": "assembly",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": [
            {
                "id": "sub_1",
                "type": "component",
                "source": {"path": "assemblies/sub.ir.json"},
                "transform": [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
                "rotation_order": "row_major",
            },
            {
                "id": "m_lock",
                "type": "mate",
                "mate_type": "lock",
                "sides": [{"component": "sub_1/block_1", "kind": "component"}],
            },
        ],
    }
    (asm_dir / "sub.ir.json").write_text(json.dumps(sub_graph), encoding="utf-8")
    top_file = asm_dir / "top.ir.json"
    top_file.write_text(json.dumps(top_graph), encoding="utf-8")

    seen_constraints: list[dict[str, Any]] = []
    saved_paths: list[str] = []
    add_comp_files: list[str] = []

    class _FakeDoc:
        def __init__(self) -> None:
            self.Product = SimpleNamespace(Connections=lambda _k: SimpleNamespace(Count=0, Remove=lambda _i: None), Update=lambda: None)

        def Close(self) -> None:
            pass

    class _Tool:
        def __init__(self, fn: Any):
            self._fn = fn

        def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
            return self._fn(name, args)

    def _add_comp(_n: str, a: dict[str, Any]) -> dict[str, Any]:
        fp = str(a["file_path"])
        add_comp_files.append(fp)
        inst = "SUB.1" if fp.endswith(".CATProduct") else "BLOCK.1"
        return {"ok": True, "data": {"component": inst}}

    def _save(_n: str, a: dict[str, Any]) -> dict[str, Any]:
        fp = str(a["file_path"])
        saved_paths.append(fp)
        Path(fp).write_bytes(b"stub")
        return {"ok": True, "data": {"file_path": fp}}

    def _cst(_n: str, a: dict[str, Any]) -> dict[str, Any]:
        seen_constraints.append(a)
        return {"ok": True, "data": {"name": "Fix.1", "status": 0}}

    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        app=None,
        active_document=_FakeDoc(),
        get_active_part=lambda: SimpleNamespace(Bodies=_Col([]), MainBody=SimpleNamespace(Shapes=_Col([])), HybridBodies=_Col([])),
    )
    router = {
        "catia_new_part": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_new_product": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_create_sketch": _Tool(lambda _n, _a: {"ok": True, "data": {"sketch_name": "Sketch.1"}}),
        "catia_sketch_rectangle": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_close_sketch": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_pad": _Tool(lambda _n, _a: {"ok": True, "data": {"feature_name": "Pad.1"}}),
        "catia_add_component": _Tool(_add_comp),
        "catia_set_component_transform": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_add_assembly_constraint": _Tool(_cst),
        "catia_save_document": _Tool(_save),
        "catia_close_document": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_open_document": _Tool(lambda _n, _a: {"ok": True, "data": {}}),
        "catia_get_inertia": _Tool(lambda _n, _a: {"ok": True, "data": {"volume_mm3": 4000.0, "area_mm2": 1600.0, "center_of_gravity_mm": [0, 0, 5], "inertia_matrix_kg_m2": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}}),
    }

    res = execute_ir(conn, router, {"ir_file": str(top_file), "verify_mode": "memory", "keep_open": False})
    assert res["ok"] is True, res
    assert any(p.endswith("SUB.CATProduct") for p in saved_paths)
    assert any(p.endswith("BLOCK.CATPart") for p in saved_paths)
    assert any(p.endswith("SUB.CATProduct") for p in add_comp_files)
    assert seen_constraints[0]["element1"]["component"] == "SUB.1/BLOCK.1"
    # Shared tmp_parts_dir cleaned up by root call after execution!
    sub_saved = next(Path(p) for p in saved_paths if p.endswith("SUB.CATProduct"))
    assert not sub_saved.parent.exists()
