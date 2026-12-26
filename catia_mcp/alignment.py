"""Pure-math declarative geometric alignment solver for CATIA assemblies.

Because ``AddMonoEltCst`` and ``AddBiEltCst`` fail with ``E_FAIL`` on both B30
and B32, assemblies here are placed rather than constrained. This module turns
engineering alignment intent (mate faces, align axes, coaxial shafts, axial
offset, secondary roll lock, spin angle, optional reference component pose) into
exact rigid poses ``P_world = A * P_local + t`` ready for
``catia_set_component_transform``.

Zero COM dependency: every computation runs offline and raises
``ArgumentRejected`` on degenerate inputs.
"""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.relative import mat_vec, translation_mm, validate_pose
from catia_mcp.results import ArgumentRejected

_MODES = ("mate", "align", "coaxial")


def _vec3(value: Any, name: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ArgumentRejected(
            f"{name} must be a 3-element array [x, y, z]; got {value!r}"
        )
    try:
        out = [float(value[0]), float(value[1]), float(value[2])]
    except (TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"{name} must hold three numbers; got {value!r}"
        ) from exc
    if not all(math.isfinite(c) for c in out):
        raise ArgumentRejected(f"{name} must contain only finite numbers; got {out!r}")
    return out


def _dot(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _norm(v: list[float]) -> float:
    return math.sqrt(_dot(v, v))


def _unit(v: list[float], name: str) -> list[float]:
    n = _norm(v)
    if n < 1e-12:
        raise ArgumentRejected(f"{name} must be a non-zero vector; got {v!r}")
    return [v[0] / n, v[1] / n, v[2] / n]


def _mat_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]


def _transpose(a: list[list[float]]) -> list[list[float]]:
    return [[a[j][i] for j in range(3)] for i in range(3)]


def _rodrigues(axis_u: list[float], angle_rad: float) -> list[list[float]]:
    """Right-hand rotation matrix around unit vector ``axis_u``."""
    kx, ky, kz = axis_u
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    t = 1.0 - c
    return [
        [t * kx * kx + c, t * kx * ky - s * kz, t * kx * kz + s * ky],
        [t * kx * ky + s * kz, t * ky * ky + c, t * ky * kz - s * kx],
        [t * kx * kz - s * ky, t * ky * kz + s * kx, t * kz * kz + c],
    ]


def _orthogonal_axis(u: list[float]) -> list[float]:
    """Deterministic unit vector perpendicular to unit vector ``u``."""
    ref = [1.0, 0.0, 0.0] if abs(u[0]) < 0.9 else [0.0, 1.0, 0.0]
    return _unit(_cross(u, ref), "orthogonal_axis")


def _rotation_between(src_u: list[float], dst_u: list[float]) -> list[list[float]]:
    """Shortest proper rotation matrix ``A`` such that ``A * src_u == dst_u``."""
    cos_theta = max(-1.0, min(1.0, _dot(src_u, dst_u)))
    if cos_theta > 1.0 - 1e-12:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    if cos_theta < -1.0 + 1e-12:
        return _rodrigues(_orthogonal_axis(src_u), math.pi)
    axis = _unit(_cross(src_u, dst_u), "rotation_axis")
    angle = math.acos(cos_theta)
    return _rodrigues(axis, angle)


def _project_perp_unit(v: list[float], axis_u: list[float], name: str) -> list[float]:
    d = _dot(v, axis_u)
    proj = [v[0] - d * axis_u[0], v[1] - d * axis_u[1], v[2] - d * axis_u[2]]
    if _norm(proj) < 1e-9:
        raise ArgumentRejected(
            f"{name} is parallel to the primary axis and cannot lock roll"
        )
    return _unit(proj, name)


def solve_alignment(
    *,
    source_origin: list[float],
    source_axis: list[float],
    target_origin: list[float],
    target_axis: list[float],
    mode: str = "mate",
    offset_mm: float = 0.0,
    spin_deg: float = 0.0,
    flip: bool = False,
    source_secondary: list[float] | None = None,
    target_secondary: list[float] | None = None,
    target_pose: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Solve a rigid pose aligning ``(source_origin, source_axis)`` to target.

    Conventions:
      * ``mode='mate'``: face-to-face mating (``A * source_axis = -target_axis``).
      * ``mode='align'``: parallel alignment (``A * source_axis = +target_axis``).
      * ``mode='coaxial'``: parallel alignment unless ``flip=True`` (anti-parallel).
      * ``offset_mm`` shifts the anchor point along ``+target_world_axis``.
      * ``source_secondary`` / ``target_secondary`` (both required together if
        locking roll) are projected orthogonal to the primary axis before
        applying ``spin_deg`` around ``target_world_axis``.
      * When ``target_pose`` is provided, ``target_origin``, ``target_axis``,
        and ``target_secondary`` are interpreted in the reference component's
        local frame and transformed into world coordinates first.
    """
    mode_norm = str(mode or "mate").strip().lower()
    if mode_norm not in _MODES:
        raise ArgumentRejected(
            f"mode must be one of {', '.join(_MODES)}; got {mode!r}"
        )
    if (source_secondary is None) != (target_secondary is None):
        raise ArgumentRejected(
            "Pass both source_secondary and target_secondary together, or neither"
        )
    try:
        offset = float(offset_mm)
        spin = float(spin_deg)
    except (TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"offset_mm and spin_deg must be numbers; got {offset_mm!r}, {spin_deg!r}"
        ) from exc
    if not (math.isfinite(offset) and math.isfinite(spin)):
        raise ArgumentRejected("offset_mm and spin_deg must be finite numbers")

    src_o = _vec3(source_origin, "source_origin")
    src_u = _unit(_vec3(source_axis, "source_axis"), "source_axis")
    tgt_o = _vec3(target_origin, "target_origin")
    tgt_u = _unit(_vec3(target_axis, "target_axis"), "target_axis")
    src_sec_raw = _vec3(source_secondary, "source_secondary") if source_secondary is not None else None
    tgt_sec_raw = _vec3(target_secondary, "target_secondary") if target_secondary is not None else None

    if target_pose is not None:
        checked = validate_pose(target_pose)
        a_ref = checked["rotation_rows"]
        t_ref = translation_mm(target_pose)
        rotated_o = mat_vec(a_ref, tgt_o)
        tgt_o_w = [rotated_o[i] + t_ref[i] for i in range(3)]
        tgt_u_w = _unit(mat_vec(a_ref, tgt_u), "target_axis")
        tgt_sec_w = (
            mat_vec(a_ref, tgt_sec_raw) if tgt_sec_raw is not None else None
        )
    else:
        tgt_o_w = tgt_o
        tgt_u_w = tgt_u
        tgt_sec_w = tgt_sec_raw

    # Desired world direction for the moving part's source_axis
    if mode_norm == "mate":
        anti = not flip
    elif mode_norm == "coaxial":
        anti = bool(flip)
    else:
        anti = bool(flip)
    desired_u = [-tgt_u_w[0], -tgt_u_w[1], -tgt_u_w[2]] if anti else list(tgt_u_w)

    # Primary rotation aligns src_u -> desired_u
    rot = _rotation_between(src_u, desired_u)

    # Optional secondary-axis roll lock around tgt_u_w
    roll_locked = False
    if src_sec_raw is not None and tgt_sec_w is not None:
        src_sec_proj = _project_perp_unit(src_sec_raw, src_u, "source_secondary")
        tgt_sec_proj = _project_perp_unit(tgt_sec_w, desired_u, "target_secondary")
        moved_sec = _project_perp_unit(mat_vec(rot, src_sec_proj), desired_u, "moved_secondary")
        cos_r = max(-1.0, min(1.0, _dot(moved_sec, tgt_sec_proj)))
        sin_r = _dot(_cross(moved_sec, tgt_sec_proj), desired_u)
        roll_angle = math.atan2(sin_r, cos_r)
        rot = _mat_mul(_rodrigues(desired_u, roll_angle), rot)
        roll_locked = True

    # Extra right-hand spin around target_world_axis
    if abs(spin) > 1e-12:
        rot = _mat_mul(_rodrigues(tgt_u_w, math.radians(spin)), rot)

    anchor_w = [tgt_o_w[i] + offset * tgt_u_w[i] for i in range(3)]
    rotated_src_o = mat_vec(rot, src_o)
    trans = [anchor_w[i] - rotated_src_o[i] for i in range(3)]

    checked_out = validate_pose({"rotation_rows": rot, "translation": trans})
    rot = checked_out["rotation_rows"]
    trans = checked_out["translation"]
    basis = _transpose(rot)
    # CATIA SetComponents order: column 0, column 1, column 2, translation
    position_components = [
        rot[0][0], rot[1][0], rot[2][0],
        rot[0][1], rot[1][1], rot[2][1],
        rot[0][2], rot[1][2], rot[2][2],
        trans[0], trans[1], trans[2],
    ]

    actual_axis = _unit(mat_vec(rot, src_u), "aligned_axis")
    align_cos = max(-1.0, min(1.0, _dot(actual_axis, desired_u)))
    align_err_deg = math.degrees(math.acos(align_cos))
    actual_origin = [mat_vec(rot, src_o)[i] + trans[i] for i in range(3)]
    origin_res = _norm([actual_origin[i] - anchor_w[i] for i in range(3)])

    return {
        "rotation_rows": rot,
        "basis_rows": basis,
        "translation": trans,
        "position_components": position_components,
        "mode": mode_norm,
        "flip": bool(flip),
        "offset_mm": offset,
        "spin_deg": spin,
        "roll_locked": roll_locked,
        "target_origin_world": anchor_w,
        "target_axis_world": tgt_u_w,
        "desired_source_axis_world": desired_u,
        "orthogonality_error": checked_out["orthogonality_error"],
        "determinant": checked_out["determinant"],
        "axis_alignment_error_deg": align_err_deg,
        "origin_residual_mm": origin_res,
        "apply_args": {
            "rotation_rows": rot,
            "rotation_convention": "matrix",
            "translation": trans,
        },
    }
