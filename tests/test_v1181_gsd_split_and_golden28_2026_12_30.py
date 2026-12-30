# -*- coding: utf-8 -*-
"""Offline tests for GSD sweeps/engrave split and golden_suite 28 scenarios."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_sweeps_and_engrave_split_cleanly() -> None:
    gsd_dir = REPO_ROOT / "catia_mcp" / "tools" / "gsd"
    assert (gsd_dir / "sweeps.py").is_file()
    assert (gsd_dir / "engrave.py").is_file()
    assert not (gsd_dir / "sweeps_and_engrave.py").exists()

    from catia_mcp.tools.gsd import GSDTools

    defs = GSDTools(None).get_tool_definitions()  # type: ignore[arg-type]
    assert len(defs) == 43


def test_no_catia_mcp_module_reaches_2950_lines() -> None:
    offenders = []
    for path in sorted((REPO_ROOT / "catia_mcp").rglob("*.py")):
        n = sum(1 for _ in path.open(encoding="utf-8", errors="ignore"))
        if n >= 2950:
            offenders.append((n, str(path.relative_to(REPO_ROOT))))
    assert offenders == [], offenders


def test_golden_suite_has_28_scenarios() -> None:
    spec = importlib.util.spec_from_file_location("golden_suite_28", REPO_ROOT / "scripts" / "golden_suite.py")
    assert spec and spec.loader
    gs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gs)
    assert len(gs.SCENARIOS) >= 28
    names = {nm for nm, _fn in gs.SCENARIOS}
    for req in (
        "26_rect_pattern_neg_dir_and_tangent_chamfer_roundtrip",
        "27_surface_sweep_trim_thicken_mirror_body_roundtrip",
        "28_gsd_3d_associative_sweep_pappus_update",
    ):
        assert req in names, req
