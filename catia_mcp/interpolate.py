"""Interpolation points are not a curve, and CATIA draws the curve it means.

`catia_sketch_spline(points=...)` interpolates THROUGH the points it is given, and
what happens between two of them is decided by CATIA's own interpolation - not by
the source drawing. The 2026-12-11 report measured the cost: an 11-point section
drawn straight from a spec table came out at 99.796 mm2 where the same points
interpolated with a natural cubic spline give 91.60 mm2 - a +10.9 % volume error
on that part, with the topology (12 faces / 30 edges / 20 vertices) exactly right,
so only a volume check could see it. Densifying the same section to one point per
1.2 mm and handing THAT to CATIA brought the error to -0.211 % / +0.091 %.

So this module is the natural cubic spline the reporter used by hand: sample the
curve a caller means every `max_segment_mm` along, and draw that. It is pure
arithmetic - no COM, no CATIA - so the interpolation can be tested on its own.

Why natural (second derivative zero at both ends) rather than clamped: a spec
table gives points, not end tangents. Where the source gives tangents, the spine
is a different tool (`catia_gsd_spline` takes them); inventing one here would be
a guess dressed as data.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

Point = tuple[float, float]


class InterpolationRefused(ValueError):
    """The points cannot make a spline, and saying so is the answer."""

    def __init__(self, message: str, code: str = "SPLINE_POINTS_UNUSABLE") -> None:
        super().__init__(message)
        self.code = code


def _clean(points: Iterable[Any]) -> list[Point]:
    cleaned: list[Point] = []
    for index, raw in enumerate(points):
        if not isinstance(raw, (list, tuple)) or len(raw) < 2:
            raise InterpolationRefused(
                f"Point {index} is not a pair of numbers ({raw!r}). Nothing was "
                "interpolated.", code="BAD_ARGUMENT")
        try:
            x, y = float(raw[0]), float(raw[1])
        except (TypeError, ValueError) as error:
            raise InterpolationRefused(
                f"Point {index} is not numeric ({raw!r}). Nothing was "
                "interpolated.", code="BAD_ARGUMENT") from error
        if cleaned and abs(x - cleaned[-1][0]) < 1e-12 and abs(y - cleaned[-1][1]) < 1e-12:
            # A repeated point has no length and would divide by zero in the
            # chord parametrisation; it also carries no information.
            continue
        cleaned.append((x, y))
    if len(cleaned) < 2:
        raise InterpolationRefused(
            "A spline needs at least two distinct points; this list has "
            f"{len(cleaned)} after dropping repeats. Nothing was interpolated.",
            code="SPLINE_POINTS_UNUSABLE")
    return cleaned


def _natural_second_derivatives(t: Sequence[float], y: Sequence[float]) -> list[float]:
    """The M values of a natural cubic spline through (t, y)."""
    count = len(t)
    h = [t[i + 1] - t[i] for i in range(count - 1)]
    moments = [0.0] * count
    if count == 2:
        return moments
    # Tridiagonal system for the interior points, Thomas algorithm.
    lower = [0.0] * count
    diag = [1.0] * count
    upper = [0.0] * count
    rhs = [0.0] * count
    for i in range(1, count - 1):
        lower[i] = h[i - 1]
        diag[i] = 2.0 * (h[i - 1] + h[i])
        upper[i] = h[i]
        rhs[i] = 6.0 * ((y[i + 1] - y[i]) / h[i] - (y[i] - y[i - 1]) / h[i - 1])
    for i in range(1, count):
        factor = lower[i] / diag[i - 1] if diag[i - 1] else 0.0
        diag[i] -= factor * upper[i - 1]
        rhs[i] -= factor * rhs[i - 1]
    moments[count - 1] = 0.0
    for i in range(count - 2, 0, -1):
        moments[i] = ((rhs[i] - upper[i] * moments[i + 1]) / diag[i]
                      if diag[i] else 0.0)
    return moments


def _evaluate(t: Sequence[float], y: Sequence[float],
              moments: Sequence[float], at: float) -> float:
    count = len(t)
    if at <= t[0]:
        return y[0]
    if at >= t[-1]:
        return y[-1]
    index = 0
    while index < count - 2 and at > t[index + 1]:
        index += 1
    h = t[index + 1] - t[index]
    a = t[index + 1] - at
    b = at - t[index]
    return (moments[index] * a ** 3 / (6.0 * h)
            + moments[index + 1] * b ** 3 / (6.0 * h)
            + (y[index] - moments[index] * h * h / 6.0) * (a / h)
            + (y[index + 1] - moments[index + 1] * h * h / 6.0) * (b / h))


def densify(points: Iterable[Any], max_segment_mm: float,
            tolerance: float = 1e-9) -> dict[str, Any]:
    """Sample the natural cubic spline through ``points`` every ``max_segment_mm``.

    Returns the new point list plus what it did, so a caller can publish "11
    points in, 55 out" instead of silently changing the curve it was given. The
    ends are preserved exactly: a densified outline still closes.
    """
    try:
        spacing = float(max_segment_mm)
    except (TypeError, ValueError) as error:
        raise InterpolationRefused(
            f"max_segment_mm must be a number; got {max_segment_mm!r}. Nothing "
            "was interpolated.", code="BAD_ARGUMENT") from error
    if spacing <= tolerance:
        raise InterpolationRefused(
            f"max_segment_mm must be greater than {tolerance:g} mm; got "
            f"{spacing:g}. Nothing was interpolated.", code="BAD_ARGUMENT")
    cleaned = _clean(points)
    chord = [0.0]
    for i in range(1, len(cleaned)):
        chord.append(chord[-1] + math.hypot(cleaned[i][0] - cleaned[i - 1][0],
                                            cleaned[i][1] - cleaned[i - 1][1]))
    total = chord[-1]
    if total <= tolerance:
        raise InterpolationRefused(
            "The points span no length, so there is no curve to sample. Nothing "
            "was interpolated.", code="SPLINE_POINTS_UNUSABLE")
    xs = [point[0] for point in cleaned]
    ys = [point[1] for point in cleaned]
    mx = _natural_second_derivatives(chord, xs)
    my = _natural_second_derivatives(chord, ys)
    pieces = max(1, int(math.ceil(total / spacing)))
    sampled: list[Point] = [(xs[0], ys[0])]
    for step in range(1, pieces):
        at = total * step / pieces
        sampled.append((_evaluate(chord, xs, mx, at),
                        _evaluate(chord, ys, my, at)))
    sampled.append((xs[-1], ys[-1]))
    return {
        "points": sampled,
        "input_points": len(cleaned),
        "output_points": len(sampled),
        "chord_mm": round(total, 6),
        "spacing_mm": round(total / pieces, 6),
        "max_segment_mm": spacing,
        "method": "natural cubic spline, chord-length parametrisation, sampled "
                  "uniformly so no segment is longer than max_segment_mm",
    }


def deviation(point: Point, points: Sequence[Point]) -> float:
    """Distance from ``point`` to the polyline through ``points``."""
    if not points:
        return math.inf
    if len(points) == 1:
        return math.hypot(point[0] - points[0][0], point[1] - points[0][1])
    best = math.inf
    for i in range(len(points) - 1):
        (x1, y1), (x2, y2) = points[i], points[i + 1]
        dx, dy = x2 - x1, y2 - y1
        length2 = dx * dx + dy * dy
        if length2 <= 0.0:
            distance = math.hypot(point[0] - x1, point[1] - y1)
        else:
            t = max(0.0, min(1.0, ((point[0] - x1) * dx
                                   + (point[1] - y1) * dy) / length2))
            distance = math.hypot(point[0] - (x1 + t * dx),
                                  point[1] - (y1 + t * dy))
        best = min(best, distance)
    return best
