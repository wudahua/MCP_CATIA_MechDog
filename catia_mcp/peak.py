"""Walking to the extreme instead of trusting a far-field distance.

The plane-gap route asks a distance operator from far outside the solid, and on
the 2026-12-11 report's wheel that operator answers a surface at x=400 while the
solid ends at 322.32 (measured: a plane 8 mm clear reads a 0.0 gap). Within a
millimetre of the surface it is exact - measured on the same part, slope 1.000457
and x - gap constant to 0.0003 mm - so the extreme is reachable by reading NEAR
and searching ALONG the surface rather than by reading far and subtracting.

What that costs is a search: the largest x of a wheel is on one meridian out of a
continuum, and the tessellation hides it between vertices (on this wheel the mesh
tops out at 322.125 while the surface reaches 322.320, 0.195 mm further). So the
mesh is used for what it is good at - where to start - and the search walks the
two cross axes, maximising

    score(u, v) = A_probe - distance(P(u, v))

where ``A_probe`` is the coordinate along the axis being measured, in a frame
where "outward" is positive, and ``P`` is a point that sits a fixed clearance
outside the solid. That score is the surface's own coordinate on the meridian
under the probe, so its maximum over (u, v) is the extreme.

This module is the search alone: no COM, no CATIA, so the walk can be tested
against an analytic surface.
"""
from __future__ import annotations

from typing import Any, Callable

#: The eight compass directions, tried in a fixed order so a run is reproducible.
DIRECTIONS = ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
              (0.7071067811865476, 0.7071067811865476),
              (0.7071067811865476, -0.7071067811865476),
              (-0.7071067811865476, 0.7071067811865476),
              (-0.7071067811865476, -0.7071067811865476))

#: A step is only abandoned once it is this small: the score is a length in mm.
DEFAULT_MIN_STEP_MM = 0.01

#: Two scores closer than this are the same score - the distance solver floors
#: under about 0.001 mm, so chasing less than that is chasing its noise.
DEFAULT_TOL_MM = 1.0e-4


def compass_search(score: Callable[[float, float], float | None],
                   start: tuple[float, float],
                   step: float = 1.0,
                   min_step: float = DEFAULT_MIN_STEP_MM,
                   tolerance: float = DEFAULT_TOL_MM,
                   max_evaluations: int = 400,
                   bounds: tuple[float, float, float, float] | None = None,
                   ) -> dict[str, Any]:
    """Maximise ``score`` from ``start`` by pattern search, halving the step.

    Why not a gradient: the score comes from a COM measurement that costs a round
    trip and reports the floor as 0, so finite differences would be spending most
    of their calls on noise. A compass search only ever asks "is this direction
    better", accepts the best direction of the eight, and halves when none is -
    which converges on a peak without ever differentiating anything.

    A ``None`` from ``score`` means "this candidate could not be measured" and is
    scored below everything, not as a zero: a probe that landed inside the solid
    must not look like a perfect score.

    Returns the peak, its score, how many evaluations it took, the number of
    halvings, and the path, so a caller can print what it did.
    """
    x, y = float(start[0]), float(start[1])
    current = score(x, y)
    if current is None:
        return {"point": (x, y), "score": None, "evaluations": 1,
                "halvings": 0, "path": [], "reason": "the seed did not measure"}
    best_point = (x, y)
    best_score = float(current)
    evaluations = 1
    halvings = 0
    path = [(x, y, best_score)]
    h = abs(float(step))
    if h <= 0.0:
        return {"point": best_point, "score": best_score, "evaluations": 1,
                "halvings": 0, "path": path, "reason": "step must be positive"}
    while h >= float(min_step) and evaluations < int(max_evaluations):
        chosen = None
        chosen_score = best_score
        for du, dv in DIRECTIONS:
            u, v = best_point[0] + du * h, best_point[1] + dv * h
            if bounds is not None and not (bounds[0] <= u <= bounds[1]
                                           and bounds[2] <= v <= bounds[3]):
                continue
            value = score(u, v)
            evaluations += 1
            if value is None:
                continue
            if float(value) > chosen_score + abs(float(tolerance)):
                chosen, chosen_score = (u, v), float(value)
            if evaluations >= int(max_evaluations):
                break
        if chosen is None:
            h *= 0.5
            halvings += 1
            continue
        best_point, best_score = chosen, chosen_score
        path.append((best_point[0], best_point[1], best_score))
    return {"point": best_point, "score": best_score, "evaluations": evaluations,
            "halvings": halvings, "path": path, "reason": ""}


def refine_parabola(left: tuple[float, float], middle: tuple[float, float],
                    right: tuple[float, float]) -> float:
    """The abscissa of a parabola through three (position, value) samples.

    The compass search stops on a grid of its own step, so the last answer is the
    best SAMPLE rather than the peak between samples - and on the wheel the peak
    sat 0.05 mm from the closest one. Fitting the three points a search always
    has (its winner and the two neighbours along the axis) recovers the peak
    without another measurement.

    Returns ``middle``'s position when the three are not concave, so a flat or
    monotone run never pretends to have found a maximum.
    """
    x1, f1 = left
    x2, f2 = middle
    x3, f3 = right
    denominator = (x1 - x2) * (x1 - x3) * (x2 - x3)
    if denominator == 0.0 or x2 == x1:
        return x2
    a = (x3 * (f2 - f1) + x2 * (f1 - f3) + x1 * (f3 - f2)) / denominator
    if a >= 0.0:                    # not a downward parabola: no peak to find
        return x2
    # The vertex, written from the first two samples: the slope between them is
    # f2 - f1 over x2 - x1, and the parabola's slope at their midpoint is
    # a(x1 + x2) + b, which pins b without a third equation.
    peak = (x1 + x2) / 2.0 - (f2 - f1) / (2.0 * a * (x2 - x1))
    low, high = min(x1, x3), max(x1, x3)
    if not (low <= peak <= high):
        return x2
    return peak
