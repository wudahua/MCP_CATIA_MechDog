# -*- coding: utf-8 -*-
"""Baseline conversion and comparison wrapper around ``crosscad_ir.baseline`` (zero COM)."""

from __future__ import annotations

import inspect
import math
from typing import Any

from crosscad_ir import baseline as cx_baseline

from catia_mcp.crosscad.units import _cross, _dot, _norm, vec_mm_to_m

_SUPPORTS_OUTPUT_KIND = "output_kind" in inspect.signature(cx_baseline.compare).parameters
_STANDARD_METRICS: tuple[str, ...] = (
    "volume_rel",
    "surface_area_rel",
    "bbox_abs_m",
    "cg_dist_m",
    "principal_inertia_rel",
    "principal_axis_deg",
)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_vec3(val: Any) -> bool:
    return isinstance(val, (list, tuple)) and len(val) == 3 and all(_is_finite_num(c) for c in val)


def _extract_bbox(d: dict[str, Any]) -> tuple[list[float], list[float]] | None:
    bb = d.get("tight_bbox_m") or d.get("bounding_box")
    if isinstance(bb, dict) and _is_vec3(bb.get("min")) and _is_vec3(bb.get("max")):
        return [float(c) for c in bb["min"]], [float(c) for c in bb["max"]]
    return None


def _extract_cg(d: dict[str, Any]) -> list[float] | None:
    cg = d.get("center_of_mass_m")
    if cg is None:
        cg = d.get("area_centroid_m")
    if cg is None:
        cg = d.get("cog_m")
    if _is_vec3(cg):
        return [float(c) for c in cg]
    return None


def _compare_open_sheet_fallback(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    tier: str = "core_strict",
) -> dict[str, Any]:
    """Open-sheet comparator matching CrossCAD-IR PR #110 for packages < 1.4.2."""
    tol = cx_baseline.APPROX_TOLERANCES if tier == "approximated" else cx_baseline.DEFAULT_CORE_TOLERANCES
    metrics: dict[str, float | None] = {k: None for k in _STANDARD_METRICS}
    failures: list[str] = []
    unknowns: list[str] = []

    if expected.get("bbox_is_conservative") is True or actual.get("bbox_is_conservative") is True:
        unknowns.append("bbox_is_conservative=true cannot be compared against tight_bbox_m")

    ea, aa = expected.get("surface_area_m2"), actual.get("surface_area_m2")
    if _is_finite_num(ea) and _is_finite_num(aa) and abs(float(ea)) > 1e-18:
        arel = abs(float(aa) - float(ea)) / abs(float(ea))
        metrics["surface_area_rel"] = arel
        if arel > tol.surface_area_rel:
            failures.append(f"surface_area_rel={arel:.3e} > {tol.surface_area_rel:.3e}")
    else:
        unknowns.append("surface_area_m2 missing or zero")

    ebb, abb = _extract_bbox(expected), _extract_bbox(actual)
    if ebb and abb:
        bdiff = max(
            max(abs(a - b) for a, b in zip(ebb[0], abb[0])),
            max(abs(a - b) for a, b in zip(ebb[1], abb[1])),
        )
        metrics["bbox_abs_m"] = bdiff
        if bdiff > tol.bbox_abs_m:
            failures.append(f"bbox_abs_m={bdiff:.3e} > {tol.bbox_abs_m:.3e}")
    else:
        unknowns.append("tight_bbox_m missing")

    ecg, acg = _extract_cg(expected), _extract_cg(actual)
    if ecg and acg:
        cdist = math.sqrt(sum((a - b) ** 2 for a, b in zip(ecg, acg)))
        metrics["cg_dist_m"] = cdist
        if cdist > tol.cg_dist_m:
            failures.append(f"cg_dist_m={cdist:.3e} > {tol.cg_dist_m:.3e}")
    else:
        unknowns.append("area_centroid_m/center_of_mass_m missing")

    for count_key in ("solid_count", "body_count"):
        val = actual.get(count_key)
        if _is_finite_num(val) and float(val) > 0:
            failures.append(f"open_sheet fake solid: {count_key}={val} > 0")
            break
    else:
        av = actual.get("volume_m3")
        if _is_finite_num(av) and float(av) > 1e-12:
            failures.append(f"open_sheet fake solid: volume_m3={float(av):.3e} > 1.000e-12")

    for int_key in ("boundary_loops", "connected_components"):
        if int_key in expected and expected.get(int_key) is not None:
            exp_i = expected[int_key]
            act_i = actual.get(int_key)
            if act_i is None or isinstance(act_i, bool) or not isinstance(act_i, int):
                unknowns.append(f"{int_key} missing")
            elif int(act_i) != int(exp_i):
                failures.append(f"{int_key}={act_i} != expected {exp_i}")

    if "signed_shift_m" in expected and _is_finite_num(expected.get("signed_shift_m")):
        exp_s = float(expected["signed_shift_m"])
        act_s = actual.get("signed_shift_m")
        if not _is_finite_num(act_s):
            unknowns.append("signed_shift_m missing")
        elif abs(float(act_s) - exp_s) > tol.cg_dist_m:
            failures.append(f"signed_shift_abs_m={abs(float(act_s) - exp_s):.3e} > {tol.cg_dist_m:.3e}")

    if "normal_dir" in expected and expected.get("normal_dir") is not None:
        en_raw = expected["normal_dir"]
        an_raw = actual.get("normal_dir")
        if not _is_vec3(an_raw):
            unknowns.append("normal_dir missing")
        elif not _is_vec3(en_raw):
            unknowns.append("expected normal_dir invalid")
        else:
            en = _norm([float(c) for c in en_raw])
            an = _norm([float(c) for c in an_raw])
            dot_val = _dot(en, an)
            cross_n = math.sqrt(sum(c * c for c in _cross(en, an)))
            ang_deg = math.degrees(math.atan2(cross_n, dot_val))
            max_ang = 0.5 if tol.name == "core_strict" else 2.0
            if dot_val < 0.0:
                failures.append(f"normal reversed (angle={ang_deg:.4f} deg)")
            elif ang_deg > max_ang:
                failures.append(f"normal_deg={ang_deg:.4f} > {max_ang:.4f}")

    if failures:
        verdict = "FAIL"
    elif unknowns:
        verdict = "UNKNOWN"
    else:
        verdict = "PASS_APPROXIMATED" if tier == "approximated" else "PASS_CORE_STRICT"

    na_metrics = {"volume_rel", "principal_inertia_rel", "principal_axis_deg"}
    metric_states = {
        key: ("measured" if metrics.get(key) is not None else ("not_applicable" if key in na_metrics else "unmeasured"))
        for key in _STANDARD_METRICS
    }
    return {
        "verdict": verdict,
        "output_kind": "open_sheet",
        "tier": tol.name,
        "capped": bool(tier == "approximated"),
        "metrics": metrics,
        "metric_states": metric_states,
        "failures": failures,
        "unknowns": unknowns,
    }


