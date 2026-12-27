# -*- coding: utf-8 -*-
"""Pure-math, zero-COM involute spur gear geometry and closed profile generator."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected


def _inv(alpha_rad: float) -> float:
    return math.tan(alpha_rad) - alpha_rad


def _validate_gear_params(
    module_mm: float,
    teeth: int,
    pressure_angle_deg: float,
    profile_shift: float,
    addendum_factor: float,
    dedendum_factor: float,
    backlash_mm: float,
    flank_samples: int,
) -> None:
    if module_mm <= 0.0:
        raise ArgumentOutOfRange(f"module_mm must be > 0, got {module_mm}")
    if not isinstance(teeth, int) or isinstance(teeth, bool) or teeth < 5 or teeth > 300:
        raise ArgumentOutOfRange(f"teeth must be an integer in [5, 300], got {teeth!r}")
    if not (5.0 <= pressure_angle_deg <= 40.0):
        raise ArgumentOutOfRange(
            f"pressure_angle_deg must be in [5, 40], got {pressure_angle_deg}"
        )
    if not (-1.0 <= profile_shift <= 1.5):
        raise ArgumentOutOfRange(
            f"profile_shift must be in [-1.0, 1.5], got {profile_shift}"
        )
    if addendum_factor <= 0.0 or dedendum_factor <= 0.0:
        raise ArgumentRejected(
            f"addendum_factor ({addendum_factor}) and dedendum_factor ({dedendum_factor}) must be > 0"
        )
    if backlash_mm < 0.0 or backlash_mm >= 0.4 * math.pi * module_mm:
        raise ArgumentOutOfRange(
            f"backlash_mm must be in [0, 0.4*pi*m), got {backlash_mm}"
        )
    if not isinstance(flank_samples, int) or isinstance(flank_samples, bool) or not (2 <= flank_samples <= 32):
        raise ArgumentOutOfRange(
            f"flank_samples must be an integer in [2, 32], got {flank_samples!r}"
        )


def center_distance_mm(
    module_mm: float,
    z1: int,
    z2: int,
    *,
    profile_shift_1: float = 0.0,
    profile_shift_2: float = 0.0,
) -> float:
    """Standard (zero-sum shift) center distance ``m * (z1 + z2) / 2`` plus shift offset."""
    if module_mm <= 0.0 or z1 < 5 or z2 < 5:
        raise ArgumentRejected("Invalid module_mm or tooth counts for center distance.")
    return module_mm * (0.5 * (z1 + z2) + profile_shift_1 + profile_shift_2)


def spur_gear_geometry(
    module_mm: float,
    teeth: int,
    *,
    pressure_angle_deg: float = 20.0,
    profile_shift: float = 0.0,
    addendum_factor: float = 1.0,
    dedendum_factor: float = 1.25,
    backlash_mm: float = 0.0,
) -> dict[str, Any]:
    """Return exact pitch/base/tip/root radii, diameters, and pitch tooth thickness (mm)."""
    _validate_gear_params(
        float(module_mm),
        int(teeth),
        float(pressure_angle_deg),
        float(profile_shift),
        float(addendum_factor),
        float(dedendum_factor),
        float(backlash_mm),
        flank_samples=5,
    )
    m = float(module_mm)
    z = int(teeth)
    alpha = math.radians(float(pressure_angle_deg))
    r_pitch = 0.5 * m * z
    r_base = r_pitch * math.cos(alpha)
    r_tip = r_pitch + (float(addendum_factor) + float(profile_shift)) * m
    r_root = r_pitch - (float(dedendum_factor) - float(profile_shift)) * m
    if r_root <= 0.1:
        raise ArgumentRejected(f"Resulting root radius {r_root:.4f} mm is too small.")
    if r_tip <= r_base:
        raise ArgumentRejected(
            f"Tip radius {r_tip:.4f} mm must exceed base radius {r_base:.4f} mm."
        )
    circular_pitch = math.pi * m
    tooth_thickness = 0.5 * circular_pitch + 2.0 * float(profile_shift) * m * math.tan(alpha) - float(backlash_mm)
    if tooth_thickness <= 0.0:
        raise ArgumentRejected(f"Non-positive pitch tooth thickness: {tooth_thickness:.4f} mm")
    half_tooth_angle = (tooth_thickness / r_pitch) * 0.5
    inv_alpha = _inv(alpha)
    return {
        "module_mm": m,
        "teeth": z,
        "pressure_angle_deg": float(pressure_angle_deg),
        "profile_shift": float(profile_shift),
        "backlash_mm": float(backlash_mm),
        "pitch_radius_mm": round(r_pitch, 6),
        "base_radius_mm": round(r_base, 6),
        "tip_radius_mm": round(r_tip, 6),
        "root_radius_mm": round(r_root, 6),
        "pitch_diameter_mm": round(2.0 * r_pitch, 6),
        "base_diameter_mm": round(2.0 * r_base, 6),
        "tip_diameter_mm": round(2.0 * r_tip, 6),
        "root_diameter_mm": round(2.0 * r_root, 6),
        "circular_pitch_mm": round(circular_pitch, 6),
        "tooth_thickness_mm": round(tooth_thickness, 6),
        "half_tooth_angle_rad": half_tooth_angle,
        "inv_alpha_rad": inv_alpha,
    }


def polygon_area_mm2(points: list[tuple[float, float]]) -> float:
    """Signed area via shoelace formula (positive for CCW polygons)."""
    n = len(points)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def involute_spur_gear_points(
    module_mm: float,
    teeth: int,
    *,
    pressure_angle_deg: float = 20.0,
    profile_shift: float = 0.0,
    backlash_mm: float = 0.0,
    cx: float = 0.0,
    cy: float = 0.0,
    rotation_deg: float = 0.0,
    flank_samples: int = 5,
    addendum_factor: float = 1.0,
    dedendum_factor: float = 1.25,
) -> tuple[list[tuple[float, float]], dict[str, Any]]:
    """Generate a strictly CCW, non-self-intersecting closed spur gear polygon.

    Returns ``(points, geometry_info)`` where ``points[-1] != points[0]`` and
    consecutive pairs ``(points[i], points[(i + 1) % n])`` form the closed loop.
    Tooth 0 is centered on ``+X`` when ``rotation_deg == 0.0``.
    """
    _validate_gear_params(
        float(module_mm),
        int(teeth),
        float(pressure_angle_deg),
        float(profile_shift),
        float(addendum_factor),
        float(dedendum_factor),
        float(backlash_mm),
        int(flank_samples),
    )
    geom = spur_gear_geometry(
        module_mm,
        teeth,
        pressure_angle_deg=pressure_angle_deg,
        profile_shift=profile_shift,
        addendum_factor=addendum_factor,
        dedendum_factor=dedendum_factor,
        backlash_mm=backlash_mm,
    )
    z = geom["teeth"]
    r_base = float(geom["base_radius_mm"])
    r_tip = float(geom["tip_radius_mm"])
    r_root = float(geom["root_radius_mm"])
    half_angle = float(geom["half_tooth_angle_rad"])
    inv_alpha = float(geom["inv_alpha_rad"])

    # Involute flank polar angle offset from tooth centerline at radius r >= r_base:
    # psi(r) = half_angle + inv(alpha) - inv(acos(r_base / r))
    psi_base = half_angle + inv_alpha
    psi_tip = psi_base - _inv(math.acos(min(1.0, r_base / r_tip)))
    if psi_tip <= 1e-4:
        # Clamp extreme pointed tips slightly so opposing flanks never cross.
        raise ArgumentRejected(
            f"Tooth tip is pointed/self-intersecting for z={z}, x={profile_shift}, "
            f"addendum_factor={addendum_factor}."
        )

    r_start = max(r_root, r_base)
    t_max = math.sqrt(max(0.0, (r_tip / r_base) ** 2 - 1.0))
    t_min = math.sqrt(max(0.0, (r_start / r_base) ** 2 - 1.0))

    # Build one tooth in polar (radius, theta) in strictly increasing theta (CCW):
    # root trailing corner -> optional radial to base -> trailing rising involute
    # -> tip land -> leading descending involute -> optional radial to root -> root leading corner
    pitch_angle = 2.0 * math.pi / z
    # Right (trailing, lower theta) flank sits at -psi(r), left (leading, higher theta) at +psi(r).
    samples_up: list[tuple[float, float]] = []
    for k in range(int(flank_samples)):
        frac = k / float(int(flank_samples) - 1)
        t = t_min + frac * (t_max - t_min)
        r = r_base * math.sqrt(1.0 + t * t)
        phi = t - math.atan(t)  # == inv(acos(r_base / r))
        psi = psi_base - phi
        samples_up.append((r, psi))

    rot_rad = math.radians(float(rotation_deg))
    points: list[tuple[float, float]] = []
    for i in range(z):
        theta_c = rot_rad + i * pitch_angle
        # Root midpoint between tooth (i-1) and tooth i (optional, ensures clean root land).
        theta_prev_gap = theta_c - 0.5 * pitch_angle
        points.append((
            cx + r_root * math.cos(theta_prev_gap),
            cy + r_root * math.sin(theta_prev_gap),
        ))
        # Lower (trailing, theta_c - psi) root corner
        if r_root < r_base - 1e-6:
            th = theta_c - psi_base
            points.append((cx + r_root * math.cos(th), cy + r_root * math.sin(th)))
        # Rising trailing flank (root/base -> tip)
        for r, psi in samples_up:
            th = theta_c - psi
            points.append((cx + r * math.cos(th), cy + r * math.sin(th)))
        # Descending leading flank (tip -> root/base)
        for r, psi in reversed(samples_up):
            th = theta_c + psi
            points.append((cx + r * math.cos(th), cy + r * math.sin(th)))
        # Upper (leading, theta_c + psi) root corner
        if r_root < r_base - 1e-6:
            th = theta_c + psi_base
            points.append((cx + r_root * math.cos(th), cy + r_root * math.sin(th)))

    # Deduplicate any nearly-coincident consecutive points.
    cleaned: list[tuple[float, float]] = []
    for pt in points:
        if not cleaned or math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1e-5:
            cleaned.append((round(pt[0], 6), round(pt[1], 6)))
    if len(cleaned) >= 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-5:
        cleaned.pop()

    geom["point_count"] = len(cleaned)
    geom["area_mm2"] = round(polygon_area_mm2(cleaned), 4)
    return cleaned, geom
