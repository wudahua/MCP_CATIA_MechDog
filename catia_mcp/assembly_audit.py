"""Pure-math assembly BOM, mass/COG, and pairwise AABB clearance audit.

Zero COM dependency: callers may pass literal component records for offline
evaluation, or ``AssemblyTools._assembly_audit`` populates records from the
active CATProduct via ``MeasurementTools``.
"""
from __future__ import annotations

import math
from typing import Any

from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected


def _to_vec3(value: Any, label: str) -> list[float]:
    if isinstance(value, dict):
        if not all(k in value for k in ("x", "y", "z")):
            raise ArgumentRejected(f"{label} dict must contain x, y, z keys.")
        raw = [value["x"], value["y"], value["z"]]
    elif isinstance(value, (list, tuple)) and len(value) == 3:
        raw = list(value)
    else:
        raise ArgumentRejected(f"{label} must be a 3-element array or {{x,y,z}} dict.")
    out: list[float] = []
    for item in raw:
        try:
            num = float(item)
        except Exception as exc:  # noqa: BLE001
            raise ArgumentRejected(f"{label} entries must be finite numbers.") from exc
        if not math.isfinite(num):
            raise ArgumentOutOfRange(f"{label} entries must be finite numbers.")
        out.append(num)
    return out


def _normalize_box(box: dict[str, Any], label: str = "bbox") -> tuple[list[float], list[float]]:
    if not isinstance(box, dict) or "min" not in box or "max" not in box:
        raise ArgumentRejected(f"{label} must be a dict with 'min' and 'max'.")
    b_min = _to_vec3(box["min"], f"{label}.min")
    b_max = _to_vec3(box["max"], f"{label}.max")
    for idx, axis in enumerate(("x", "y", "z")):
        if b_min[idx] > b_max[idx]:
            raise ArgumentOutOfRange(
                f"{label}.min.{axis} ({b_min[idx]}) exceeds {label}.max.{axis} ({b_max[idx]})."
            )
    return b_min, b_max


def aabb_pair_clearance(
    box_a: dict[str, Any],
    box_b: dict[str, Any],
    *,
    touch_tol_mm: float = 0.05,
    clearance_threshold_mm: float = 1.0,
) -> dict[str, Any]:
    """Classify separation or envelope overlap between two axis-aligned boxes."""
    if touch_tol_mm < 0 or not math.isfinite(touch_tol_mm):
        raise ArgumentOutOfRange("touch_tol_mm must be a finite number >= 0.")
    if clearance_threshold_mm < 0 or not math.isfinite(clearance_threshold_mm):
        raise ArgumentOutOfRange("clearance_threshold_mm must be a finite number >= 0.")

    a_min, a_max = _normalize_box(box_a, "box_a")
    b_min, b_max = _normalize_box(box_b, "box_b")

    gaps = [
        max(a_min[i] - b_max[i], b_min[i] - a_max[i])
        for i in range(3)
    ]
    axis_gaps = {axis: round(gaps[i], 4) for i, axis in enumerate(("x", "y", "z"))}

    if gaps[0] < -touch_tol_mm and gaps[1] < -touch_tol_mm and gaps[2] < -touch_tol_mm:
        ov = [-gaps[i] for i in range(3)]
        return {
            "status": "overlap",
            "clearance_mm": round(-min(ov), 4),
            "axis_gaps_mm": axis_gaps,
            "overlap_mm": [round(v, 4) for v in ov],
            "overlap_volume_mm3": round(ov[0] * ov[1] * ov[2], 4),
        }

    dist = math.sqrt(sum(max(g, 0.0) ** 2 for g in gaps))
    if dist <= touch_tol_mm:
        status = "touching"
        clearance = 0.0
    elif dist <= clearance_threshold_mm:
        status = "near"
        clearance = round(dist, 4)
    else:
        status = "clear"
        clearance = round(dist, 4)
    return {
        "status": status,
        "clearance_mm": clearance,
        "axis_gaps_mm": axis_gaps,
        "overlap_mm": None,
        "overlap_volume_mm3": 0.0,
    }


def _optional_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except Exception:  # noqa: BLE001
        return None
    return num if math.isfinite(num) else None


