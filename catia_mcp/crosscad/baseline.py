# -*- coding: utf-8 -*-
"""Baseline conversion and comparison wrapper around ``crosscad_ir.baseline`` (zero COM)."""

from __future__ import annotations

import math
from typing import Any

from crosscad_ir import baseline as cx_baseline

from catia_mcp.crosscad.units import vec_mm_to_m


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
) -> dict[str, Any]:
    """Compare two SI baselines using the canonical ``crosscad_ir.baseline.compare``."""
    return cx_baseline.compare(expected, actual, tier=tier)
