# -*- coding: utf-8 -*-
"""Offline unit tests for v1.15.0 L4 cold-start inspection, atomic batch edits, and nested subassemblies."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.measurement.l4_edit import _coerce_l4_value
from catia_mcp.tools.measurement.l4_inspect import (
    classify_parameter_entry,
    detect_associativity_risks,
)


def test_v1150_tool_registered_and_profiles() -> None:
    full = CATIAMCPServer(profile="full")
    core = CATIAMCPServer(profile="core")
    drw = CATIAMCPServer(profile="drawing")
    assert len(full._tool_router) == 177
    assert "catia_inspect_editable_parameters" in full._tool_router
    assert "catia_inspect_editable_parameters" in core._tool_router
    assert "catia_inspect_editable_parameters" not in drw._tool_router
    meas = MeasurementTools(connection=None)
    assert len(meas.get_tool_definitions()) == 11


def test_classify_parameter_entry_and_associativity_risks() -> None:
    p_len = classify_parameter_entry(
        "Part1\\Pad.1\\FirstLimit\\Length", 10.0, driven_by=[], raw_type_name="Length"
    )
    assert p_len["value_kind"] == "length"
    assert p_len["unit"] == "mm"
    assert p_len["feature_hint"] == "Pad.1"
    assert p_len["editable"] is True
    assert p_len["is_system"] is False

    p_ang = classify_parameter_entry(
        "Part1\\Draft.1\\Angle", 5.0, driven_by=[], raw_type_name="Angle"
    )
    assert p_ang["value_kind"] == "angle"
    assert p_ang["unit"] == "deg"
    assert p_ang["editable"] is True

    p_cnt = classify_parameter_entry(
        "Part1\\RectPattern.1\\FirstDir\\InstancesCount", 3, driven_by=[], raw_type_name="IntParam"
    )
    assert p_cnt["value_kind"] == "count"
    assert p_cnt["unit"] == "count"
    assert p_cnt["value"] == 3
    assert p_cnt["editable"] is True

    p_driven = classify_parameter_entry(
        "Part1\\Plane.1\\Offset", 10.0, driven_by=["Formula.1"], raw_type_name="Length"
    )
    assert p_driven["editable"] is False
    assert p_driven["is_system"] is False

    p_sys = classify_parameter_entry(
        "Part1\\Pad.1\\Activity", True, driven_by=[], raw_type_name="BoolParam"
    )
    assert p_sys["value_kind"] == "boolean"
    assert p_sys["editable"] is False
    assert p_sys["is_system"] is True

    # Unbound offset plane triggers risk; bound plane clears it.
    p_unbound = classify_parameter_entry(
        "Part1\\Plane.1\\Offset", 10.0, driven_by=[], raw_type_name="Length"
    )
    risks = detect_associativity_risks([p_len, p_unbound], [])
    assert len(risks) == 1
    assert risks[0]["kind"] == "UNBOUND_OFFSET_PLANE"
    assert risks[0]["parameter"] == "Part1\\Plane.1\\Offset"

    assert detect_associativity_risks([p_len, p_driven], []) == []

    # Unbound FRAME.O\Z (real B30 counterbore frame point) also triggers risk
    p_frame_z_unbound = classify_parameter_entry(
        "Part1\\零件几何体\\sk_cbore_seed_FRAME.O\\Z", 10.0, driven_by=[], raw_type_name="Length"
    )
    risks_fz = detect_associativity_risks([p_len, p_frame_z_unbound], [])
    assert len(risks_fz) == 1 and risks_fz[0]["kind"] == "UNBOUND_OFFSET_PLANE"
    p_frame_z_bound = classify_parameter_entry(
        "Part1\\零件几何体\\sk_cbore_seed_FRAME.O\\Z", 10.0, driven_by=["Formula.1"], raw_type_name="Length"
    )
    assert detect_associativity_risks([p_len, p_frame_z_bound], []) == []


class _FakeCollection:
    def __init__(self, items: list[Any]) -> None:
        self._items = items
        self.Count = len(items)

    def Item(self, idx: int) -> Any:
        return self._items[idx - 1]


class _FakeParam:
    def __init__(self, name: str, value: Any) -> None:
        self.Name = name
        self.Value = value


class _FakeRelation:
    def __init__(self, name: str, expr: str, outs: list[str]) -> None:
        self.Name = name
        self.Value = expr
        self._outs = outs
        self.NbOutParameters = len(outs)

    def GetOutParameter(self, slot: int) -> Any:
        return SimpleNamespace(Name=self._outs[slot - 1])


def test_inspect_editable_parameters_part_and_assembly_mock() -> None:
    p_thick = _FakeParam("Part1\\Pad.1\\FirstLimit\\Length", 10.0)
    p_cnt = _FakeParam("Part1\\RectPattern.1\\InstancesCount", 3)
    p_plane = _FakeParam("Part1\\Plane.1\\Offset", 10.0)
    p_act = _FakeParam("Part1\\Pad.1\\Activity", True)
    rel = _FakeRelation("Formula.1", "Pad.1\\FirstLimit\\Length", [p_plane.Name])
    part = SimpleNamespace(
        Parameters=_FakeCollection([p_thick, p_cnt, p_plane, p_act]),
        Relations=_FakeCollection([rel]),
    )
    part_doc = SimpleNamespace(Name="plate.CATPart", Type="Part")
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=part_doc,
        get_active_part=lambda: part,
        app=None,
    )
    tools = MeasurementTools(connection=conn)
    res = tools.execute("catia_inspect_editable_parameters", {})
    assert res["ok"] is True
    assert res["data"]["scope"] == "part"
    assert res["data"]["total_count"] == 3  # Activity filtered out by default
    assert res["data"]["editable_count"] == 2  # Plane.1 is formula-driven
    assert res["data"]["associativity_risks"] == []
    assert len(res["data"]["relations"]) == 1

    res_ed = tools.execute("catia_inspect_editable_parameters", {"editable_only": True})
    assert [p["name"] for p in res_ed["data"]["parameters"]] == [p_thick.Name, p_cnt.Name]

    # Assembly mode with 2-level nested subassembly
    class _FakeCst:
        def __init__(self, name: str, type_code: int, value: float | None) -> None:
            self.Name = name
            self.Type = type_code
            self.Status = 0
            if value is not None:
                self.Dimension = SimpleNamespace(Value=value)

        def IsInactive(self) -> bool:
            return False

    class _FakeSys:
        def Evaluate(self, script: str, lang: int, func: str, args: list[Any]) -> Any:
            del script, lang, args
            if func == "position_components":
                return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 10.0]
            raise AssertionError(func)

    sub_leaf = SimpleNamespace(Name="SUB_BLOCK.2", PartNumber="SUB_BLOCK", Position=object(), ReferenceProduct=SimpleNamespace(Products=_FakeCollection([])))
    sub_ref = SimpleNamespace(
        Products=_FakeCollection([sub_leaf]),
        Connections=lambda _: _FakeCollection([_FakeCst("datum_subxy15", 1, 15.0)]),
    )
    sub_inst = SimpleNamespace(Name="SUB_MODULE.1", PartNumber="SUB_MODULE", Position=object(), ReferenceProduct=sub_ref)
    root_prod = SimpleNamespace(
        Products=_FakeCollection([sub_inst]),
        Connections=lambda _: _FakeCollection([_FakeCst("cross_datumxy10", 1, 10.0), _FakeCst("fix_base", 0, None)]),
    )
    asm_doc = SimpleNamespace(Name="nested.CATProduct", Type="Product", Product=root_prod)
    asm_tools = MeasurementTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=asm_doc,
        app=SimpleNamespace(SystemService=_FakeSys()),
    ))
    r_asm = asm_tools.execute("catia_inspect_editable_parameters", {"editable_only": True})
    assert r_asm["ok"] is True
    assert r_asm["data"]["scope"] == "assembly"
    assert [c["full_selector"] for c in r_asm["data"]["constraints"]] == [
        "cross_datumxy10",
        "SUB_MODULE.1::datum_subxy15",
    ]
    assert r_asm["data"]["subassemblies"][0]["scope_path"] == "SUB_MODULE.1"


def test_l4_edit_formula_guard_int_coercion_and_atomic_batch(tmp_path: Path) -> None:
    part_file = tmp_path / "plate.CATPart"
    part_file.write_bytes(b"seed-v1")
    p_thick = _FakeParam("Part1\\Pad.1\\FirstLimit\\Length", 10.0)
    p_pitch = _FakeParam("Part1\\RectPattern.1\\Spacing", 25.0)
    p_cnt = _FakeParam("Part1\\RectPattern.1\\InstancesCount", 3)
    p_plane = _FakeParam("Part1\\Plane.1\\Offset", 10.0)
    rel = _FakeRelation("Formula.Z", "Pad.1\\FirstLimit\\Length", [p_plane.Name])

    class _FakeDoc:
        Name = "plate.CATPart"
        FullName = str(part_file)

        def Save(self) -> None:
            part_file.write_bytes(f"{p_thick.Value}-{p_pitch.Value}-{p_cnt.Value}".encode())

        def Close(self) -> None:
            pass

    doc = _FakeDoc()
    part = SimpleNamespace(
        Parameters=_FakeCollection([p_thick, p_pitch, p_cnt, p_plane]),
        Relations=_FakeCollection([rel]),
        Update=lambda: None,
    )
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=doc,
        get_active_part=lambda: part,
        documents=SimpleNamespace(Open=lambda p: doc),
        app=None,
    )
    tools = MeasurementTools(connection=conn)
    tools._get_inertia = lambda: {"ok": True, "data": {"volume_mm3": 1000.0 + p_cnt.Value * 10.0}}  # type: ignore[method-assign]

    # 1. Formula-driven parameter refused before write
    r_f = tools.execute("catia_l4_edit_parameter", {"name": p_plane.Name, "value": 20.0})
    assert r_f["ok"] is False
    assert r_f["code"] == "L4_FORMULA_DRIVEN"
    assert r_f["data"]["unresolved_reason"] == "FormulaDriven"
    assert r_f["data"]["write_called"] is False

    # 2. Fractional integer count rejected
    with pytest.raises(ArgumentRejected):
        tools.execute("catia_l4_edit_parameter", {"name": p_cnt.Name, "value": 3.5})

    # 3. Atomic batch: conflict on item 2 leaves item 1 untouched (zero writes)
    r_cf = tools.execute("catia_l4_edit_parameter", {
        "edits": [
            {"name": p_thick.Name, "value": 20.0, "expected_before": 10.0},
            {"name": p_pitch.Name, "value": 30.0, "expected_before": 99.0},
        ],
    })
    assert r_cf["ok"] is False
    assert r_cf["code"] == "L4_CONFLICTING_IDENTITIES"
    assert r_cf["data"]["failed_item_index"] == 1
    assert r_cf["data"]["write_called"] is False
    assert p_thick.Value == 10.0

    # 4. Atomic batch failure rolls back in memory & preserves disk SHA
    orig_sha = hashlib.sha256(part_file.read_bytes()).hexdigest()

    def boom() -> None:
        raise RuntimeError("Regen boom")

    part.Update = boom
    r_boom = tools.execute("catia_l4_edit_parameter", {
        "edits": [
            {"name": p_thick.Name, "value": 20.0, "expected_before": 10.0},
            {"name": p_cnt.Name, "value": 4, "expected_before": 3},
        ],
    })
    assert r_boom["ok"] is False
    assert r_boom["code"] == "L4_REGEN_FAILED"
    assert r_boom["data"]["rolled_back_in_memory"] is True
    assert r_boom["data"]["previous_file_preserved"] is True
    assert r_boom["data"]["initial_file_sha256"] == orig_sha
    assert p_thick.Value == 10.0
    assert p_cnt.Value == 3

    # 5. Atomic batch success coerces count to int and reloads once
    part.Update = lambda: None
    r_ok = tools.execute("catia_l4_edit_parameter", {
        "edits": [
            {"name": p_thick.Name, "value": 20.0, "expected_before": 10.0},
            {"name": p_pitch.Name, "value": 30.0, "expected_before": 25.0},
            {"name": p_cnt.Name, "value": 4.0, "expected_before": 3},
        ],
    })
    assert r_ok["ok"] is True
    assert r_ok["data"]["saved_reloaded"] is True
    assert r_ok["data"]["write_call_count"] == 3
    assert isinstance(p_cnt.Value, int) and p_cnt.Value == 4
    assert len(r_ok["data"]["edits_results"]) == 3


def test_l4_edit_nested_subassembly_saves_sub_before_parent(tmp_path: Path) -> None:
    events: list[str] = []
    root_file = tmp_path / "top.CATProduct"
    root_file.write_bytes(b"top-v1")

    class _Dim:
        def __init__(self, val: float) -> None:
            self.Value = val

    class _Cst:
        def __init__(self, name: str, val: float) -> None:
            self.Name = name
            self.Dimension = _Dim(val)

    class _Doc:
        def __init__(self, name: str, full_name: str, product: Any = None) -> None:
            self.Name = name
            self.FullName = full_name
            self.Product = product

        def Save(self) -> None:
            events.append(f"save:{self.Name}")
            if self.Name == "top.CATProduct":
                root_file.write_bytes(b"top-v2")

        def Close(self) -> None:
            events.append(f"close:{self.Name}")

    class _Sys:
        def Evaluate(self, script: str, lang: int, func: str, args: list[Any]) -> Any:
            del script, lang, args
            if func == "position_components":
                return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 25.0]
            raise AssertionError(func)

    sub_cst = _Cst("datum_subxy15", 15.0)
    sub_leaf = SimpleNamespace(Name="SUB_BLOCK.2", PartNumber="SUB_BLOCK", Position=object())
    sub_ref = SimpleNamespace(
        Products=_FakeCollection([sub_leaf]),
        Connections=lambda _: _FakeCollection([sub_cst]),
        Update=lambda: events.append("update:sub"),
    )
    sub_doc = _Doc("SUB_MODULE.CATProduct", str(tmp_path / "SUB_MODULE.CATProduct"), product=sub_ref)
    sub_ref.Parent = sub_doc
    sub_inst = SimpleNamespace(Name="SUB_MODULE.1", PartNumber="SUB_MODULE", Position=object(), ReferenceProduct=sub_ref)
    root_prod = SimpleNamespace(
        Products=_FakeCollection([sub_inst]),
        Connections=lambda _: _FakeCollection([]),
        Update=lambda: events.append("update:root"),
    )
    root_doc = _Doc("top.CATProduct", str(root_file), product=root_prod)

    tools = MeasurementTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=root_doc,
        documents=SimpleNamespace(Open=lambda p: root_doc),
        app=SimpleNamespace(SystemService=_Sys(), Documents=_FakeCollection([root_doc, sub_doc])),
    ))
    res = tools.execute("catia_l4_edit_parameter", {
        "target_kind": "assembly_constraint",
        "subassembly": "SUB_MODULE.1",
        "name": "datum_subxy15",
        "value": 25.0,
        "expected_before": 15.0,
    })
    assert res["ok"] is True
    assert res["data"]["scope_path"] == "SUB_MODULE.1"
    assert res["data"]["readback_after"] == 25.0
    assert events.index("save:SUB_MODULE.CATProduct") < events.index("save:top.CATProduct")
    assert events.index("close:top.CATProduct") < events.index("close:SUB_MODULE.CATProduct")
    assert "component_poses" in res["data"]


def test_probe_assembly_dofs_nested_both_forms() -> None:
    class _FakeConstraint:
        def __init__(self, name: str) -> None:
            self.Name = name
            self.active = True

        def IsInactive(self) -> bool:
            return not self.active

        def Deactivate(self) -> None:
            self.active = False

        def Activate(self) -> None:
            self.active = True

    class _FakeSys:
        def __init__(self, cst: _FakeConstraint) -> None:
            self.pose = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 15.0]
            self.cst = cst

        def Evaluate(self, script: str, lang: int, func: str, args: list[Any]) -> Any:
            del script, lang
            if func == "position_components":
                return list(self.pose)
            if func == "catia_mcp_set_pos":
                self.pose = [float(x) for x in args[1:13]]
                return 1
            if func == "catia_mcp_apply_move":
                if not self.cst.active:
                    self.pose[11] += float(args[12])
                return 1
            raise AssertionError(func)

    cst = _FakeConstraint("datum_subxy15")
    sys_svc = _FakeSys(cst)
    leaf = SimpleNamespace(Name="SUB_BLOCK.2", PartNumber="SUB_BLOCK", Position=object(), Move=object())
    sub_ref = SimpleNamespace(
        Products=_FakeCollection([leaf]),
        Connections=lambda _: _FakeCollection([cst]),
        Update=lambda: None,
    )
    sub_inst = SimpleNamespace(Name="SUB_MODULE.1", PartNumber="SUB_MODULE", Position=object(), ReferenceProduct=sub_ref)
    root_prod = SimpleNamespace(Products=_FakeCollection([sub_inst]), Update=lambda: None)
    doc = SimpleNamespace(Type="Product", Name="nested.CATProduct", Product=root_prod)
    tools = AssemblyTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        app=SimpleNamespace(SystemService=sys_svc),
        active_document=doc,
    ))

    r1 = tools.execute("catia_probe_assembly_dofs", {
        "component_name": "SUB_BLOCK.2",
        "subassembly": "SUB_MODULE.1",
        "suppress_constraint": "datum_subxy15",
    })
    assert r1["ok"] is True
    assert r1["data"]["scope_path"] == "SUB_MODULE.1"
    assert r1["data"]["free_dofs"] == ["translation_z"]

    r2 = tools.execute("catia_probe_assembly_dofs", {
        "component_name": "SUB_MODULE.1/SUB_BLOCK.2",
        "suppress_constraint": "datum_subxy15",
    })
    assert r2["ok"] is True
    assert r2["data"]["scope_path"] == "SUB_MODULE.1"
    assert r2["data"]["free_dofs"] == ["translation_z"]
    assert cst.active is True


def test_b30_localized_count_zero_offset_and_save_same_path(tmp_path: Path) -> None:
    # 1. Localized B30 rectangular pattern count name
    p_zh = classify_parameter_entry(
        "Part1\\零件几何体\\矩形阵列.1\\目录数字 1", 3, driven_by=[], raw_type_name="CDispatch"
    )
    assert p_zh["value_kind"] == "count"
    assert p_zh["unit"] == "count"
    assert p_zh["editable"] is True
    assert _coerce_l4_value(3, 4.0, p_zh["name"]) == 4
    assert isinstance(_coerce_l4_value(3, 4.0, p_zh["name"]), int)
    with pytest.raises(ArgumentRejected):
        _coerce_l4_value(3, 3.5, p_zh["name"])

    # 2. Zero-offset base plane/frame is ignored while nonzero unbound offset triggers risk
    p_pad = classify_parameter_entry(
        "Part1\\零件几何体\\凸台.1\\第一限制\\长度", 10.0, driven_by=[], raw_type_name="CDispatch"
    )
    p_zero_base = classify_parameter_entry(
        "Part1\\零件几何体\\sk_base_FRAME.O\\Z", 0.0, driven_by=[], raw_type_name="CDispatch"
    )
    assert detect_associativity_risks([p_pad, p_zero_base], []) == []

    p_nonzero = classify_parameter_entry(
        "Part1\\零件几何体\\sk_cbore_seed_FRAME.O\\Z", 10.0, driven_by=[], raw_type_name="CDispatch"
    )
    risks = detect_associativity_risks([p_pad, p_zero_base, p_nonzero], [])
    assert len(risks) == 1 and risks[0]["parameter"] == p_nonzero["name"]

    # 3. Implicit same-path reload calls Save() even when FullName spelling differs (e.g. 8.3 short path)
    target = tmp_path / "TANGENT_ANGLE.CATProduct"
    target.write_bytes(b"v1")
    calls: list[str] = []

    class _ShortNameDoc:
        Name = "TANGENT_ANGLE.CATProduct"
        FullName = str(tmp_path / "SHORT~1" / "TANGENT_ANGLE.CATProduct")

        def Save(self) -> None:
            calls.append("Save")
            target.write_bytes(b"v2")

        def SaveAs(self, p: str) -> None:
            calls.append(f"SaveAs:{p}")

        def Close(self) -> None:
            calls.append("Close")

    doc = _ShortNameDoc()
    tools = MeasurementTools(connection=SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=doc,
        documents=SimpleNamespace(Open=lambda p: doc),
        app=None,
    ))
    tools._save_close_reopen(
        root_doc=doc,
        doc_full=doc.FullName,
        save_target=target,
        explicit_save_as=False,
        is_assembly=True,
        owner_docs=[doc],
    )
    assert calls == ["Save", "Close"]
