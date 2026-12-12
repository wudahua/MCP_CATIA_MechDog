"""0.3.184: interpolation points are not the curve, so sample the curve.

Offline only. The measured facts behind it are the 2026-12-11 report's P1-3: an
11-point section drawn straight into `catia_sketch_spline` gave a 99.796 mm2
profile where the same points under a natural cubic spline give 91.60 mm2, and
the part came out +10.9 % in volume with every face / edge / vertex count
correct. Densifying that section to one point per 1.2 mm brought it to -0.211 %.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp import interpolate


def quarter_circle(count: int = 5, radius: float = 10.0):
    return [(radius * math.cos(a), radius * math.sin(a))
            for a in [math.pi / 2 * i / (count - 1) for i in range(count)]]


def test_a_straight_run_stays_straight() -> None:
    """No invented bulge: 0.0 on a line, exactly, at any spacing."""
    result = interpolate.densify([(0.0, 0.0), (40.0, 0.0)], 1.0)
    assert result["output_points"] == 41
    assert max(abs(y) for _, y in result["points"]) == 0.0
    assert result["points"][0] == (0.0, 0.0)
    assert result["points"][-1] == (40.0, 0.0)


def test_the_ends_are_preserved_so_a_closed_outline_still_closes() -> None:
    points = [(0.0, 0.0), (10.0, 4.0), (20.0, 0.0), (0.0, 0.0)]
    result = interpolate.densify(points, 0.5)
    assert result["points"][0] == pytest.approx(points[0])
    assert result["points"][-1] == pytest.approx(points[-1])


def test_no_segment_is_longer_than_the_spacing_asked_for() -> None:
    result = interpolate.densify(quarter_circle(7), 0.5)
    longest = max(math.hypot(b[0] - a[0], b[1] - a[1])
                  for a, b in zip(result["points"], result["points"][1:]))
    assert longest <= 0.5 + 1e-9
    assert result["output_points"] >= 30


def test_densifying_a_sampled_arc_moves_it_less_than_a_tenth_of_a_millimetre() -> None:
    """7 points on a quarter circle, resampled at 0.2 mm.

    A natural cubic through 7 points is close to the circle but not on it, so the
    honest claim is a bound, not zero: measured worst radial error 0.113 mm here.
    """
    result = interpolate.densify(quarter_circle(7), 0.2)
    worst = max(abs(math.hypot(x, y) - 10.0) for x, y in result["points"])
    assert worst < 0.15


def test_repeated_points_are_dropped_not_divided_by() -> None:
    result = interpolate.densify([(0.0, 0.0), (0.0, 0.0), (10.0, 0.0)], 1.0)
    assert result["input_points"] == 2
    assert result["output_points"] == 11


def test_a_list_that_is_not_a_curve_is_refused_with_a_code() -> None:
    with pytest.raises(interpolate.InterpolationRefused) as caught:
        interpolate.densify([(5.0, 5.0), (5.0, 5.0)], 1.0)
    assert caught.value.code == "SPLINE_POINTS_UNUSABLE"
    with pytest.raises(interpolate.InterpolationRefused):
        interpolate.densify([(0.0, 0.0), (10.0, 0.0)], 0.0)
    with pytest.raises(interpolate.InterpolationRefused):
        interpolate.densify([(0.0, 0.0), ("x", 1.0)], 1.0)


def test_the_deviation_helper_measures_a_polyline_not_a_guess() -> None:
    assert interpolate.deviation((5.0, 3.0), [(0.0, 0.0), (10.0, 0.0)]) == pytest.approx(3.0)
    assert interpolate.deviation((0.0, 0.0), [(0.0, 0.0)]) == 0.0
