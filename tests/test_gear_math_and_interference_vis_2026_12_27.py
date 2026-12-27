# -*- coding: utf-8 -*-
"""Offline tests for pure-math involute spur gear generation & interference visual diagnosis."""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from catia_mcp.assembly_audit import render_assembly_audit_markdown
from catia_mcp.gear_math import (
    center_distance_mm,
    involute_spur_gear_points,
    polygon_area_mm2,
    spur_gear_geometry,
)
from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected, is_read_only
from catia_mcp.server import CATIAMCPServer
from catia_mcp.tools.assembly import AssemblyTools
from catia_mcp.tools.sketcher import SketcherTools

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_spur_gear_geometry_matches_pump_p07_spec():
    g = spur_gear_geometry(2.5, 14, pressure_angle_deg=20.0)
    assert math.isclose(g["pitch_diameter_mm"], 35.0, abs_tol=1e-6)
    assert math.isclose(g["tip_diameter_mm"], 40.0, abs_tol=1e-6)
    assert math.isclose(g["root_diameter_mm"], 28.75, abs_tol=1e-6)
    assert math.isclose(g["base_diameter_mm"], 35.0 * math.cos(math.radians(20.0)), abs_tol=1e-5)
    assert math.isclose(center_distance_mm(2.5, 14, 14), 35.0, abs_tol=1e-6)
    assert math.isclose(
        center_distance_mm(2.5, 14, 14, profile_shift_1=0.2, profile_shift_2=-0.1),
        35.25,
        abs_tol=1e-6,
    )


def test_involute_gear_points_ccw_backlash_and_shift():
    pts_std, g_std = involute_spur_gear_points(2.5, 14, backlash_mm=0.0, flank_samples=5)
    assert polygon_area_mm2(pts_std) > 0.0
    assert g_std["area_mm2"] > 0.0
    assert len(pts_std) >= 14 * 10

    pts_bl, g_bl = involute_spur_gear_points(2.5, 14, backlash_mm=0.15, flank_samples=5)
    assert polygon_area_mm2(pts_bl) < polygon_area_mm2(pts_std)
    assert g_bl["tooth_thickness_mm"] < g_std["tooth_thickness_mm"]

    _, g_shift = involute_spur_gear_points(2.5, 14, profile_shift=0.3, flank_samples=5)
    assert g_shift["tip_diameter_mm"] > g_std["tip_diameter_mm"]
    assert g_shift["root_diameter_mm"] > g_std["root_diameter_mm"]


def test_gear_math_rejects_invalid_params():
    with pytest.raises((ArgumentOutOfRange, ArgumentRejected)):
        spur_gear_geometry(0.0, 14)
    with pytest.raises((ArgumentOutOfRange, ArgumentRejected)):
        spur_gear_geometry(2.5, 3)
    with pytest.raises((ArgumentOutOfRange, ArgumentRejected)):
        spur_gear_geometry(2.5, 14, pressure_angle_deg=2.0)
    with pytest.raises((ArgumentOutOfRange, ArgumentRejected)):
        spur_gear_geometry(2.5, 14, backlash_mm=99.0)
    with pytest.raises((ArgumentOutOfRange, ArgumentRejected)):
        involute_spur_gear_points(2.5, 14, flank_samples=1)


