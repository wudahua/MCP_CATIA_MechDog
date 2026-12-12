"""The measured inertia tensor's own axes - and the one that means "revolved".

Why this module exists (2026-12-12). The nail-clipper text gives P05 a Ø6.1 bore
along its LOCAL Y and a per-part centre of gravity of (0, 0, 0). The part was
built with its wire on the zx plane and revolved about the sketch's vertical,
which on zx is +X: same volume to 4 decimals, same area, same (0, 0, 0) centre of
gravity, a correct instance rotation in the assembly - and a disc lying crosswise
in the clipper. Nothing that compares a pose against a direction can see it,
because the pose WAS the direction asked for; only the solid knows which way it
is long. So the tensor is read on every `catia_get_inertia`, its eigen-decomposition
is published, and when two principal moments agree the third axis is named.

Two principal moments equal is the signature: a body of revolution has the same
second moment about every axis through its centre perpendicular to its axis, and
a different one about the axis itself. Which of the two is bigger depends on the
shape (a long shaft: smaller axial moment; a thin disc: larger), so neither is
assumed - the pair that agrees is found and the odd one is the axis.

The tolerance is a relative spread between the two that should agree. It is NOT
zero, and must not be: P01's rivet carries a crescent notch, so its two radial
moments differ by 0.28 %. A part that is a little off-axisymmetric still reports
its axis, with `pair_spread` saying how far from perfect it is, so a caller can
judge 0.28 % instead of being told "axisymmetric".
"""
from __future__ import annotations

import math
from typing import Any, Sequence

Matrix = Sequence[Sequence[float]]

#: How far apart the two "equal" principal moments may be, relative to the
#: larger, and still be called equal. Measured on B30 2026-12-12: P05 (exact by
#: construction) 0.000 %, P01 (crescent notch) 0.276 %, the two boards 3.99 % and
#: 3.99 % - so 1 % separates the revolved parts from the plates with room to
#: spare, and both sides of that line are published as a number, not a verdict.
EQUALITY = 1.0e-2

#: Below this fraction of the largest principal moment a value is arithmetic
#: dust (CATIA returned -4.28e-50 on a symmetric part once).
DUST = 1.0e-12


class TensorRejected(ValueError):
    """The matrix is not a 3x3 of finite numbers, so nothing can be said."""


def _checked(matrix: Matrix) -> list[list[float]]:
    try:
        rows = [[float(value) for value in row] for row in matrix]
    except (TypeError, ValueError) as error:
        raise TensorRejected(f"the inertia matrix is not numeric: {error}") from error
    if len(rows) != 3 or any(len(row) != 3 for row in rows):
        raise TensorRejected(
            f"an inertia matrix is 3x3, this one is {len(rows)}x"
            f"{len(rows[0]) if rows else 0}")
    if not all(math.isfinite(value) for row in rows for value in row):
        raise TensorRejected("the inertia matrix holds a non-finite number")
    return rows


def jacobi(matrix: Matrix, *, sweeps: int = 64, tolerance: float = 1e-30
           ) -> tuple[list[float], list[list[float]]]:
    """``(moments, axes)`` for a symmetric 3x3, moments ascending.

    Cyclic Jacobi rotations. A 3x3 needs a handful of sweeps; the loop stops when
    the off-diagonal mass is below ``tolerance``, and ``sweeps`` is a ceiling, not
    a schedule. Each ``axes[i]`` is the unit eigenvector of ``moments[i]``,
    oriented so that its largest component is positive - a sign is not a fact
    about a body, and a published axis that flips between calls is worse than
    useless.
    """
    a = [row[:] for row in _checked(matrix)]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(sweeps):
        if sum(a[i][j] ** 2 for i in range(3) for j in range(3) if i != j) < tolerance:
            break
        for p in range(3):
            for q in range(p + 1, 3):
                if abs(a[p][q]) < 1e-300:
                    continue
                theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
                sign = 1.0 if theta >= 0.0 else -1.0
                t = sign / (abs(theta) + math.sqrt(theta * theta + 1.0))
                cosine = 1.0 / math.sqrt(t * t + 1.0)
                sine = t * cosine
                for k in range(3):
                    left, right = a[k][p], a[k][q]
                    a[k][p] = cosine * left - sine * right
                    a[k][q] = sine * left + cosine * right
                for k in range(3):
                    upper, lower = a[p][k], a[q][k]
                    a[p][k] = cosine * upper - sine * lower
                    a[q][k] = sine * upper + cosine * lower
                for k in range(3):
                    first, second = v[k][p], v[k][q]
                    v[k][p] = cosine * first - sine * second
                    v[k][q] = sine * first + cosine * second
    order = sorted(range(3), key=lambda index: a[index][index])
    moments = [a[index][index] for index in order]
    axes = []
    for index in order:
        axis = [v[k][index] for k in range(3)]
        norm = math.sqrt(sum(component * component for component in axis))
        if norm:
            axis = [component / norm for component in axis]
        largest = max(range(3), key=lambda i: abs(axis[i]))
        if axis[largest] < 0:
            axis = [-component for component in axis]
        axes.append([0.0 if abs(component) < DUST else component
                     for component in axis])
    return moments, axes


