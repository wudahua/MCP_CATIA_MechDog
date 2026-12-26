# -*- coding: utf-8 -*-
"""Offline tests for --profile toolset filtering."""
from __future__ import annotations

import pytest

from catia_mcp.results import ArgumentRejected
from catia_mcp.server import CATIAMCPServer, TOOL_PROFILES, parse_args


def test_full_profile_is_default_and_has_165_tools():
    srv = CATIAMCPServer()
    assert srv.profile == "full"
    assert len(srv._tool_router) == 165
    assert srv.diagnostics_tools.tool_count == 165
    assert srv.diagnostics_tools.profile == "full"


@pytest.mark.parametrize("profile", ["core", "solid", "surface", "assembly", "drawing"])
def test_narrowed_profiles_are_strict_subsets_with_diagnostics_and_planner(profile):
    full = CATIAMCPServer(profile="full")
    sub = CATIAMCPServer(profile=profile)
    assert sub.profile == profile
    assert 0 < len(sub._tool_router) < len(full._tool_router)
    assert set(sub._tool_router).issubset(full._tool_router)
    for essential in ("catia_diagnose", "catia_server_info", "catia_run_plan"):
        assert essential in sub._tool_router
    assert sub.diagnostics_tools.tool_count == len(sub._tool_router)
    assert sub.diagnostics_tools.profile == profile


def test_assembly_and_drawing_profile_boundaries():
    asm = CATIAMCPServer(profile="assembly")
    assert "catia_solve_alignment" in asm._tool_router
    assert "catia_set_component_transform" in asm._tool_router
    assert "catia_drawing_add_view" not in asm._tool_router

    drw = CATIAMCPServer(profile="drawing")
    assert "catia_new_drawing" in drw._tool_router
    assert "catia_import_drawing" in drw._tool_router
    assert "catia_gsd_split" not in drw._tool_router


def test_invalid_profile_is_rejected():
    with pytest.raises(ArgumentRejected) as caught:
        CATIAMCPServer(profile="nonexistent")
    assert caught.value.code == "BAD_ARGUMENT"


def test_parse_args_and_env_var_profile(monkeypatch):
    monkeypatch.delenv("CATIA_MCP_PROFILE", raising=False)
    assert parse_args([]).profile == "full"
    assert parse_args(["--profile", "assembly"]).profile == "assembly"
    monkeypatch.setenv("CATIA_MCP_PROFILE", "solid")
    assert parse_args([]).profile == "solid"
    assert set(TOOL_PROFILES) == {"full", "core", "solid", "surface", "assembly", "drawing"}
