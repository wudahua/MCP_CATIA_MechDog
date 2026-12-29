# -*- coding: utf-8 -*-
"""Offline geometry & contract tests for examples/11_gear_pump_assembly.py
and examples/def_gearbox_replayer.py + examples/12_def_gearbox_differential.py.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GP_SCRIPT = REPO_ROOT / "examples" / "11_gear_pump_assembly.py"
DG_REPLAYER = REPO_ROOT / "examples" / "def_gearbox_replayer.py"
DG_SCRIPT = REPO_ROOT / "examples" / "12_def_gearbox_differential.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_gear_pump_contours_closed_and_s05_short_arcs() -> None:
    gp = _load_module("gp6_mod", GP_SCRIPT)
    for label, segs in (
        ("S01", gp.build_s01_body_outline()),
        ("S11", gp.build_s11_foot_outline()),
        ("S02", gp.build_s02_gear_cavity()),
        ("S05", gp.build_s05_tooth_space()),
    ):
        assert gp.contour_closure_error(segs) < 1e-9, f"{label} contour not closed"
        assert gp.contour_radial_error(segs) < 1e-9, f"{label} radial error too large"

    # Regression check: S05 tooth space must use four short (< 90°) arcs so the gear center is preserved.
    s05 = gp.build_s05_tooth_space()
    assert len(s05) == 4
    for idx, seg in enumerate(s05):
        cx, cy = seg["center"]
        x1, y1 = seg["start"]
        x2, y2 = seg["end"]
        a1 = math.atan2(y1 - cy, x1 - cx)
        a2 = math.atan2(y2 - cy, x2 - cx)
        delta_ccw = (a2 - a1) % (2.0 * math.pi)
        sweep = delta_ccw if seg["ccw"] else (2.0 * math.pi - delta_ccw) % (2.0 * math.pi)
        assert math.degrees(sweep) < 90.0, f"S05 seg {idx} sweep={math.degrees(sweep):.2f}° >= 90°"


def test_gear_pump_instances_orthonormal_and_cli_info() -> None:
    gp = _load_module("gp6_mod_inst", GP_SCRIPT)
    assert len(gp.PART_SLUGS) == 11
    insts = gp.assembly_instances_v4()
    assert len(insts) == 18
    for item in insts:
        det = gp._mat_det(item["rot"])
        assert abs(det - 1.0) < 1e-6, f"{item['id']} det={det}"

    proc = subprocess.run(
        [sys.executable, str(GP_SCRIPT), "--info"],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(REPO_ROOT),
    )
    info = json.loads(proc.stdout)
    assert info["unique_parts"] == 11
    assert info["instances"] == 18
    assert info["s01_segments"] == 30
    assert info["s01_closure_err_mm"] < 1e-9
    assert info["s05_closure_err_mm"] < 1e-9


def test_def_gearbox_appendix_i_and_cli_info() -> None:
    dg = _load_module("def_gearbox_replayer", DG_REPLAYER)
    if not dg.DEFAULT_SPEC_PATH.is_file():
        pytest.skip(f"External Def Gearbox TXT spec not present: {dg.DEFAULT_SPEC_PATH}")

    data = dg.load_def_gearbox_data()
    assert len(data["parts"]) == 8
    assert len(data["instances"]) == 7
    assert len(data["mates"]) == 18

    dg_main = _load_module("dg_main_mod", DG_SCRIPT)
    for inst in data["instances"]:
        rot, _ = dg_main._row_major_13_to_rot_trans_mm(inst["A"])
        det = dg_main._mat_det(rot)
        assert abs(det - 1.0) < 1e-6, f"{inst['id']} det={det}"

    # Part1 Cox-de Boor NURBS spline endpoints must match exact Appendix I coordinates (m).
    n1 = data["resources"]["artifacts"]["Part1"]["ir_graph"]["nodes"][0]
    sp = next(e for e in n1["profile"] if e["kind"] == "spline")
    pts = dg.eval_bspline_2d(sp["control_points"], int(sp["order"]), sp["knots"], num_samples=33)
    assert len(pts) == 33
    assert math.hypot(pts[0][0] - 0.0465, pts[0][1] - 0.02375) < 1e-6
    assert math.hypot(pts[-1][0] - 0.0, pts[-1][1] - 0.0325) < 1e-6

    # gear1 tooth station closing arc endpoints must match station curve ends without bowtie flip.
    rec = data["resources"]["artifacts"]["gear1"]["out2_recipe"]
    for st in rec["tooth"]["stations"]:
        spts = dg._draw_gear_station_pts(st)
        arc = st["arc"]
        arc_s = (arc["start"][0] * 1000.0, arc["start"][1] * 1000.0)
        arc_e = (arc["end"][0] * 1000.0, arc["end"][1] * 1000.0)
        assert math.hypot(spts[-1][0] - arc_s[0], spts[-1][1] - arc_s[1]) < 1e-3
        assert math.hypot(spts[0][0] - arc_e[0], spts[0][1] - arc_e[1]) < 1e-3

    proc = subprocess.run(
        [sys.executable, str(DG_SCRIPT), "--info"],
        capture_output=True,
        text=True,
        check=True,
        cwd=str(REPO_ROOT),
    )
    info = json.loads(proc.stdout)
    assert info["unique_parts"] == 8
    assert info["instances"] == 7
    assert info["mates"] == 18
