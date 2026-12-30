# -*- coding: utf-8 -*-
"""Offline CI gate for v1.17.1: validate all embedded golden_suite IRs + runtime guards."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from crosscad_ir import validate as cx_validate

from catia_mcp import cli
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.lowering.assembly import lower_mate
from catia_mcp.tools.diagnostics import DiagnosticsTools

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_golden():
    spec = importlib.util.spec_from_file_location("golden_suite_gate", REPO_ROOT / "scripts" / "golden_suite.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _capture_golden_irs() -> list[tuple[str, dict]]:
    """Run CrossCAD-IR golden scenarios against a mock server and capture every IR payload."""
    gs = _load_golden()
    captured: list[tuple[str, dict]] = []

    class _FakeDocs:
        Count = 0

        def Item(self, _idx: int):
            raise AssertionError("No COM document expected in offline IR capture")

    class _FakeApp:
        Documents = _FakeDocs()

    class _FakeConn:
        app = _FakeApp()
        active_document = None

    class _CaptureStop(RuntimeError):
        pass

    def _intercept(label: str):
        def _exec(tool_name: str, args: dict):
            if tool_name == "catia_execute_ir":
                if isinstance(args.get("ir"), dict):
                    captured.append((f"{label}:inline", args["ir"]))
                if args.get("ir_file"):
                    top_path = Path(args["ir_file"])
                    root = top_path.parent.parent if top_path.parent.name.lower() == "assemblies" else top_path.parent
                    for jf in sorted(root.rglob("*.ir.json")):
                        captured.append((f"{label}:{jf.relative_to(root).as_posix()}", json.loads(jf.read_text(encoding="utf-8"))))
                raise _CaptureStop()
            return json.dumps({"ok": True, "data": {}})

        return _exec

    for label, fn in (
        ("s19", gs.s19_nested_subassembly_and_datum_mates),
        ("s20", gs.s20_crosscad_region_anchors_2d_roundtrip),
        ("s24", gs.s24_nonrect_surface_planar_offset_and_export_roundtrip),
        ("s25", gs.s25_nested_subasm_6dof_probe_and_l4_edit),
        ("s26", gs.s26_rect_pattern_neg_dir_and_tangent_chamfer_roundtrip),
        ("s27", gs.s27_surface_sweep_trim_thicken_mirror_body_roundtrip),
        ("s29", gs.s29_v14_multiaxis_threaded_hole_and_external_thread_roundtrip),
        ("s30", gs.s30_v14_through_cosmetic_thread_and_hole_user_pattern_export),
        ("s31", gs.s31_v14_associative_visor_export_mirror_body_and_l4_radius_edit),
    ):
        srv = types.SimpleNamespace(connection=_FakeConn(), _execute_tool=_intercept(label))
        with pytest.raises(_CaptureStop):
            fn(srv)
    return captured


def test_all_embedded_golden_suite_irs_validate_and_compile() -> None:
    captured = _capture_golden_irs()
    labels = [lbl for lbl, _ in captured]
    # s19 (3) + s20 + s24 + s25 (3) + s26 + s27 + s29 + s30 + s31 = 13 IR payloads
    assert len(captured) == 13, f"Expected 13 captured IRs, got {labels}"
    for label, ir_doc in captured:
        rep = cx_validate(ir_doc)
        assert rep.ok is True and rep.errors == [], f"{label} validate failed: {rep.errors}"
        plan = compile_ir_to_plan(ir_doc)
        assert plan.ok is True and plan.errors == [] and plan.gaps == [], (
            f"{label} compile failed: errors={plan.errors} gaps={plan.gaps}"
        )


def test_lower_mate_preserves_origin_anchor_verified_on_non_datum() -> None:
    node = {
        "id": "m_coinc",
        "type": "mate",
        "mate_type": "coincident",
        "sides": [
            {
                "component": "a",
                "kind": "face",
                "anchor": {
                    "kind": "plane",
                    "near": [0.0, 0.0, 0.0],
                    "dir": [0.0, 0.0, 1.0],
                    "origin_anchor_verified": True,
                },
            },
            {
                "component": "b",
                "kind": "face",
                "anchor": {
                    "kind": "plane",
                    "near": [0.0, 0.0, 0.01],
                    "dir": [0.0, 0.0, 1.0],
                    "origin_anchor_verified": False,
                },
            },
        ],
    }
    steps = lower_mate(node, {"component_ids": {"a", "b"}})
    assert len(steps) == 1
    e1 = steps[0]["args"]["element1"]["anchor"]
    e2 = steps[0]["args"]["element2"]["anchor"]
    assert e1.get("origin_anchor_verified") is True
    assert "origin_anchor_verified" not in e2


@pytest.mark.parametrize(
    ("fake_ver", "exp_profiles", "exp_level"),
    [
        ("1.4.0", ["1.4", "1.3", "1.2", "1.1", "1.0"], "L4"),
        ("1.3.2", ["1.3", "1.2", "1.1", "1.0"], "L4"),
        ("1.3.0", ["1.3", "1.2", "1.1", "1.0"], "L3"),
        ("1.2.1", ["1.2", "1.1", "1.0"], "L3"),
        (None, [], "unavailable"),
    ],
)
def test_server_info_computes_crosscad_capabilities_dynamically(
    fake_ver: str | None,
    exp_profiles: list[str],
    exp_level: str,
) -> None:
    diag = DiagnosticsTools(connection=None)
    diag.tool_count = 177
    if fake_ver is None:
        with patch.dict(sys.modules, {"crosscad_ir": None}):
            res = diag._server_info_tool()
    else:
        fake_mod = types.SimpleNamespace(__version__=fake_ver)
        with patch.dict(sys.modules, {"crosscad_ir": fake_mod}):
            res = diag._server_info_tool()
    cx = res["data"]["crosscad"]
    assert cx["profiles_supported"] == exp_profiles
    assert cx["conformance_level"] == exp_level


def test_write_client_config_warns_on_existing_catia_server(tmp_path: Path) -> None:
    cfg_file = tmp_path / "mcp.json"
    cfg_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "MCP_CATIA_MechDog": {"command": "python", "args": ["-m", "catia_mcp.cli"]},
                    "other": {"command": "node", "args": ["server.js"]},
                }
            }
        ),
        encoding="utf-8",
    )
    res = cli.write_client_config(
        "workbuddy",
        profile="solid",
        config_path=str(cfg_file),
        server_name="catia-v5",
        dry_run=True,
    )
    assert res["ok"] is True
    assert res["existing_catia_servers"] == ["MCP_CATIA_MechDog"]
    assert any("MCP_CATIA_MechDog" in w for w in res["warnings"])

    # Updating in place under the same key emits no duplicate warning
    res_same = cli.write_client_config(
        "workbuddy",
        profile="solid",
        config_path=str(cfg_file),
        server_name="MCP_CATIA_MechDog",
        dry_run=True,
    )
    assert res_same["existing_catia_servers"] == []
    assert res_same["warnings"] == []
