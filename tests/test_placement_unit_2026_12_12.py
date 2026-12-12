"""2026-12-12 report: the placement unit, and the check that cannot be silent.

The report's own numbers say its `Position` values were in METRES while its
geometry was in millimetres: an instance whose local centre of gravity is (0,0,0)
came back at (0.0527, 0.0378, 0.0855) - its origin divided by 1000. Every other
number in that report follows from the same factor, including the "1 mm
resolution" of `position` (three decimals of a metre-valued number).

On B30 the same read gives millimetres (writing (-50,-40,140) reads back exactly
that, measured 2026-12-12), and the option that decides it is not exposed:
`app.SettingControllers.Count` answers 84 but `Item(i)` raises for every index,
and Document/Part/Product/Application expose no unit attribute.

So the unit is a caller statement, and the 1000x is caught by a one-sided shape
check. Both are pinned here, offline.
"""
from __future__ import annotations

import math

import pytest

from catia_mcp import units
from catia_mcp.results import ArgumentRejected


def test_the_table_is_millimetres_per_unit() -> None:
    assert units.factor_for(None) == 1.0
    assert units.factor_for("mm") == 1.0
    assert units.factor_for("m") == 1000.0
    assert units.factor_for("CM") == 10.0
    assert units.label_for("M") == "m"


def test_an_unknown_unit_is_refused_with_the_list() -> None:
    with pytest.raises(ArgumentRejected) as caught:
        units.factor_for("inch")
    assert "position_unit must be one of" in str(caught.value)
    assert "m" in str(caught.value)


def test_to_mm_scales_a_placement() -> None:
    assert units.to_mm([-50.0, -40.0, 140.0], "mm") == [-50.0, -40.0, 140.0]
    assert units.to_mm([-0.05, -0.04, 0.14], "m") == [-50.0, -40.0, 140.0]


def test_the_reports_own_numbers_are_the_meter_case() -> None:
    """Its P05 value is its origin in metres - the one reading that says which."""
    origin_mm = [-52.7261, -37.7573, 85.5362]
    reported = [-0.0527, -0.0378, 0.0855]   # printed to 4 decimals of a METRE
    # 1e-4 m = 0.1 mm, so the agreement can only be to 0.05 mm - which is the
    # point: a 4-decimal metre reading is a 0.1 mm reading, and that is the
    # resolution the report complained about in `position`.
    assert all(abs(a - b) < 0.05 for a, b in
               zip(units.to_mm(reported, "m"), origin_mm))


def test_suspect_metres_needs_more_than_one_placement() -> None:
    """An assembly centred on its origin has ONE distinct translation.

    Flagging it would cry wolf on every correctly centred assembly, which is the
    failure mode a warning must not have.
    """
    assert units.suspect_metres([0.0, 0.0], [10.0, 10.0]) is False
    assert units.suspect_metres([0.0, 0.152], [10.0, 10.0]) is True


def test_suspect_metres_is_relative_to_the_parts() -> None:
    # 1.5 mm between parts that are ~9 mm across is a real assembly.
    assert units.suspect_metres([0.0, 1.5], [9.28, 9.28]) is False
    # ... but 0.15 mm between them is not.
    assert units.suspect_metres([0.0, 0.152], [9.28, 9.28]) is True
    # and a part smaller than a millimetre is not evidence either way.
    assert units.suspect_metres([0.0, 0.01], [0.5, 0.5]) is False


def test_the_placement_scale_check_reports_the_numbers_it_used() -> None:
    from catia_mcp.tools.measurement import _placement_scale_check

    rows = [
        {"placement_mm": {"x": 0.0, "y": 0.0, "z": 0.0}, "volume_mm3": 800.0},
        {"placement_mm": {"x": -0.05, "y": -0.04, "z": 0.14}, "volume_mm3": 800.0},
    ]
    payload = _placement_scale_check(rows)
    scale = payload["placement_scale"]
    assert scale["verdict"] == "SUSPECT_UNIT"
    assert scale["largest_placement_mm"] == pytest.approx(0.152, abs=0.002)
    assert scale["largest_part_mm"] == pytest.approx(9.28, abs=0.02)
    assert "position_unit='m'" in scale["why"]


def test_a_correct_assembly_gets_no_warning() -> None:
    from catia_mcp.tools.measurement import _placement_scale_check

    rows = [
        {"placement_mm": {"x": 0.0, "y": 0.0, "z": 0.0}, "volume_mm3": 800.0},
        {"placement_mm": {"x": -50.0, "y": -40.0, "z": 140.0}, "volume_mm3": 800.0},
    ]
    assert _placement_scale_check(rows) == {}


def test_a_box_row_without_volume_still_has_a_size() -> None:
    from catia_mcp.tools.measurement import _placement_scale_check

    rows = [
        {"placement_mm": {"x": 0.0, "y": 0.0, "z": 0.0},
         "dimensions": {"length_x": 20.0, "length_y": 10.0, "length_z": 4.0}},
        {"placement_mm": {"x": 0.0, "y": 0.0, "z": 0.15},
         "dimensions": {"length_x": 20.0, "length_y": 10.0, "length_z": 4.0}},
    ]
    scale = _placement_scale_check(rows)["placement_scale"]
    assert scale["largest_part_mm"] == 20.0
    assert math.isclose(scale["largest_placement_mm"], 0.15, abs_tol=1e-6)
