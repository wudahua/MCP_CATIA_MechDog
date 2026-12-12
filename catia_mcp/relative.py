"""Coordinate-frame algebra for checking one instance against another.

Why this module exists
----------------------
During the 2026-12-12 nail-clipper build the same calculation was written by
hand, in five different throwaway scripts, to answer one question: *where does
a point on part A land in part B's local coordinates?*  The disc centre in the
lower jaw's frame decided whether P05 was seated between the jaws (Y = -0.279
mm) or buried in the board (Y = +0.200 mm).  Every other number — volume,
area, centre of gravity, the instance's own transform — agreed in both cases,
so nothing else exposed the mistake.

The three ways to get that answer wrong were all live in those scripts:

  * feeding CATIA's ``Position`` components (basis vectors, a transpose away
    from the maths matrix) as if they were the maths matrix;
  * treating a translation written in metres as millimetres (or the reverse);
  * confusing "point in world" with "point in part coordinates".

The maths is pure and belongs in one tested place.  A pose here is always
``{"rotation_rows": A, "translation": t, "translation_unit": u}`` with the
maths convention ``P_world = A · P_local + t`` and the unit stated explicitly.
``A`` is row-major; its columns are where the part's X/Y/Z axes point in world.
"""
from __future__ import annotations

import math
from typing import Any

from catia_mcp.results import ArgumentRejected

TRANSLATION_UNIT_TO_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0}


def mat_vec(a: list[list[float]], v: list[float]) -> list[float]:
    """``a · v``, with ``a`` row-major."""
    return [sum(a[i][j] * v[j] for j in range(3)) for i in range(3)]


def transposed_mat_vec(a: list[list[float]], v: list[float]) -> list[float]:
    """``aᵀ · v`` — the inverse rotation for a proper rotation matrix."""
    return [sum(a[j][i] * v[j] for j in range(3)) for i in range(3)]


def unit_factor(unit: str) -> float:
    """Millimetres per unit; refuses a silent guess."""
    try:
        return TRANSLATION_UNIT_TO_MM[unit]
    except KeyError:
        raise ArgumentRejected(
            f"translation_unit must be one of "
            f"{', '.join(sorted(TRANSLATION_UNIT_TO_MM))}, got {unit!r}"
        ) from None


def _rows(pose: dict[str, Any]) -> list[list[float]]:
    a = pose.get("rotation_rows")
    if a is None:
        raise ArgumentRejected("a pose needs 'rotation_rows' (3x3, row-major)")
    if len(a) != 3 or any(len(row) != 3 for row in a):
        raise ArgumentRejected("rotation_rows must be a 3x3 array")
    return [[float(v) for v in row] for row in a]


def translation_mm(pose: dict[str, Any]) -> list[float]:
    """The pose's origin in world coordinates, in millimetres."""
    raw = pose.get("translation")
    if raw is None:
        raw = pose.get("translation_mm")
        if raw is not None:
            if len(raw) != 3:
                raise ArgumentRejected("translation_mm must hold exactly three numbers")
            return [float(v) for v in raw]
        raise ArgumentRejected("a pose needs 'translation' or 'translation_mm'")
    if len(raw) != 3:
        raise ArgumentRejected("translation must hold exactly three numbers")
    factor = unit_factor(pose.get("translation_unit", "mm"))
    return [float(v) * factor for v in raw]


def validate_pose(pose: dict[str, Any]) -> dict[str, Any]:
    """Check a pose is a rigid placement; return the normalised form."""
    a = _rows(pose)
    dot = [
        [sum(a[i][k] * a[j][k] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]
    error = max(abs(dot[i][j] - (1.0 if i == j else 0.0))
                for i in range(3) for j in range(3))
    det = (
        a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1])
        - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
        + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0])
    )
    if error > 1e-6:
        raise ArgumentRejected(
            f"rotation_rows is not orthogonal (max error {error:.3g}); "
            "do not pass CATIA's basis rows as the maths matrix — "
            "transpose them first"
        )
    if abs(det - 1.0) > 1e-6:
        raise ArgumentRejected(
            f"rotation_rows has determinant {det:.9g}; a rigid placement "
            "needs +1 (a mirrored or transposed frame is not a pose)"
        )
    return {
        "rotation_rows": a,
        "translation": translation_mm(pose),
        "orthogonality_error": error,
        "determinant": det,
    }