class _FakeFactory:
    def __init__(self) -> None:
        self.lines: list[tuple[float, float, float, float]] = []
        self.circles: list[tuple[float, float, float]] = []

    def CreateLine(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.lines.append((x1, y1, x2, y2))

    def CreateClosedCircle(self, cx: float, cy: float, r: float) -> None:
        self.circles.append((cx, cy, r))


def test_sketch_gear_registration_and_mocked_draw():
    srv = CATIAMCPServer(profile="full")
    all_names = list(srv._tool_router.keys())
    assert "catia_sketch_gear" in all_names
    assert len(all_names) == 170

    sketcher_tools = SketcherTools(srv.connection)
    assert len(sketcher_tools.get_tool_definitions()) == 20

    fake_factory = _FakeFactory()
    noted: list[dict[str, Any]] = []
    ts = sketcher_tools
    ts._active_factory = fake_factory
    ts._ensure_sketch_open = lambda: None  # type: ignore[method-assign]
    ts._note_ends = lambda a, b: None  # type: ignore[method-assign]
    ts._note_element = lambda kind, **kw: noted.append({"kind": kind, **kw})  # type: ignore[method-assign]

    res = ts._draw_gear({"module_mm": 2.5, "teeth": 14, "bore_diameter_mm": 12.0})
    assert isinstance(res, dict)
    assert res["ok"] is True
    assert res["tool"] == "catia_sketch_gear"
    assert res["data"]["pitch_diameter_mm"] == 35.0
    assert res["data"]["bore_diameter_mm"] == 12.0
    assert len(fake_factory.lines) >= 140
    assert len(fake_factory.circles) == 1
    circle_notes = [n for n in noted if n["kind"] == "circle"]
    assert len(circle_notes) == 1
    assert math.isclose(circle_notes[0]["sweep_rad"], 2.0 * math.pi, abs_tol=1e-9)

    fake_factory.lines.clear()
    fake_factory.circles.clear()
    res_solid = ts._draw_gear({"module_mm": 2.5, "teeth": 14})
    assert res_solid["ok"] is True
    assert res_solid["data"]["bore_diameter_mm"] is None
    assert len(fake_factory.circles) == 0

    with pytest.raises(ArgumentRejected):
        ts._draw_gear({"module_mm": 2.5, "teeth": 14, "bore_diameter_mm": 30.0})
    with pytest.raises(ArgumentRejected):
        ts._draw_gear({"module_mm": 2.5, "teeth": 14, "bore_diameter_mm": 0.0})


def test_render_assembly_audit_markdown_includes_interference_closeup():
    base_report = {
        "verdict": "TRUE_INTERFERENCE",
        "source": "live",
        "document": "Test.CATProduct",
        "totals": {
            "instance_count": 2,
            "unique_parts": 1,
            "total_volume_mm3": 100.0,
            "total_area_mm2": 50.0,
            "total_mass_kg": None,
            "cog_mm": [0.0, 0.0, 0.0],
        },
        "bom": [{"part_name": "P01", "part_number": "P01", "quantity": 2, "unit_volume_mm3": 50.0}],
        "clearance_summary": {
            "included": True,
            "pairs_checked": 1,
            "true_interferences": 1,
            "nominal_fits": 0,
            "overlaps": 0,
            "aabb_false_positives_eliminated": 0,
            "near": 0,
            "contacts": 0,
            "clear": 0,
            "unmeasured_instances": 0,
        },
        "issues": [
            {
                "pair": ["P01.1", "P01.2"],
                "status": "true_interference",
                "gap_mm": -4.57,
                "penetration_depth_mm": 4.57,
                "closeup_image": "C:/tmp/clash_1.jpg",
            }
        ],
    }
    md_with = render_assembly_audit_markdown(base_report)
    assert "## Interference Visual Diagnosis" in md_with
    assert "![Interference P01.1 vs P01.2]" in md_with
    assert "C:/tmp/clash_1.jpg" in md_with

    report_no_img = dict(base_report)
    report_no_img["issues"] = [{k: v for k, v in base_report["issues"][0].items() if k != "closeup_image"}]
    md_without = render_assembly_audit_markdown(report_no_img)
    assert "## Interference Visual Diagnosis" not in md_without


def test_assembly_audit_default_remains_read_only_without_closeup_dir():
    assert is_read_only("catia_assembly_audit") is True
    called = {"closeup": False}

    class _FakeConn:
        def __init__(self) -> None:
            self.active_document = None

    tools = AssemblyTools(_FakeConn())

    def _fail_if_called(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        called["closeup"] = True
        return []

    tools._capture_interference_closeups = _fail_if_called  # type: ignore[method-assign]
    res = tools._assembly_audit({
        "components": [
            {"name": "A.1", "volume_mm3": 10.0, "bbox": {"min": {"x": 0, "y": 0, "z": 0}, "max": {"x": 2, "y": 2, "z": 2}}},
            {"name": "B.1", "volume_mm3": 10.0, "bbox": {"min": {"x": 1, "y": 0, "z": 0}, "max": {"x": 3, "y": 2, "z": 2}}},
        ]
    })
    assert res["ok"] is True
    assert called["closeup"] is False


def test_example_09_info_cli():
    script = REPO_ROOT / "examples" / "09_involute_gear_pair_and_pump.py"
    proc = subprocess.run([sys.executable, str(script), "--info"], capture_output=True, text=True, check=True)
    assert "09_involute_gear_pair_and_pump.py" in proc.stdout
    assert "35.000 mm" in proc.stdout