def audit_assembly_records(
    components: list[dict[str, Any]],
    *,
    clearance_threshold_mm: float = 1.0,
    touch_tol_mm: float = 0.05,
    include_clearance: bool = True,
    max_pairs: int = 500,
) -> dict[str, Any]:
    """Compute BOM, volume/area/mass/COG totals, and pairwise AABB clearance."""
    if not isinstance(components, list):
        raise ArgumentRejected("components must be a list of component records.")
    if clearance_threshold_mm < 0 or not math.isfinite(clearance_threshold_mm):
        raise ArgumentOutOfRange("clearance_threshold_mm must be >= 0.")
    if touch_tol_mm < 0 or not math.isfinite(touch_tol_mm):
        raise ArgumentOutOfRange("touch_tol_mm must be >= 0.")
    if max_pairs < 1:
        raise ArgumentOutOfRange("max_pairs must be >= 1.")

    bom_groups: dict[str, dict[str, Any]] = {}
    total_vol = 0.0
    total_area = 0.0
    has_area = False
    measured_vol_count = 0
    total_mass = 0.0
    mass_count = 0

    mass_cog_w = 0.0
    mass_cog_acc = [0.0, 0.0, 0.0]
    vol_cog_w = 0.0
    vol_cog_acc = [0.0, 0.0, 0.0]

    bounded: list[tuple[str, dict[str, Any]]] = []
    unmeasured_instances = 0

    for idx, comp in enumerate(components, start=1):
        if not isinstance(comp, dict):
            raise ArgumentRejected(f"components[{idx - 1}] must be an object.")
        name = str(comp.get("name") or comp.get("path") or comp.get("component") or f"component_{idx}")
        part_number = str(comp.get("part_number") or comp.get("component") or name)
        vol = _optional_float(comp.get("volume_mm3"))
        area = _optional_float(comp.get("area_mm2"))
        mass = _optional_float(comp.get("mass_kg"))
        cog_raw = comp.get("center_of_gravity_mm")
        cog = _to_vec3(cog_raw, f"components[{idx - 1}].center_of_gravity_mm") if cog_raw is not None else None

        grp = bom_groups.setdefault(
            part_number,
            {
                "part_number": part_number,
                "quantity": 0,
                "instances": [],
                "unit_volume_mm3": None,
                "total_volume_mm3": None,
                "unit_mass_kg": None,
                "total_mass_kg": None,
            },
        )
        grp["quantity"] += 1
        grp["instances"].append(name)

        if vol is not None:
            measured_vol_count += 1
            total_vol += vol
            if grp["unit_volume_mm3"] is None:
                grp["unit_volume_mm3"] = round(vol, 4)
            grp["total_volume_mm3"] = round((grp["total_volume_mm3"] or 0.0) + vol, 4)
            if cog is not None and vol > 0:
                vol_cog_w += vol
                for i in range(3):
                    vol_cog_acc[i] += cog[i] * vol

        if area is not None:
            has_area = True
            total_area += area

        if mass is not None:
            mass_count += 1
            total_mass += mass
            if grp["unit_mass_kg"] is None:
                grp["unit_mass_kg"] = round(mass, 6)
            grp["total_mass_kg"] = round((grp["total_mass_kg"] or 0.0) + mass, 6)
            if cog is not None and mass > 0:
                mass_cog_w += mass
                for i in range(3):
                    mass_cog_acc[i] += cog[i] * mass

        box = comp.get("bbox")
        if include_clearance:
            if isinstance(box, dict) and "min" in box and "max" in box:
                _normalize_box(box, f"components[{idx - 1}].bbox")
                bounded.append((name, box))
            else:
                unmeasured_instances += 1

    bom = [bom_groups[k] for k in sorted(bom_groups)]

    cog_out: dict[str, float] | None = None
    cog_basis: str | None = None
    if measured_vol_count > 0 and mass_count == measured_vol_count and mass_cog_w > 0:
        cog_out = {axis: round(mass_cog_acc[i] / mass_cog_w, 4) for i, axis in enumerate(("x", "y", "z"))}
        cog_basis = "mass_weighted"
    elif vol_cog_w > 0:
        cog_out = {axis: round(vol_cog_acc[i] / vol_cog_w, 4) for i, axis in enumerate(("x", "y", "z"))}
        cog_basis = "volume_weighted"

    totals: dict[str, Any] = {
        "instance_count": len(components),
        "unique_parts": len(bom),
        "measured_volume_instances": measured_vol_count,
        "total_volume_mm3": round(total_vol, 4) if measured_vol_count > 0 else None,
        "total_area_mm2": round(total_area, 4) if has_area else None,
        "total_mass_kg": round(total_mass, 6) if mass_count > 0 else None,
        "center_of_gravity_mm": cog_out,
        "cog_basis": cog_basis,
    }

    overlaps = 0
    touching = 0
    near = 0
    clear = 0
    pairs_checked = 0
    pairs_truncated = False
    issues: list[dict[str, Any]] = []

    if include_clearance:
        for i in range(len(bounded)):
            for j in range(i + 1, len(bounded)):
                if pairs_checked >= max_pairs:
                    pairs_truncated = True
                    break
                name_a, box_a = bounded[i]
                name_b, box_b = bounded[j]
                res = aabb_pair_clearance(
                    box_a,
                    box_b,
                    touch_tol_mm=touch_tol_mm,
                    clearance_threshold_mm=clearance_threshold_mm,
                )
                pairs_checked += 1
                st = res["status"]
                if st == "overlap":
                    overlaps += 1
                    issues.append({"pair": [name_a, name_b], **res})
                elif st == "touching":
                    touching += 1
                elif st == "near":
                    near += 1
                    issues.append({"pair": [name_a, name_b], **res})
                else:
                    clear += 1
            if pairs_truncated:
                break

    issues.sort(
        key=lambda item: (
            0 if item["status"] == "overlap" else 1,
            -(item.get("overlap_volume_mm3") or 0.0) if item["status"] == "overlap" else (item.get("clearance_mm") or 0.0),
        )
    )

    if overlaps > 0:
        verdict = "INTERFERENCE_SUSPECTED"
    elif include_clearance and unmeasured_instances > 0:
        verdict = "INCOMPLETE"
    elif near > 0:
        verdict = "NEAR_CLEARANCE"
    else:
        verdict = "CLEAR"

    return {
        "verdict": verdict,
        "bom": bom,
        "totals": totals,
        "clearance_summary": {
            "method": "aabb_envelope",
            "included": bool(include_clearance),
            "pairs_checked": pairs_checked,
            "overlaps": overlaps,
            "touching": touching,
            "near": near,
            "clear": clear,
            "unmeasured_instances": unmeasured_instances,
            "pairs_truncated": pairs_truncated,
            "clearance_threshold_mm": clearance_threshold_mm,
            "touch_tol_mm": touch_tol_mm,
        },
        "issues": issues,
    }
