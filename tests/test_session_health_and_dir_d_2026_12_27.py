# -*- coding: utf-8 -*-
"""Direction C + D tests: session health, doctor CLI, and assembly audit (2026-12-27)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from catia_mcp import cli
from catia_mcp.assembly_audit import aabb_pair_clearance, audit_assembly_records
from catia_mcp.connection import (
    CATIAConnection,
    HEALTH_DEGRADED,
    HEALTH_DISCONNECTED,
    HEALTH_HEALTHY,
    HEALTH_RECONNECTING,
    is_com_disconnect_error,
)
from catia_mcp.results import is_read_only
from catia_mcp.server import CATIAMCPServer
from tests.test_argument_envelopes import scan_bare_raises
from tests.test_server_gate_offline_tools_2026_12_12 import bare_tools


# ─────────────────────── Direction C: Session Health ────────────────────────


def test_is_com_disconnect_error_classification() -> None:
    class _ComErr(Exception):
        def __init__(self, msg: str, hresult: int | None = None) -> None:
            super().__init__(msg)
            self.hresult = hresult

    assert is_com_disconnect_error(_ComErr("boom", hresult=-2147023174)) is True
    assert is_com_disconnect_error(_ComErr("boom", hresult=-2147417848)) is True
    assert is_com_disconnect_error(RuntimeError("RPC server is unavailable")) is True
    assert is_com_disconnect_error(RuntimeError("RPC 服务器不可用")) is True
    assert is_com_disconnect_error(RuntimeError("0x800706BA")) is True
    assert is_com_disconnect_error(ValueError("ordinary argument error")) is False
    assert is_com_disconnect_error(RuntimeError("UpdateObject failed")) is False


def test_connection_health_state_machine_and_handle_cleanup() -> None:
    conn = CATIAConnection()
    assert conn.health_state == HEALTH_DISCONNECTED
    assert conn.health_report()["attached"] is False

    # Populate stale session state
    conn.app = SimpleNamespace(Caption="CATIA V5")
    conn.last_sketch = object()
    conn.open_sketch = "Sketch.1"
    conn.active_body = object()
    conn.last_part_name = "Part1.CATPart"
    conn.sketch_outlines["Part1.CATPart::Sketch.1"] = {"elements": []}
    conn.sketch_aliases["Part1.CATPart::old"] = "new"
    conn.owned_points["Part1.CATPart::S1"] = ["Pt.1"]
    conn.mark_health(HEALTH_HEALTHY, reason="attached_running")
    assert conn.health_state == HEALTH_HEALTHY

    # Simulate disconnect via handle_com_disconnect
    report = conn.handle_com_disconnect(
        RuntimeError("RPC_E_DISCONNECTED"), tool="catia_pad"
    )
    assert report["state"] == HEALTH_DEGRADED
    assert report["attached"] is False
    assert report["recovery_count"] == 1
    assert conn.last_sketch is None
    assert conn.open_sketch is None
    assert conn.active_body is None
    assert conn.last_part_name is None
    assert conn.sketch_outlines == {}
    assert conn.sketch_aliases == {}
    assert conn.owned_points == {}
    assert report["last_event"]["cleared_handles"]["handles"] == 4

    # Simulate reconnecting -> healthy -> explicit disconnect
    conn.mark_health(HEALTH_RECONNECTING, reason="reconnect_attempt")
    assert conn.health_state == HEALTH_RECONNECTING
    conn.mark_health(HEALTH_HEALTHY, reason="attached_running")
    assert conn.health_state == HEALTH_HEALTHY
    conn.disconnect()
    assert conn.health_state == HEALTH_DISCONNECTED

    # Simulate dead Caption probe inside is_connected
    class _DeadApp:
        @property
        def Caption(self) -> str:
            raise RuntimeError("0x800706BA")

    conn.app = _DeadApp()
    conn.last_sketch = object()
    conn.mark_health(HEALTH_HEALTHY, reason="reattached")
    assert conn.is_connected is False
    assert conn.health_state == HEALTH_DEGRADED
    assert conn.recovery_count == 2
    assert conn.last_sketch is None


def test_server_boundary_catches_com_disconnect_and_exposes_health() -> None:
    srv = CATIAMCPServer()
    srv.connection.app = SimpleNamespace(Caption="CATIA V5")
    srv.connection.last_sketch = object()
    srv.connection.mark_health(HEALTH_HEALTHY, reason="attached_running")
    srv.part_design_tools.execute = lambda name, args: (_ for _ in ()).throw(
        RuntimeError("RPC server is unavailable (0x800706BA)")
    )
    res = srv._execute_tool("catia_pad", {"height": 10.0})
    assert res.isError is True
    sc = res.structuredContent
    assert sc is not None
    assert sc["code"] == "COM_DISCONNECTED"
    assert sc["data"]["session_health"]["state"] == HEALTH_DEGRADED
    assert sc["data"]["session_health"]["recovery_count"] == 1
    assert srv.connection.last_sketch is None

    # catia_server_info must report session_health without touching COM
    info = srv._execute_tool("catia_server_info", {})
    assert info.isError is not True
    assert info.structuredContent["data"]["session_health"]["state"] == HEALTH_DEGRADED
    assert info.structuredContent["data"]["catia"]["connection_attempted"] is False


# ─────────────────────── Direction D1: doctor CLI ───────────────────────────


def test_doctor_json_profile_and_client_config(capsys) -> None:
    rc = cli.doctor("0.4.2", as_json=True, profile="core", client="claude")
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["profile"] == "core"
    assert 0 < payload["profile_tool_count"] < 173
    cfg = payload["client_config"]
    assert cfg["client"] == "claude"
    assert "catia-v5" in cfg["mcpServers"]
    assert "--profile" in cfg["mcpServers"]["catia-v5"]["args"]
    assert "core" in cfg["mcpServers"]["catia-v5"]["args"]


def test_doctor_backward_compatible_single_arg(capsys) -> None:
    rc = cli.doctor("0.4.2")
    assert rc == 0
    out = capsys.readouterr().out
    assert "catia-mcp 0.4.2" in out


# ──────────────────── Direction D2: Assembly Audit ──────────────────────────


def test_aabb_pair_clearance_states() -> None:
    base = {"min": [0, 0, 0], "max": [10, 10, 10]}
    ov = aabb_pair_clearance(base, {"min": [5, 5, 5], "max": [15, 15, 15]})
    assert ov["status"] == "overlap"
    assert ov["overlap_volume_mm3"] == pytest.approx(125.0)

    touch = aabb_pair_clearance(base, {"min": [10.02, 0, 0], "max": [20, 10, 10]})
    assert touch["status"] == "touching"
    assert touch["clearance_mm"] == 0.0

    near = aabb_pair_clearance(
        base, {"min": [10.5, 0, 0], "max": [20, 10, 10]}, clearance_threshold_mm=1.0
    )
    assert near["status"] == "near"
    assert near["clearance_mm"] == pytest.approx(0.5)

    far = aabb_pair_clearance(
        base, {"min": [15, 0, 0], "max": [25, 10, 10]}, clearance_threshold_mm=1.0
    )
    assert far["status"] == "clear"
    assert far["clearance_mm"] == pytest.approx(5.0)


def test_audit_assembly_records_bom_cog_and_verdicts() -> None:
    comps = [
        {
            "name": "P1.1",
            "part_number": "PLATE",
            "volume_mm3": 1000.0,
            "area_mm2": 600.0,
            "mass_kg": 1.0,
            "center_of_gravity_mm": [0, 0, 0],
            "bbox": {"min": [0, 0, 0], "max": [10, 10, 10]},
        },
        {
            "name": "P1.2",
            "part_number": "PLATE",
            "volume_mm3": 1000.0,
            "area_mm2": 600.0,
            "mass_kg": 3.0,
            "center_of_gravity_mm": [20, 0, 0],
            "bbox": {"min": [15, 0, 0], "max": [25, 10, 10]},
        },
    ]
    res = audit_assembly_records(comps)
    assert res["verdict"] == "CLEAR"
    assert len(res["bom"]) == 1
    assert res["bom"][0]["quantity"] == 2
    assert res["totals"]["total_volume_mm3"] == 2000.0
    assert res["totals"]["total_mass_kg"] == 4.0
    # Mass-weighted COG: (1*0 + 3*20) / 4 = 15.0
    assert res["totals"]["center_of_gravity_mm"] == {"x": 15.0, "y": 0.0, "z": 0.0}
    assert res["totals"]["cog_basis"] == "mass_weighted"

    # Missing bbox triggers INCOMPLETE
    inc = audit_assembly_records([{"name": "X.1", "volume_mm3": 10.0}])
    assert inc["verdict"] == "INCOMPLETE"


def test_server_assembly_audit_runs_offline_via_no_session() -> None:
    srv = CATIAMCPServer()

    class _NoConnect:
        def ensure_connected(self) -> None:
            raise AssertionError("ensure_connected must not be called for literal audit")

    srv.connection = _NoConnect()
    srv.assembly_tools.conn = srv.connection

    res = srv._execute_tool("catia_assembly_audit", {
        "components": [
            {
                "name": "A.1",
                "part_number": "A",
                "volume_mm3": 1000.0,
                "bbox": {"min": [0, 0, 0], "max": [10, 10, 10]},
            },
            {
                "name": "B.1",
                "part_number": "B",
                "volume_mm3": 500.0,
                "bbox": {"min": [5, 0, 0], "max": [15, 10, 10]},
            },
        ],
    })
    assert res.isError is not True
    sc = res.structuredContent
    assert sc is not None
    assert sc["ok"] is True and sc["code"] == "OK"
    assert sc["tool"] == "catia_assembly_audit"
    assert sc["effects"]["modified"] is False
    assert sc["data"]["verdict"] == "INTERFERENCE_SUSPECTED"
    assert sc["data"]["clearance_summary"]["overlaps"] == 1
    assert is_read_only("catia_assembly_audit") is True


def test_zero_baseline_ast_gates_stay_clean() -> None:
    tools_dir = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools"
    assert bare_tools(tools_dir) == set()
    assert scan_bare_raises() == []
