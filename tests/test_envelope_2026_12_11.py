"""0.3.182: the extreme that was 78 mm wrong, and the check that now catches it.

Offline only. The numbers are the ones measured on B30 2026-12-11 against the
2026-12-11 report's own wheel (``shina.CATPart``), quoted here so the assertions
are not the only record:

  ``catia_get_extreme_point(axis='all')`` answered +x = 400.000000 as PROVED -
  two planes at 400.02 and 401.02 each subtracted their gap to it and differed by
  0.000000 mm - while the STL mesh of the same part ends at 322.125 and the
  report's design figure is 322.32. The same call refused +y/-y/+z/-z. Direct
  readings of the operator show why: a plane at x=330 (8 mm clear of the solid)
  answers a 0.0 gap, a plane at x=401 answers 1.0, and a point at (600,0,0)
  answers 200.0 - all consistent with a surface at x=400 rather than at 322.32.

The check itself is in ``catia_mcp/envelope.py``: every claim is put against the
mesh box, whose only inexactness is the chord sag (0.47-1.52 % of the extent,
measured across this project's parts).
"""
from __future__ import annotations

import pytest

from catia_mcp import envelope

# ── the wheel, in numbers ─────────────────────────────────────────────────
WHEEL_MESH_LOW = -322.125
WHEEL_MESH_HIGH = 322.125
WHEEL_EXTENT = WHEEL_MESH_HIGH - WHEEL_MESH_LOW          # 644.25
WHEEL_CLAIM = 400.0                                       # what was published
WHEEL_TRUTH = 322.32                                      # design value
WHEEL_ALLOWANCE = envelope.chord_allowance(WHEEL_EXTENT)  # 19.3275


def test_the_allowance_is_twice_the_measured_chording_rate() -> None:
    """0.015 x 2 x 644.25 = 19.3275 mm: generous on purpose.

    A false refusal costs a caller the number they came for, so the allowance is
    twice the worst chording ever measured here (1.52 % on an R12 cylinder). The
    claim it has to catch is 77.9 mm out, four times that.
    """
    assert WHEEL_ALLOWANCE == pytest.approx(19.3275, abs=1e-9)
    assert envelope.chord_allowance(12.0) == pytest.approx(0.36, abs=1e-9)
    # The floor takes over on a small feature, so a 1 mm pin is not held to 0.03.
    assert envelope.chord_allowance(1.0) == pytest.approx(0.05, abs=1e-9)
    # A negative or zero extent is arithmetic, not a crash.
    assert envelope.chord_allowance(0.0) == pytest.approx(0.05, abs=1e-9)
    assert envelope.chord_allowance(-644.0) == pytest.approx(19.32, abs=1e-9)


def test_the_published_400_is_refused_and_says_by_how_much() -> None:
    verdict = envelope.check_claim(WHEEL_CLAIM, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                                   WHEEL_ALLOWANCE)
    assert verdict["verdict"] == envelope.VERDICT_HIGH
    assert verdict["excess_mm"] == pytest.approx(77.875, abs=1e-6)
    assert verdict["multiple"] == pytest.approx(4.03, abs=0.01)
    assert verdict["anchor_mm"] == pytest.approx(322.125)
    assert verdict["side"] == "high"


def test_the_design_value_passes_the_same_check() -> None:
    """322.32 is 0.195 mm outside the mesh - inside the 19.3 mm allowance.

    So the check refuses what the operator invented and keeps what the drawing
    says, which is the whole point: it is not a "reject anything bigger than the
    mesh" rule.
    """
    verdict = envelope.check_claim(WHEEL_TRUTH, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                                   WHEEL_ALLOWANCE)
    assert verdict["verdict"] == envelope.VERDICT_OK
    assert verdict["excess_mm"] == pytest.approx(0.195, abs=1e-6)