def _extract_physics_inertia_com(inertia_data: dict[str, Any]) -> dict[str, Any] | None:
    mat = inertia_data.get("inertia_matrix_kg_m2")
    if not isinstance(mat, (list, tuple)) or len(mat) != 3:
        return None
    rows: list[list[float]] = []
    for row in mat:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            return None
        try:
            vals = [float(row[0]), float(row[1]), float(row[2])]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in vals):
            return None
        rows.append(vals)
    return {
        "Ixx": rows[0][0],
        "Iyy": rows[1][1],
        "Izz": rows[2][2],
        "Ixy": rows[0][1],
        "Ixz": rows[0][2],
        "Iyz": rows[1][2],
        "inertia_product_sign": "physics",
    }


def catia_inertia_to_baseline(
    inertia_data: dict[str, Any],
    *,
    tight_bbox_mm: dict[str, Any] | None = None,
    source_cad: str = "catia",
) -> dict[str, Any]:
    """Convert CATIA ``catia_get_inertia`` (mm³, mm², mm) to CrossCAD SI baseline (m³, m², m)."""
    vol_mm3 = float(inertia_data["volume_mm3"])
    area_mm2 = float(inertia_data["area_mm2"])
    cog_raw = inertia_data.get("center_of_gravity_mm") or inertia_data.get("cog_mm")
    if isinstance(cog_raw, dict):
        cog_mm = [float(cog_raw["x"]), float(cog_raw["y"]), float(cog_raw["z"])]
    elif isinstance(cog_raw, (list, tuple)) and len(cog_raw) >= 3:
        cog_mm = [float(cog_raw[0]), float(cog_raw[1]), float(cog_raw[2])]
    else:
        cog_mm = [0.0, 0.0, 0.0]

    out: dict[str, Any] = {
        "source_cad": source_cad,
        "units": "meters",
        "volume_m3": vol_mm3 * 1e-9,
        "surface_area_m2": area_mm2 * 1e-6,
        "center_of_mass_m": vec_mm_to_m(cog_mm),
    }
    inertia_com = _extract_physics_inertia_com(inertia_data)
    if inertia_com is not None:
        out["inertia_com_kg_m2"] = inertia_com
    if tight_bbox_mm and isinstance(tight_bbox_mm.get("min"), dict) and isinstance(tight_bbox_mm.get("max"), dict):
        if tight_bbox_mm.get("conservative"):
            out["bbox_is_conservative"] = True
        else:
            mn = tight_bbox_mm["min"]
            mx = tight_bbox_mm["max"]
            out["tight_bbox_m"] = {
                "min": vec_mm_to_m([mn["x"], mn["y"], mn["z"]]),
                "max": vec_mm_to_m([mx["x"], mx["y"], mx["z"]]),
            }
    return out


def compare_baselines(
    expected: dict[str, Any],
    actual: dict[str, Any],
    *,
    tier: str = "core_strict",
    output_kind: str | None = None,
) -> dict[str, Any]:
    """Compare two SI baselines using the canonical ``crosscad_ir.baseline.compare``."""
    eff_kind = output_kind or expected.get("output_kind") or actual.get("output_kind")
    if _SUPPORTS_OUTPUT_KIND:
        return cx_baseline.compare(expected, actual, tier=tier, output_kind=eff_kind)
    if eff_kind == "open_sheet":
        return _compare_open_sheet_fallback(expected, actual, tier=tier)
    return cx_baseline.compare(expected, actual, tier=tier)
