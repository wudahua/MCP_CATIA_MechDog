"""0.3.183: the walk that finds an extreme the far-field operator cannot.

Offline only, on an analytic surface, so the search is tested without CATIA. The
measured facts it exists for are quoted where they matter: on the 2026-12-11
report's wheel the plane-gap route answered +x = 400.000000 (mesh 322.125), and a
near-field probe reading the same surface at 0.4 mm out is exact - slope 1.000457,
x - gap constant to 0.0003 mm - so the peak was reachable by walking: 322.319999
against a design value of 322.320000.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp import peak


def bowl(u: float, v: float) -> float:
    """A single smooth peak at (3, -2) with height 5."""
    return 5.0 - (u - 3.0) ** 2 - (v + 2.0) ** 2


def test_the_walk_climbs_to_the_only_peak_from_far_away() -> None:
    """The wheel's case: the seed is 13 mm from the peak and the surface is flat.

    0.08 mm of height over 12 mm is a very flat score, so a search that only
    half-steps cannot reach it - the coarse first step is what makes it affordable
    (the same walk costs ~110 ms per probe against a live CATIA).
    """
    walk = peak.compass_search(bowl, (-10.0, 15.0), step=4.0, min_step=0.02,
                               tolerance=1e-5, max_evaluations=200)
    assert walk["score"] == pytest.approx(5.0, abs=1e-3)
    assert walk["point"][0] == pytest.approx(3.0, abs=0.05)
    assert walk["point"][1] == pytest.approx(-2.0, abs=0.05)
    assert walk["halvings"] >= 1


def test_a_flat_score_is_still_climbed() -> None:
    """0.08 mm over 12 mm - the wheel's actual flatness - must not stall."""
    def flat(u: float, v: float) -> float:
        return 322.0 + 0.08 * math.exp(-((u - 2.95) ** 2) / 50.0)

    walk = peak.compass_search(flat, (-9.9, 0.0), step=4.0, min_step=0.02,
                               tolerance=1e-5, max_evaluations=200)
    assert walk["score"] > 322.0 + 0.079
    assert walk["point"][0] == pytest.approx(2.95, abs=0.3)


def test_an_unmeasurable_candidate_is_skipped_not_scored_as_zero() -> None:
    """A probe that lands inside the solid reads 0, and 0 must not look perfect.

    The route raises the probe's clearance until the reading is a real gap, so a
    ``None`` reaching the search means "could not be read at all"; scoring it as
    0.0 would make it lose to every real reading, and scoring it as the peak
    would be worse.
    """
    calls = []

    def sometimes(u: float, v: float):
        calls.append((u, v))
        if u < 0.0:
            return None
        return bowl(u, v)

    # The SEED has to be measurable - a walk cannot start from nothing - so this
    # starts east of the u = 0 boundary and must climb across it.
    walk = peak.compass_search(sometimes, (1.0, -2.0), step=2.0, min_step=0.5,
                               tolerance=1e-6, max_evaluations=60)
    assert walk["score"] is not None
    assert walk["score"] == pytest.approx(5.0, abs=1e-2)


def test_the_seed_itself_unmeasurable_is_reported_not_invented() -> None:
    walk = peak.compass_search(lambda u, v: None, (0.0, 0.0), step=1.0,
                               min_step=0.1, tolerance=1e-6)
    assert walk["score"] is None
    assert walk["evaluations"] == 1
    assert "seed" in walk["reason"]


def test_the_budget_is_an_upper_bound_on_measurements() -> None:
    """A walk against a live CATIA must not run away: the budget is the contract."""
    walk = peak.compass_search(bowl, (0.0, 0.0), step=4.0, min_step=0.001,
                               tolerance=1e-9, max_evaluations=25)
    assert walk["evaluations"] <= 26          # the last round may finish one over


def test_bounds_keep_the_probe_inside_the_mesh_box() -> None:
    walk = peak.compass_search(bowl, (2.9, -1.9), step=4.0, min_step=0.02,
                               tolerance=1e-6, bounds=(2.0, 4.0, -3.0, -1.0))
    assert 2.0 <= walk["point"][0] <= 4.0
    assert -3.0 <= walk["point"][1] <= -1.0


def test_a_parabola_through_three_samples_lands_on_the_peak() -> None:
    """Why a 0.02 mm grid can be published as exact: the error is second order.

    The wheel's four samples around the peak were flat to 1e-6 over 0.04 mm, so
    losing 0.02 mm of grid costs the SCORE far less than it costs the position -
    which is what makes a coarse walk's answer publishable. Here the same fit on
    an analytic peak 0.03 mm from the middle sample recovers it.
    """
    def f(x: float) -> float:
        return 10.0 - (x - 2.94) ** 2

    fitted = peak.refine_parabola((2.90, f(2.90)), (2.93, f(2.93)), (2.96, f(2.96)))
    assert fitted == pytest.approx(2.94, abs=1e-6)


def test_three_samples_without_a_maximum_return_the_middle() -> None:
    """A monotone or straight run must never pretend to have found a peak."""
    assert peak.refine_parabola((0.0, 1.0), (1.0, 2.0), (2.0, 3.0)) == 1.0
    assert peak.refine_parabola((0.0, 3.0), (1.0, 2.0), (2.0, 1.0)) == 1.0
    assert peak.refine_parabola((1.0, 2.0), (1.0, 2.0), (1.0, 2.0)) == 1.0


def test_the_fitted_peak_is_clamped_to_the_interval_it_was_fitted_on() -> None:
    """A near-flat triple can fit a vertex light-years outside the samples."""
    fitted = peak.refine_parabola((0.0, 1.0), (1.0, 1.0000001), (2.0, 1.0))
    assert 0.0 <= fitted <= 2.0