def world_point(pose: dict[str, Any], local: list[float]) -> list[float]:
    """``P_world = A · P_local + t``."""
    a = _rows(pose)
    if len(local) != 3:
        raise ArgumentRejected("a point must hold exactly three numbers")
    v = mat_vec(a, [float(x) for x in local])
    t = translation_mm(pose)
    return [v[i] + t[i] for i in range(3)]


def local_point(pose: dict[str, Any], world: list[float]) -> list[float]:
    """``P_local = Aᵀ · (P_world − t)`` — the inverse of :func:`world_point`."""
    a = _rows(pose)
    if len(world) != 3:
        raise ArgumentRejected("a point must hold exactly three numbers")
    t = translation_mm(pose)
    delta = [float(world[i]) - t[i] for i in range(3)]
    return transposed_mat_vec(a, delta)


def local_vector(pose: dict[str, Any], world_vector: list[float]) -> list[float]:
    """Rotate a direction into the part's frame — translation does not apply."""
    a = _rows(pose)
    if len(world_vector) != 3:
        raise ArgumentRejected("a vector must hold exactly three numbers")
    return transposed_mat_vec(a, [float(x) for x in world_vector])


def relative_pose(reference: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """The target's placement expressed in the reference's local frame.

    With ``P_w = A_r · P_r + t_r = A_t · P_t + t_t`` this gives

        A_rel = A_rᵀ · A_t,     t_rel = A_rᵀ · (t_t − t_r)

    so that ``P_r = A_rel · P_t + t_rel``: the target's origin in the
    reference's frame is ``t_rel``, which is the number the jaw seat needs.
    """
    ar = _rows(reference)
    at = _rows(target)
    tr = translation_mm(reference)
    tt = translation_mm(target)
    delta = [tt[i] - tr[i] for i in range(3)]
    t_rel = transposed_mat_vec(ar, delta)
    a_rel = [
        [sum(ar[k][i] * at[k][j] for k in range(3)) for j in range(3)]
        for i in range(3)
    ]
    return {
        "rotation_rows": a_rel,
        "translation": t_rel,
        "translation_unit": "mm",
        "origin_of_target_in_reference_mm": t_rel,
    }


def point_distance_to_axis(point: list[float], origin: list[float],
                           direction: list[float]) -> dict[str, float]:
    """Perpendicular distance from a point to a line, and its axial station.

    ``distance`` is what a collar-on-a-pin check actually needs; the old
    "distance between two skew lines" was near zero for two axes 3 deg apart
    and could not tell a seated disc from a tilted one.
    """
    p = [float(x) for x in point]
    o = [float(x) for x in origin]
    u = [float(x) for x in direction]
    length = math.sqrt(sum(c * c for c in u))
    if length == 0.0:
        raise ArgumentRejected("axis direction must be non-zero")
    u = [c / length for c in u]
    w = [p[i] - o[i] for i in range(3)]
    axial = sum(w[i] * u[i] for i in range(3))
    foot = [o[i] + axial * u[i] for i in range(3)]
    perpendicular = math.sqrt(sum((p[i] - foot[i]) ** 2 for i in range(3)))
    return {"distance_mm": perpendicular, "axial_mm": axial,
            "foot": foot}


def axis_angle_deg(a: list[float], b: list[float]) -> float:
    """Angle between two directions, 0..180, insensitive to sign flips."""
    va = [float(x) for x in a]
    vb = [float(x) for x in b]
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(x * x for x in vb))
    if na == 0.0 or nb == 0.0:
        raise ArgumentRejected("axis directions must be non-zero")
    cosine = sum(va[i] * vb[i] for i in range(3)) / (na * nb)
    cosine = max(-1.0, min(1.0, cosine))
    return math.degrees(math.acos(abs(cosine)))
