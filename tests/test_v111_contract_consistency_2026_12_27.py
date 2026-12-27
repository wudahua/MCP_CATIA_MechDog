# -*- coding: utf-8 -*-
"""Regression tests for MCP_CATIA_MechDog v1.1.1 external acceptance fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import catia_mcp
from catia_mcp.assembly_refs import assembly_constraints_enabled
from catia_mcp.server import CATIAMCPServer, main as server_main
from catia_mcp.tools.diagnostics import DiagnosticsTools, _CAPABILITY_CEILINGS

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_capability_summary_tracks_single_source_of_truth(monkeypatch):
    monkeypatch.delenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", raising=False)
    assert assembly_constraints_enabled() is True
    on_sum = DiagnosticsTools._capability_summary()
    assert on_sum["constraints_available"] is True
    assert on_sum["assembly_constraints"] is True
    assert on_sum["fix_constraint"] is True
    assert on_sum["parametric_assembly"] is True
    assert "catia_add_assembly_constraint" in on_sum["place_with"]

    monkeypatch.setenv("CATIA_MCP_ASSEMBLY_CONSTRAINTS", "off")
    assert assembly_constraints_enabled() is False
    off_sum = DiagnosticsTools._capability_summary()
    assert off_sum["constraints_available"] is False
    assert off_sum["assembly_constraints"] is False
    assert off_sum["fix_constraint"] is False
    assert off_sum["parametric_assembly"] is False
    assert "CATIA_MCP_ASSEMBLY_CONSTRAINTS=off" in off_sum["assembly_constraints_because"]


def test_capability_ceilings_and_tool_descriptions_have_no_stale_denials():
    cst_entry = next(
        e for e in _CAPABILITY_CEILINGS if "AddMonoEltCst" in str(e.get("member", ""))
    )
    assert cst_entry["status"] == "AVAILABLE_WITH_LIMIT"
    assert "NO ASSEMBLY CONSTRAINT CAN BE CREATED" not in cst_entry["detail"]

    srv = CATIAMCPServer(profile="full")
    defs = {
        d["name"]: d["description"]
        for m in srv._tool_modules
        for d in m.get_tool_definitions()
    }
    assert "assembly constraints are UNAVAILABLE on this build" not in defs["catia_new_product"]
    assert "catia_add_assembly_constraint" in defs["catia_new_product"]
    assert "a Fix constraint is NOT available" not in defs["catia_freeze_assembly"]
    assert "catia_add_assembly_constraint" in defs["catia_solve_alignment"]

    readme_zh = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "装配约束 / 固定件在本机构建上不可用" not in readme_zh
    assert "四个约束工具会在调用 CATIA 前直接拒答" not in readme_zh


def test_legacy_server_main_delegates_cli_subcommands(capsys):
    with pytest.raises(SystemExit) as caught:
        server_main(["doctor", "--json"])
    assert caught.value.code == 0
    out = capsys.readouterr().out.strip()
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["version"] == catia_mcp.__version__
