# -*- coding: utf-8 -*-
"""Offline unit tests for v1.14.0 tools: catia_probe_assembly_dofs & catia_l4_edit_parameter."""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.assembly.dof_probe import (
    DOF_ORDER,
    build_perturbation_matrices,
    classify_dof_probe,
)
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.measurement.l4_edit import evaluate_l4_preflight


def test_v1140_tools_registered_and_in_expected_profiles() -> None:
    full = CATIAMCPServer(profile="full")
    asm = CATIAMCPServer(profile="assembly")
    core = CATIAMCPServer(profile="core")
    drw = CATIAMCPServer(profile="drawing")
    assert len(full._tool_router) == 177
    assert "catia_probe_assembly_dofs" in full._tool_router
    assert "catia_probe_assembly_dofs" in asm._tool_router
    assert "catia_probe_assembly_dofs" not in drw._tool_router
    assert "catia_l4_edit_parameter" in full._tool_router
    assert "catia_l4_edit_parameter" in core._tool_router


def test_build_perturbation_matrices_and_classify_dof_probe() -> None:
    mats = build_perturbation_matrices(translation_mm=10.0, rotation_deg=15.0)
    assert tuple(mats.keys()) == DOF_ORDER
    assert mats["translation_x"][9:] == [10.0, 0.0, 0.0]
    assert mats["translation_y"][9:] == [0.0, 10.0, 0.0]
    assert mats["translation_z"][9:] == [0.0, 0.0, 10.0]

    base = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 5.0, 0.0, 0.0]
    moved_x = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 15.0, 0.0, 0.0]
    r_free = classify_dof_probe(base, moved_x, "translation_x")
    assert r_free == {"delta": 10.0, "unit": "mm", "free": True}
    r_locked = classify_dof_probe(base, base, "translation_y")
    assert r_locked == {"delta": 0.0, "unit": "mm", "free": False}

    ang = math.radians(15.0)
    ca, sa = math.cos(ang), math.sin(ang)
    rot_z = [ca, sa, 0.0, -sa, ca, 0.0, 0.0, 0.0, 1.0, 5.0, 0.0, 0.0]
    rr = classify_dof_probe(base, rot_z, "rotation_z")
    assert rr["unit"] == "deg"
    assert rr["free"] is True
    assert rr["delta"] == pytest.approx(15.0, abs=1e-4)

    with pytest.raises(ArgumentRejected):
        classify_dof_probe(base, base, "invalid_dof")


def test_evaluate_l4_preflight_guards() -> None:
    nf = evaluate_l4_preflight(candidates=[], expected_before=10.0)
    assert not nf["ok"] and nf["unresolved_reason"] == "NotFound"

    mc = evaluate_l4_preflight(candidates=[("A", 10.0), ("B", 10.0)], expected_before=10.0)
    assert not mc["ok"] and mc["unresolved_reason"] == "MultipleCandidates"

    mc_ok = evaluate_l4_preflight(candidates=[("A", 10.0), ("B", 10.0)], expected_before=10.0, allow_multiple=True)
    assert mc_ok["ok"] and mc_ok["candidate_count"] == 2

    cf = evaluate_l4_preflight(candidates=[("Pad.1", 18.0)], expected_before=20.0)
    assert not cf["ok"] and cf["unresolved_reason"] == "ConflictingIdentities"
    assert cf["readback_before"] == 18.0

    ok = evaluate_l4_preflight(candidates=[("Pad.1", 20.0)], expected_before=20.0)
    assert ok["ok"] and ok["readback_before"] == 20.0


