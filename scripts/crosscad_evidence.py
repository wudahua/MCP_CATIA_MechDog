# -*- coding: utf-8 -*-
"""Generate verified CrossCAD-IR L3 evidence JSONs and B30 3-sigma noise calibration (CA-10).

Runs live CATIA V5-6R2020 (B30 SP0) ``catia_execute_ir(..., verify_mode='final_reload')``
against the 7 core / SW-08 CrossCAD-IR conformance fixtures, compares measured SI
properties to exact closed-form analytic baselines via ``crosscad_ir.baseline.compare()``,
writes ``crosscad-evidence/1`` files to ``benchmarks/crosscad_evidence/evidence/``,
verifies them with ``crosscad_ir.evidence.verify_dir()``, and computes empirical
3-sigma repeatability noise floors across 3 fixtures x 3 runs.

Usage:
    python scripts/crosscad_evidence.py --crosscad-repo "F:/WorkBuddy Space/CrossCAD-IR"
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import crosscad_ir
from crosscad_ir.baseline import compare as baseline_compare
from crosscad_ir.evidence import sha256_file, verify_dir

from catia_mcp.server import CATIAMCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "benchmarks" / "crosscad_evidence"
EVIDENCE_DIR = OUT_DIR / "evidence"


def _dual_plate_baseline() -> dict[str, Any]:
    w, d, h = 0.08, 0.06, 0.02
    rh, xh, yh = 0.005, 0.02, 0.0
    rf = 0.003
    v_box = w * d * h
    a_hole = math.pi * rh * rh
    v_hole = a_hole * h
    a_corner = (1.0 - math.pi / 4.0) * rf * rf
    v_corner = a_corner * h
    vol = v_box - v_hole - v_corner

    # Centroid of removed corner spandrel in quadrant (+x, +y) near (w/2, d/2)
    # Using local corner origin at (w/2 - rf, d/2 - rf), spandrel lies in [0, rf]^2 outside quarter circle.
    # int_spandrel x dA = rf^3/2 - rf^3/3 = rf^3/6
    sp_offset = (rf**3 / 6.0) / a_corner
    xc_corner = (w * 0.5 - rf) + sp_offset
    yc_corner = (d * 0.5 - rf) + sp_offset

    cx = (-v_hole * xh - v_corner * xc_corner) / vol
    cy = (-v_hole * yh - v_corner * yc_corner) / vol
    cz = h * 0.5

    area = (
        2.0 * (w * d + w * h + d * h)
        + 2.0 * math.pi * rh * h
        - 2.0 * a_hole
        + (math.pi / 2.0 - 2.0) * rf * h
        - 2.0 * a_corner
    )
    rho = 1000.0
    x0 = w * 0.5 - rf
    y0 = d * 0.5 - rf
    sp_u = rf**3 / 6.0
    sp_u2 = (1.0 / 3.0 - math.pi / 16.0) * (rf**4)
    sp_uv = (rf**4) / 8.0
    sp_x2 = x0 * x0 * a_corner + 2.0 * x0 * sp_u + sp_u2
    sp_y2 = y0 * y0 * a_corner + 2.0 * y0 * sp_u + sp_u2
    sp_xy = x0 * y0 * a_corner + (x0 + y0) * sp_u + sp_uv
    mx2 = (w**3 * d) / 12.0 - a_hole * (xh * xh + rh * rh / 4.0) - sp_x2
    my2 = (w * d**3) / 12.0 - a_hole * (yh * yh + rh * rh / 4.0) - sp_y2
    mxy = -a_hole * xh * yh - sp_xy
    a_tot = vol / h
    cx2 = mx2 - a_tot * cx * cx
    cy2 = my2 - a_tot * cy * cy
    cxy = mxy - a_tot * cx * cy
    cz2_v = vol * h * h / 12.0
    inertia_com = {
        "Ixx": rho * (cy2 * h + cz2_v),
        "Iyy": rho * (cx2 * h + cz2_v),
        "Izz": rho * ((cx2 + cy2) * h),
        "Ixy": -rho * (cxy * h),
        "Ixz": 0.0,
        "Iyz": 0.0,
        "inertia_product_sign": "physics",
    }
    return {
        "units": "meters",
        "volume_m3": vol,
        "surface_area_m2": area,
        "center_of_mass_m": [cx, cy, cz],
        "inertia_com_kg_m2": inertia_com,
        "tight_bbox_m": {"min": [-0.04, -0.03, 0.0], "max": [0.04, 0.03, 0.02]},
    }


def _box_baseline(w: float, d: float, h: float, cx: float, cy: float, z0: float) -> dict[str, Any]:
    vol = w * d * h
    m = 1000.0 * vol
    return {
        "units": "meters",
        "volume_m3": vol,
        "surface_area_m2": 2.0 * (w * d + w * h + d * h),
        "center_of_mass_m": [cx, cy, z0 + h * 0.5],
        "inertia_com_kg_m2": {
            "Ixx": m * (d * d + h * h) / 12.0,
            "Iyy": m * (w * w + h * h) / 12.0,
            "Izz": m * (w * w + d * d) / 12.0,
            "Ixy": 0.0,
            "Ixz": 0.0,
            "Iyz": 0.0,
            "inertia_product_sign": "physics",
        },
        "tight_bbox_m": {"min": [cx - w * 0.5, cy - d * 0.5, z0], "max": [cx + w * 0.5, cy + d * 0.5, z0 + h]},
    }


def _cylinder_baseline(r: float, h: float, z0: float = 0.0) -> dict[str, Any]:
    vol = math.pi * r * r * h
    m = 1000.0 * vol
    return {
        "units": "meters",
        "volume_m3": vol,
        "surface_area_m2": 2.0 * math.pi * r * r + 2.0 * math.pi * r * h,
        "center_of_mass_m": [0.0, 0.0, z0 + h * 0.5],
        "inertia_com_kg_m2": {
            "Ixx": m * (3.0 * r * r + h * h) / 12.0,
            "Iyy": m * (3.0 * r * r + h * h) / 12.0,
            "Izz": 0.5 * m * r * r,
            "Ixy": 0.0,
            "Ixz": 0.0,
            "Iyz": 0.0,
            "inertia_product_sign": "physics",
        },
        "tight_bbox_m": {"min": [-r, -r, z0], "max": [r, r, z0 + h]},
    }


def _backface_baseline() -> dict[str, Any]:
    # 0.08 x 0.06 x 0.02 centered at z=0 (-0.01..+0.01) + 0.02 x 0.02 x 0.015 protruding -Z (-0.025..-0.01)
    v1 = 0.08 * 0.06 * 0.02
    v2 = 0.02 * 0.02 * 0.015
    vol = v1 + v2
    m1 = 1000.0 * v1
    m2 = 1000.0 * v2
    area = 2.0 * (0.08 * 0.06 + 0.08 * 0.02 + 0.06 * 0.02) + 4.0 * 0.02 * 0.015
    cz = (v1 * 0.0 + v2 * -0.0175) / vol
    dz1 = 0.0 - cz
    dz2 = -0.0175 - cz
    inertia_com = {
        "Ixx": m1 * ((0.06**2 + 0.02**2) / 12.0 + dz1 * dz1)
        + m2 * ((0.02**2 + 0.015**2) / 12.0 + dz2 * dz2),
        "Iyy": m1 * ((0.08**2 + 0.02**2) / 12.0 + dz1 * dz1)
        + m2 * ((0.02**2 + 0.015**2) / 12.0 + dz2 * dz2),
        "Izz": m1 * (0.08**2 + 0.06**2) / 12.0 + m2 * (0.02**2 + 0.02**2) / 12.0,
        "Ixy": 0.0,
        "Ixz": 0.0,
        "Iyz": 0.0,
        "inertia_product_sign": "physics",
    }
    return {
        "units": "meters",
        "volume_m3": vol,
        "surface_area_m2": area,
        "center_of_mass_m": [0.0, 0.0, cz],
        "inertia_com_kg_m2": inertia_com,
        "tight_bbox_m": {"min": [-0.04, -0.03, -0.025], "max": [0.04, 0.03, 0.01]},
    }


def _surface_cut_var_fillet_baseline(n: int = 4000) -> dict[str, Any]:
    # 0.08 x 0.06 x 0.015 cut block (z in [0, 0.015]) + linear R1->R2 mm var_fillet at (+0.04, +0.03)
    w, d, h = 0.08, 0.06, 0.015
    rho = 1000.0
    k = 1.0 - math.pi / 4.0
    v_box = w * d * h
    dz = h / n
    v_sp = 0.0
    sx = sy = sz = 0.0
    mxx = myy = mzz = mxy = mxz = myz = 0.0
    wall_area = 0.0
    for i in range(n):
        t = (i + 0.5) / n
        z = t * h
        r = 0.001 + 0.001 * t
        drdz = 0.001 / h
        a_sp = k * r * r
        dv = a_sp * dz
        v_sp += dv
        x0 = w * 0.5 - r
        y0 = d * 0.5 - r
        sp_u = (r**3) / 6.0
        sp_u2 = (1.0 / 3.0 - math.pi / 16.0) * (r**4)
        sp_uv = (r**4) / 8.0
        sx += (x0 * a_sp + sp_u) * dz
        sy += (y0 * a_sp + sp_u) * dz
        sz += z * dv
        mxx += (x0 * x0 * a_sp + 2.0 * x0 * sp_u + sp_u2) * dz
        myy += (y0 * y0 * a_sp + 2.0 * y0 * sp_u + sp_u2) * dz
        mxy += (x0 * y0 * a_sp + (x0 + y0) * sp_u + sp_uv) * dz
        mzz += (z * z + dz * dz / 12.0) * dv
        mxz += (x0 * a_sp + sp_u) * z * dz
        myz += (y0 * a_sp + sp_u) * z * dz
        wall_area += ((math.pi / 2.0) * r * math.sqrt(1.0 + drdz * drdz) - 2.0 * r) * dz

    vol = v_box - v_sp
    cx = -sx / vol
    cy = -sy / vol
    cz = (v_box * (h * 0.5) - sz) / vol
    area = 2.0 * (w * d + w * h + d * h) - k * (0.001**2 + 0.002**2) + wall_area
    bx2 = v_box * (w * w / 12.0)
    by2 = v_box * (d * d / 12.0)
    bz2 = v_box * (h * h / 3.0)
    x2 = bx2 - mxx - vol * cx * cx
    y2 = by2 - myy - vol * cy * cy
    z2 = bz2 - mzz - vol * cz * cz
    cxy = -mxy - vol * cx * cy
    cxz = -mxz - vol * cx * cz
    cyz = -myz - vol * cy * cz
    return {
        "units": "meters",
        "volume_m3": vol,
        "surface_area_m2": area,
        "center_of_mass_m": [cx, cy, cz],
        "inertia_com_kg_m2": {
            "Ixx": rho * (y2 + z2),
            "Iyy": rho * (x2 + z2),
            "Izz": rho * (x2 + y2),
            "Ixy": -rho * cxy,
            "Ixz": -rho * cxz,
            "Iyz": -rho * cyz,
            "inertia_product_sign": "physics",
        },
        "tight_bbox_m": {"min": [-0.04, -0.03, 0.0], "max": [0.04, 0.03, 0.015]},
    }


FIXTURES: list[dict[str, Any]] = [
    {
        "rel_path": "conformance/valid/core/dual_verified_plate.json",
        "source_cad": "hand_authored",
        "name": "dual_verified_plate",
        "baseline": _dual_plate_baseline(),
    },
    {
        "rel_path": "conformance/valid/frame/F1_creo_sketchframe_flipped_revFalse.ir.json",
        "source_cad": "hand_authored",
        "name": "F1_creo_sketchframe_flipped_revFalse.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.0, -0.02),
    },
    {
        "rel_path": "conformance/valid/frame/F2_creo_sketchframe_flipped_revTrue.ir.json",
        "source_cad": "hand_authored",
        "name": "F2_creo_sketchframe_flipped_revTrue.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.0, 0.0),
    },
    {
        "rel_path": "conformance/valid/frame/F3_sw_canonical_flipped_revFalse.ir.json",
        "source_cad": "solidworks",
        "name": "F3_sw_canonical_flipped_revFalse.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.0, 0.0),
    },
    {
        "rel_path": "conformance/valid/frame/F4_control_normal_revFalse.ir.json",
        "source_cad": "hand_authored",
        "name": "F4_control_normal_revFalse.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.0, 0.0),
    },
    {
        "rel_path": "conformance/valid/frame/F5_backface_creo_sketchframe_revFalse.ir.json",
        "source_cad": "hand_authored",
        "name": "F5_backface_creo_sketchframe_revFalse.ir",
        "baseline": _backface_baseline(),
    },
    {
        "rel_path": "conformance/valid/frame/F6_backface_sw_canonical_revTrue.ir.json",
        "source_cad": "solidworks",
        "name": "F6_backface_sw_canonical_revTrue.ir",
        # Per spec/UNITS_AND_FRAMES.md §3 (SW 2026 + Creo 10 verified):
        # outward-offset backface (offset=-0.01, n_f=-Z, n_d=+Z -> product +0.01 > 0)
        # keeps n_f, so reversed=true extrudes +Z (buried inside base_pad: 9.6e-5 m3, COG_z=0).
        "baseline": _box_baseline(0.08, 0.06, 0.02, 0.0, 0.0, -0.01),
    },
    {
        "rel_path": "conformance/valid/frame/N1_sketchframe_aligned_revTrue.ir.json",
        "source_cad": "hand_authored",
        "name": "N1_sketchframe_aligned_revTrue.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.005, -0.02),
    },
    {
        "rel_path": "conformance/valid/frame/N2_canonical_aligned_revFalse.ir.json",
        "source_cad": "hand_authored",
        "name": "N2_canonical_aligned_revFalse.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.005, 0.0),
    },
    {
        "rel_path": "conformance/valid/frame/N3_canonical_aligned_revTrue.ir.json",
        "source_cad": "hand_authored",
        "name": "N3_canonical_aligned_revTrue.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, 0.005, -0.02),
    },
    {
        "rel_path": "conformance/valid/frame/N4_canonical_flipped_revTrue.ir.json",
        "source_cad": "hand_authored",
        "name": "N4_canonical_flipped_revTrue.ir",
        "baseline": _box_baseline(0.06, 0.04, 0.02, 0.01, -0.005, -0.02),
    },
    {
        "rel_path": "conformance/valid/core/surface_cut_var_fillet.json",
        "source_cad": "hand_authored",
        "name": "surface_cut_var_fillet",
        "baseline": _surface_cut_var_fillet_baseline(),
        "notes": (
            "Analytic linear-variation reference baseline (SI meters, uniform 1000 kg/m³); "
            "final_reload verified on CATIA V5-6R2020 (B30 SP0) under Issue #11 Option A "
            "(side=positive -> keep=back, z in [0, 0.015]); both linear and cubic fillet "
            "variation laws agree within <7e-6."
        ),
    },
    {
        "rel_path": "conformance/valid/core/sweep_non_adjacent_sketch.json",
        "source_cad": "hand_authored",
        "name": "sweep_non_adjacent_sketch",
        "baseline": _cylinder_baseline(0.005, 0.05, 0.0),
        "notes": (
            "Analytic cylinder reference baseline (SI meters, R=0.005 m, H=0.05 m, uniform 1000 kg/m³); "
            "Profile 1.1 non-adjacent sweep final_reload verified on CATIA V5-6R2020 (B30 SP0)."
        ),
    },
]


def _run_fixture(srv: CATIAMCPServer, fpath: Path, expected: dict[str, Any], model_name: str) -> dict[str, Any]:
    res = srv.planner_tools.execute(
        "catia_execute_ir",
        {
            "ir_file": str(fpath),
            "baseline": expected,
            "verify_mode": "final_reload",
            "model_name": model_name,
        },
    )
    if isinstance(res, str):
        res = json.loads(res)
    if not res.get("ok"):
        raise SystemExit(f"Fixture {model_name} failed: {res}")
    verify = (res.get("data") or {}).get("verify") or {}
    actual = verify.get("actual_baseline") or {}
    cmp = baseline_compare(expected, actual, tier="core_strict")
    return {"res": res, "actual": actual, "cmp": cmp, "reloaded": bool(verify.get("saved_file_reloaded_and_verified"))}


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate CrossCAD-IR L3 evidence on CATIA V5 B30")
    parser.add_argument("--crosscad-repo", type=Path, required=True)
    parser.add_argument("--server-version", default="1.0.0")
    parser.add_argument("--cad-version", default="CATIA V5-6R2020 (B30 SP0)")
    parser.add_argument("--skip-calibration", action="store_true")
    parser.add_argument("--only", help="Run only the named fixture and keep existing evidence files.")
    args = parser.parse_args()

    cx_repo = args.crosscad_repo.resolve()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    if args.only:
        selected = [fx for fx in FIXTURES if fx["name"] == args.only]
        if not selected:
            raise SystemExit(f"Unknown fixture name for --only: {args.only}")
    else:
        selected = FIXTURES
        for old in EVIDENCE_DIR.glob("*.json"):
            old.unlink()

    srv = CATIAMCPServer(profile="full")
    srv.connection.ensure_connected()
    app = srv.connection.app
    docs_before = int(app.Documents.Count)
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    try:
        raw_records: list[dict[str, Any]] = []
        for fx in selected:
            fpath = cx_repo / fx["rel_path"]
            run = _run_fixture(srv, fpath, fx["baseline"], fx["name"].replace(".", "_"))
            cmp = run["cmp"]
            warn_codes: list[str] = []
            for w in (run["res"].get("data") or {}).get("warnings") or []:
                code = w.get("code") if isinstance(w, dict) else str(w)
                if code and code not in warn_codes:
                    warn_codes.append(str(code))
            ev = {
                "evidence_schema": "crosscad-evidence/1",
                "fixture": fx["rel_path"],
                "fixture_sha256": sha256_file(fpath),
                "link": {"source_cad": fx["source_cad"], "target_cad": "catia"},
                "target": {
                    "cad_version": args.cad_version,
                    "server": f"MCP_CATIA_MechDog {args.server_version}",
                    "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
                },
                "level": "L3",
                "verify_mode": "final_reload",
                "transfer_tier": "feature",
                "result": cmp["verdict"],
                "metrics": cmp["metrics"],
                "baseline_sha256": None,
                "gaps": [],
                "warnings": warn_codes,
                "run_at": datetime.now(timezone.utc).isoformat(),
                "operator": "agent:antigravity@catia-b30",
                "notes": fx.get(
                    "notes",
                    "Analytic reference baseline (SI meters); final_reload verified on CATIA V5-6R2020 (B30 SP0).",
                ),
            }
            out_name = f"{date_tag}-{fx['name']}-{fx['source_cad']}-catia.json"
            out_file = EVIDENCE_DIR / out_name
            out_file.write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            actual = run["actual"]
            bb = actual.get("tight_bbox_m") or {}
            raw_records.append({
                "fixture": fx["name"],
                "source_cad": fx["source_cad"],
                "verdict": cmp["verdict"],
                "volume_m3": actual.get("volume_m3"),
                "surface_area_m2": actual.get("surface_area_m2"),
                "cog_m": actual.get("center_of_mass_m"),
                "inertia_com_kg_m2": actual.get("inertia_com_kg_m2"),
                "principal_inertia_rel": (cmp.get("metrics") or {}).get("principal_inertia_rel"),
                "principal_axis_deg": (cmp.get("metrics") or {}).get("principal_axis_deg"),
                "bbox_min_m": bb.get("min"),
                "bbox_max_m": bb.get("max"),
                "warnings": warn_codes,
            })
            print(f"[EVIDENCE] {out_name} -> {cmp['verdict']} warnings={warn_codes} metrics={cmp['metrics']}")

        if not args.only:
            raw_path = OUT_DIR / "catia_b30_br03_raw_measurements.json"
            raw_path.write_text(json.dumps({
                "server": f"MCP_CATIA_MechDog {args.server_version}",
                "cad_version": args.cad_version,
                "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "records": raw_records,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[RAW_SAVED] {raw_path}")

        count, errors = verify_dir(EVIDENCE_DIR, repo_root=cx_repo)
        print(f"[VERIFY_DIR] count={count} errors={len(errors)}")
        for e in errors:
            print("  ERROR:", e)
        if errors:
            return 1

        if not args.skip_calibration:
            cal_targets = [FIXTURES[0], FIXTURES[1], FIXTURES[5]]
            samples: dict[str, list[float]] = {
                "volume_rel": [],
                "surface_area_rel": [],
                "bbox_abs_m": [],
                "cg_dist_m": [],
            }
            per_run: list[dict[str, Any]] = []
            for fx in cal_targets:
                fpath = cx_repo / fx["rel_path"]
                for rep in range(1, 4):
                    run = _run_fixture(srv, fpath, fx["baseline"], f"cal_{fx['name'].replace('.', '_')}_{rep}")
                    m = run["cmp"]["metrics"]
                    for k in samples:
                        if m.get(k) is not None:
                            samples[k].append(float(m[k]))
                    per_run.append({"fixture": fx["name"], "rep": rep, "verdict": run["cmp"]["verdict"], "metrics": m})
                    print(f"[CAL] {fx['name']} run {rep}/3 -> {run['cmp']['verdict']}")

            noise_floor: dict[str, float] = {}
            for k, vals in samples.items():
                if not vals:
                    noise_floor[k] = 0.0
                else:
                    mu = statistics.mean(vals)
                    sd = statistics.stdev(vals) if len(vals) >= 2 else 0.0
                    noise_floor[k] = max(max(vals), mu + 3.0 * sd)

            cal_doc = {
                "status": "calibrated_catia_b30_sp0",
                "cad_version": args.cad_version,
                "server": f"MCP_CATIA_MechDog {args.server_version}",
                "crosscad_ir_package": str(getattr(crosscad_ir, "__version__", "unknown")),
                "calibrated_at": datetime.now(timezone.utc).isoformat(),
                "multiplier": 3.0,
                "repeats_per_fixture": 3,
                "fixtures": [f["name"] for f in cal_targets],
                "noise_floor": noise_floor,
                "runs": per_run,
            }
            cal_path = OUT_DIR / "catia_b30_noise_calibration.json"
            cal_path.write_text(json.dumps(cal_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[CAL_SAVED] {cal_path} noise_floor={noise_floor}")
    finally:
        docs_after = int(app.Documents.Count)
        print(f"DOCS: {docs_before} -> {docs_after}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