def axis_of_revolution(matrix: Matrix, *, equality: float = EQUALITY) -> dict[str, Any] | None:
    """The axis the body would spin about without wobbling, or None.

    None is an answer, not a failure: a cube's three moments agree (no single
    axis), and a plate's do not pair up at all. The reply says which of the two
    it was - see :func:`describe`.

    Returned keys: ``axis`` (unit vector in the matrix's own frame),
    ``moment_about_axis_kg_m2``, ``pair_moments_kg_m2`` (the two that agree),
    ``pair_spread`` (how far apart they are, relative to the larger) and
    ``pair_spread_limit``.
    """
    moments, axes = jacobi(matrix)
    scale = max(abs(moment) for moment in moments)
    if scale < DUST:
        return None
    low_pair = abs(moments[1] - moments[0]) / max(abs(moments[1]), DUST)
    high_pair = abs(moments[2] - moments[1]) / max(abs(moments[2]), DUST)
    if low_pair <= equality and high_pair > equality:
        index, spread = 2, low_pair
    elif high_pair <= equality and low_pair > equality:
        # λ1 == λ2 and λ0 clearly apart. Requiring λ0 apart (`low_pair >
        # equality`) keeps the isotropic case out of this branch: three equal
        # moments make BOTH pairs pass, and naming "the smallest one" would be an
        # arbitrary answer to a question the body does not answer.
        index, spread = 0, high_pair
    else:
        return None
    return {
        "axis": axes[index],
        "moment_about_axis_kg_m2": moments[index],
        "pair_moments_kg_m2": [moment for position, moment in enumerate(moments)
                               if position != index],
        "pair_spread": spread,
        "pair_spread_limit": equality,
        "method": ("eigen-decomposition of the measured inertia tensor: the two "
                   "principal moments that agree are the two perpendicular to the "
                   "axis, and the odd one is the axis itself"),
    }


def describe(matrix: Matrix) -> str:
    """One sentence for the same answer, in the language of the part."""
    try:
        found = axis_of_revolution(matrix)
    except TensorRejected as error:
        return f"no axis: {error}"
    if found is not None:
        axis = found["axis"]
        return (f"the body is a solid of revolution about "
                f"({axis[0]:+.6f}, {axis[1]:+.6f}, {axis[2]:+.6f}) in its own "
                f"frame: the two moments perpendicular to it agree to "
                f"{100.0 * found['pair_spread']:.3f} % and the one about it does "
                f"not")
    moments, _axes = jacobi(matrix)
    scale = max(abs(moment) for moment in moments)
    if scale < DUST:
        return "no axis: every principal moment is zero"
    low_pair = abs(moments[1] - moments[0]) / max(abs(moments[1]), DUST)
    high_pair = abs(moments[2] - moments[1]) / max(abs(moments[2]), DUST)
    if low_pair <= EQUALITY and high_pair <= EQUALITY:
        return ("no axis: all three principal moments agree, which is what a "
                "sphere (or a cube) answers - the body looks the same about every "
                "axis through its centre of gravity")
    return (f"no axis: no two principal moments agree (the closest pair is "
            f"{100.0 * min(low_pair, high_pair):.2f} % apart), so this body is "
            f"not a solid of revolution")
