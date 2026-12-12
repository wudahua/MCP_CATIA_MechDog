"""The tensor's own axes, and the reply that names a revolve's direction.

Two things a build can get wrong while every other number agrees:

  * a part revolved about the WRONG axis - same volume, same area, same centre of
    gravity, a correct instance rotation, and a solid lying crosswise;
  * a reply that says "the vertical axis of '草图.1'" without saying which way
    that is in part coordinates, which is the whole difference between +X, +Y and
    +Z depending on the plane.

Both were live on 2026-12-12: the nail-clipper file P05 was drawn on zx and
revolved about the vertical (= +X) while its bore had to be along Y. The numbers
below are that part's and that rivet's, measured on B30, so the tolerance is
tested against a real 0.276 % (the rivet's crescent notch) rather than a
synthetic perfect case.
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from catia_mcp import tensor
from catia_mcp.tools.measurement import MeasurementTools
from catia_mcp.tools.part_design import PartDesignTools


def diag(a: float, b: float, c: float) -> list[list[float]]:
    return [[a, 0.0, 0.0], [0.0, b, 0.0], [0.0, 0.0, c]]


# ── the measured tensors these decisions are made against ──────────────────
P05_RING = diag(4.843790e-10, 7.002940e-10, 4.843790e-10)      # axis Y
P01_RIVET = diag(1.381980e-08, 1.385808e-08, 1.326521e-09)     # axis Z, 0.276 %
P03_BOARD = diag(2.141294e-08, 4.764960e-07, 4.962756e-07)     # no axis


def test_moments_come_back_sorted_and_axes_are_unit() -> None:
    moments, axes = tensor.jacobi(diag(3.0, 1.0, 2.0))
    assert moments == pytest.approx([1.0, 2.0, 3.0])
    for axis in axes:
        assert math.sqrt(sum(c * c for c in axis)) == pytest.approx(1.0)
        largest = max(range(3), key=lambda i: abs(axis[i]))
        assert axis[largest] > 0          # a sign is not a fact about a body


def test_a_rotated_tensor_gives_the_rotated_axis() -> None:
    """Off-diagonal terms are the whole point - a diagonal-only solver is not one."""
    c, s = math.cos(math.radians(45.0)), math.sin(math.radians(45.0))
    rotation = [[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]]
    base = diag(1e-9, 2e-9, 1e-9)
    rotated = [[sum(rotation[i][k] * base[k][l] * rotation[j][l]
                    for k in range(3) for l in range(3)) for j in range(3)]
               for i in range(3)]
    found = tensor.axis_of_revolution(rotated)
    assert found is not None
    assert found["axis"] == pytest.approx([0.0, math.sqrt(0.5), math.sqrt(0.5)])


def test_the_ring_reports_y_and_the_rivet_reports_z() -> None:
    ring = tensor.axis_of_revolution(P05_RING)
    rivet = tensor.axis_of_revolution(P01_RIVET)
    assert ring is not None and ring["axis"] == pytest.approx([0.0, 1.0, 0.0])
    assert ring["pair_spread"] == pytest.approx(0.0, abs=1e-6)
    assert rivet is not None and rivet["axis"] == pytest.approx([0.0, 0.0, 1.0])
    # the crescent notch: 0.276 % is passed on purpose, and published as a number
    assert rivet["pair_spread"] == pytest.approx(0.00276, abs=5e-5)


def test_a_plate_has_no_axis_and_says_why() -> None:
    assert tensor.axis_of_revolution(P03_BOARD) is None
    text = tensor.describe(P03_BOARD)
    assert "no axis" in text and "not a solid of revolution" in text


def test_a_cube_has_no_axis_either_and_that_is_a_different_answer() -> None:
    assert tensor.axis_of_revolution(diag(1.0, 1.0, 1.0)) is None
    assert "all three principal moments agree" in tensor.describe(diag(1.0, 1.0, 1.0))


def test_an_all_zero_tensor_is_refused_rather_than_named() -> None:
    assert tensor.axis_of_revolution(diag(0.0, 0.0, 0.0)) is None
    assert "every principal moment is zero" in tensor.describe(diag(0.0, 0.0, 0.0))


@pytest.mark.parametrize("bad", [None, [[1.0, 0.0], [0.0, 1.0]], [[1.0, 0.0, "x"]],
                                 [[1.0, 0.0, 0.0], [0.0, float("nan"), 0.0],
                                  [0.0, 0.0, 1.0]]])
def test_a_matrix_that_is_not_one_is_rejected_not_guessed(bad: object) -> None:
    with pytest.raises(tensor.TensorRejected):
        tensor.jacobi(bad)          # type: ignore[arg-type]


def test_the_inertia_payload_carries_the_axis() -> None:
    fields = MeasurementTools._matrix_fields(
        [0.000061] + [P05_RING[i][j] for i in range(3) for j in range(3)])
    assert fields["axis_of_revolution"]["axis"] == pytest.approx([0.0, 1.0, 0.0])
    assert fields["principal_moments_kg_m2"] == pytest.approx(
        [4.843790e-10, 4.843790e-10, 7.002940e-10])
    assert "axis_of_revolution_note" in fields


def test_the_payload_says_null_for_a_plate_rather_than_an_axis() -> None:
    fields = MeasurementTools._matrix_fields(
        [0.001] + [P03_BOARD[i][j] for i in range(3) for j in range(3)])
    assert fields["axis_of_revolution"] is None
    assert fields["principal_moments_kg_m2"] is not None


def test_principal_moments_are_null_when_the_tensor_cannot_be_read() -> None:
    """None, not [0, 0, 0]: zeros read as "measured, and they are zero"."""
    from catia_mcp.tools.measurement import _principal_moments

    assert _principal_moments([[1.0]]) is None


# ── the reply: which way "vertical" points ────────────────────────────────
ZX_AXES = ([0.0, 0.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0])   # zx: H=+Z V=+X


def test_the_shaft_reply_says_where_vertical_points() -> None:
    text = PartDesignTools._axis_label("vertical", SimpleNamespace(Name="草图.1"), ZX_AXES)
    assert "the vertical axis of '草图.1'" in text
    assert "along (+1.0000, +0.0000, +0.0000)" in text
    assert "the line through (0.0000, 0.0000, 0.0000)" in text


def test_horizontal_is_the_other_axis_of_the_same_read() -> None:
    text = PartDesignTools._axis_label("horizontal", SimpleNamespace(Name="S"), ZX_AXES)
    assert "along (+0.0000, +0.0000, +1.0000)" in text


def test_without_a_read_the_reply_says_less_instead_of_guessing() -> None:
    for unusable in (None, [], ("x",), ([0, 0, 0],)):            # no axis system
        text = PartDesignTools._axis_label("vertical", SimpleNamespace(Name="S"), unusable)
        assert text == "the vertical axis of 'S'"


def test_an_element_name_is_still_not_dressed_up_as_a_sketch_axis() -> None:
    text = PartDesignTools._axis_label("Axis.3", SimpleNamespace(Name="S"), ZX_AXES)
    assert "not a sketch axis" in text and "along" not in text