def test_probe_assembly_dofs_mock_restore_and_classification() -> None:
    class FakeConstraint:
        def __init__(self, name: str) -> None:
            self.Name = name
            self.active = True
            self.events: list[str] = []

        def IsInactive(self) -> bool:
            return not self.active

        def Deactivate(self) -> None:
            self.active = False
            self.events.append("deactivate")

        def Activate(self) -> None:
            self.active = True
            self.events.append("activate")

    class FakeCollection:
        def __init__(self, items: list[Any]) -> None:
            self._items = items
            self.Count = len(items)

        def Item(self, idx: int) -> Any:
            return self._items[idx - 1]

    class FakeSys:
        def __init__(self) -> None:
            self.pose = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 5.0, 0.0, 0.0]
            self.suppressed_ref: FakeConstraint | None = None

        def Evaluate(self, script: str, lang: int, func: str, args: list[Any]) -> Any:
            del script, lang
            if func == "position_components":
                return list(self.pose)
            if func == "catia_mcp_set_pos":
                self.pose = [float(x) for x in args[1:13]]
                return 1
            if func == "catia_mcp_apply_move":
                # Only allow X translation when constraint is suppressed
                if self.suppressed_ref and not self.suppressed_ref.active:
                    self.pose[9] += float(args[10])
                return 1
            raise AssertionError(func)

    cst = FakeConstraint("Offset.4")
    fake_sys = FakeSys()
    fake_sys.suppressed_ref = cst
    comp = SimpleNamespace(Name="SLIDER.1", PartNumber="SLIDER", Position=object(), Move=object())
    prod = SimpleNamespace(
        Products=FakeCollection([comp]),
        Connections=lambda _: FakeCollection([cst]),
        Update=lambda: None,
    )
    doc = SimpleNamespace(Type="Product", Name="asm.CATProduct", Product=prod)
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        app=SimpleNamespace(SystemService=fake_sys),
        active_document=doc,
    )
    tools = AssemblyTools(connection=conn)
    res = tools.execute("catia_probe_assembly_dofs", {"component_name": "SLIDER.1", "suppress_constraint": "Offset.4"})
    assert res["ok"] is True
    assert res["data"]["free_dofs"] == ["translation_x"]
    assert len(res["data"]["locked_dofs"]) == 5
    assert res["data"]["restored"] is True
    assert res["data"]["reset_max_err_mm"] == 0.0
    assert cst.active is True
    assert cst.events == ["deactivate", "activate"]


def test_l4_edit_parameter_mock_guards_and_reload(tmp_path: Path) -> None:
    part_file = tmp_path / "plate.CATPart"
    part_file.write_bytes(b"v1-binary-bytes")

    class FakeParam:
        def __init__(self, name: str, val: float) -> None:
            self.Name = name
            self.Value = val

    class FakeParams:
        def __init__(self, items: list[FakeParam]) -> None:
            self._items = items
            self.Count = len(items)

        def Item(self, idx: int) -> FakeParam:
            return self._items[idx - 1]

    param = FakeParam("Part1\\Pad.1\\FirstLimit\\Length", 10.0)
    saved_flag = {"closed": False, "saved": False}

    class FakeDoc:
        Name = "plate.CATPart"
        FullName = str(part_file)

        def Save(self) -> None:
            saved_flag["saved"] = True
            part_file.write_bytes(f"saved-{param.Value}".encode())

        def SaveAs(self, p: str) -> None:
            Path(p).write_bytes(f"saved-{param.Value}".encode())

        def Close(self) -> None:
            saved_flag["closed"] = True

    doc = FakeDoc()
    part = SimpleNamespace(Parameters=FakeParams([param]), Update=lambda: None)
    docs = SimpleNamespace(Open=lambda p: doc)
    conn = SimpleNamespace(
        ensure_connected=lambda: None,
        active_document=doc,
        get_active_part=lambda: part,
        documents=docs,
    )
    tools = MeasurementTools(connection=conn)
    vol_state = {"v": 47214.6}
    tools._get_inertia = lambda: {"ok": True, "data": {"volume_mm3": vol_state["v"], "area_mm2": 12557.1, "center_of_gravity_mm": {"x": 0, "y": 0, "z": 5}}}  # type: ignore[method-assign]

    # 1. Conflict guard refuses before write
    r_cf = tools.execute("catia_l4_edit_parameter", {"name": param.Name, "value": 20.0, "expected_before": 18.0})
    assert r_cf["ok"] is False
    assert r_cf["code"] == "L4_CONFLICTING_IDENTITIES"
    assert r_cf["data"]["write_called"] is False
    assert param.Value == 10.0

    # 2. Failed regen discards dirty doc & preserves file SHA
    orig_sha = __import__("hashlib").sha256(part_file.read_bytes()).hexdigest()

    def boom() -> None:
        raise RuntimeError("Update failed")

    part.Update = boom
    r_fail = tools.execute("catia_l4_edit_parameter", {"name": param.Name, "value": 0.0, "expected_before": 10.0})
    assert r_fail["ok"] is False
    assert r_fail["code"] == "L4_REGEN_FAILED"
    assert r_fail["data"]["previous_file_preserved"] is True
    assert r_fail["data"]["initial_file_sha256"] == orig_sha

    # 3. Successful edit + reload + expected_volume check
    param.Value = 10.0
    part.Update = lambda: vol_state.update({"v": 95214.6})
    r_ok = tools.execute(
        "catia_l4_edit_parameter",
        {"name": param.Name, "value": 20.0, "expected_before": 10.0, "expect_volume_change": True, "expected_volume_mm3": 95214.6},
    )
    assert r_ok["ok"] is True
    assert r_ok["data"]["saved_reloaded"] is True
    assert r_ok["data"]["silent_loss_detected"] is False
    assert r_ok["data"]["post_edit_file_sha256"] != orig_sha