def test_the_minus_side_is_anchored_on_the_mesh_low_side() -> None:
    """-x is anchored at -322.125, so -400 is refused and -322.32 is kept."""
    bad = envelope.check_claim(-WHEEL_CLAIM, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                               WHEEL_ALLOWANCE, want_max=False)
    assert bad["verdict"] == envelope.VERDICT_HIGH
    assert bad["anchor_mm"] == pytest.approx(WHEEL_MESH_LOW)
    assert bad["side"] == "low"
    good = envelope.check_claim(-WHEEL_TRUTH, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                                WHEEL_ALLOWANCE, want_max=False)
    assert good["verdict"] == envelope.VERDICT_OK


def test_a_claim_inside_the_mesh_is_reported_not_refused() -> None:
    """The mesh covers every visible element, so 'inside' proves nothing.

    A surface or wireframe outside the body inflates the box, so refusing a claim
    for sitting inside it would refuse correct numbers on any document that has
    construction geometry on screen. It is flagged instead.
    """
    verdict = envelope.check_claim(300.0, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                                   WHEEL_ALLOWANCE)
    assert verdict["verdict"] == envelope.VERDICT_OK
    assert verdict["inside_mesh"] is True
    assert verdict["excess_mm"] == pytest.approx(-22.125, abs=1e-6)


def test_no_mesh_is_not_a_verdict_about_the_claim() -> None:
    """A mesh that could not be exported must not silently pass a claim."""
    for args in ((400.0, None, None, WHEEL_ALLOWANCE),
                 (None, -1.0, 1.0, WHEEL_ALLOWANCE)):
        verdict = envelope.check_claim(*args)
        assert verdict["verdict"] == envelope.VERDICT_NO_MESH
        assert set(verdict) == {"verdict", "allowance_mm"}


def test_a_zero_allowance_does_not_divide_by_zero() -> None:
    verdict = envelope.check_claim(400.0, -1.0, 1.0, 0.0)
    assert verdict["verdict"] == envelope.VERDICT_HIGH
    assert verdict["multiple"] is None


def test_the_sentence_names_the_axis_the_number_and_the_multiple() -> None:
    verdict = envelope.check_claim(WHEEL_CLAIM, WHEEL_MESH_LOW, WHEEL_MESH_HIGH,
                                   WHEEL_ALLOWANCE)
    sentence = envelope.describe([{"axis": "+x", **verdict}], "'shina'")
    assert "+x claimed 400.000000 mm" in sentence
    assert "77.875000 mm outside the mesh's 322.125000" in sentence
    assert "4.0x the 19.328 mm chording allowance" in sentence
    assert "not an extreme of this solid" in sentence
    assert "'shina'" in sentence
    assert envelope.describe([]) == ""


def test_what_can_be_said_instead_is_an_interval_not_a_number() -> None:
    interval = envelope.proved_interval(WHEEL_MESH_HIGH, WHEEL_ALLOWANCE)
    assert interval["low_mm"] == pytest.approx(322.125)
    assert interval["high_mm"] == pytest.approx(341.4525)
    assert interval["width_mm"] == pytest.approx(19.3275)
    # The design value must be inside it, or the interval would refuse the very
    # number the caller needs.
    assert interval["low_mm"] <= WHEEL_TRUTH <= interval["high_mm"]
    low_side = envelope.proved_interval(WHEEL_MESH_LOW, WHEEL_ALLOWANCE,
                                        want_max=False)
    assert low_side["low_mm"] == pytest.approx(-341.4525)
    assert low_side["high_mm"] == pytest.approx(-322.125)


def test_the_check_is_a_pure_function_of_its_numbers() -> None:
    """No COM, no session state: the rule must be testable on its own."""
    first = envelope.check_claim(400.0, -1.0, 1.0, 0.1)
    second = envelope.check_claim(400.0, -1.0, 1.0, 0.1)
    assert first == second
    assert first["verdict"] == envelope.VERDICT_HIGH
