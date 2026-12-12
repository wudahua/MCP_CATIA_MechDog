"""What this tool can and cannot say about a half-thickness rim.

2026-12-12 B32 report §3: a 1 mm plate, R0.5 (half the thickness), 50 of 50
edges selected, FEATURE_CREATION_FAILED at R 0.5 / 0.499 / 0.49 / 0.4.

A first attempt at a "half-thickness warning" keyed it on edge length
(`edge <= 2R`). That case has NO edge shorter than 2R = 1.0 mm - its short
edges are 2-10 mm - so the warning would never have fired on the very report
that asked for it. The real signature is the wall thickness, which needs a
bounding-box read this method does not make. So the fix is not a predicate:
it is telling the caller, in `allow_overcut`'s own description, what that
parameter does and does not buy on a half-thickness rim.

These tests pin that the description says both halves of the truth. They also
pin the reason there is no length-based predicate, so the next person does not
re-add one that cannot fire.
"""
from __future__ import annotations

import inspect

from catia_mcp.tools.part_design import PartDesignTools


def _fillet_definition() -> dict:
    for definition in PartDesignTools(connection=None).get_tool_definitions():
        if definition["name"] == "catia_fillet":
            return definition
    raise AssertionError("catia_fillet is not registered")


def test_allow_overcut_names_the_partial_result_it_buys() -> None:
    """It must say '12 of 50 edges', not imply the rim closes."""
    text = _fillet_definition()["inputSchema"]["properties"]["allow_overcut"][
        "description"]
    assert "PART" in text
    assert "12 of" in text and "50" in text
    # The limitation is the point: no parameter closes the rim.
    assert "does NOT give the whole rim" in text


def test_allow_overcut_says_lowering_r_does_not_help() -> None:
    """The report tried 0.499 / 0.49 / 0.4 and all refused — say so."""
    text = _fillet_definition()["inputSchema"]["properties"]["allow_overcut"][
        "description"]
    assert "0.499" in text and "0.4" in text
    assert "refused" in text


def test_no_length_based_half_thickness_predicate_survives() -> None:
    """A length rule cannot see this case, so it must not be there.

    The 1 mm plate's edges are 1.5 mm and up; `edge <= 2R` with R0.5 is empty.
    Asserting the absence keeps someone from adding back a warning that reads
    well and never fires.
    """
    source = inspect.getsource(PartDesignTools._fillet_all_edges)
    assert "HALF-THICKNESS CANDIDATE" not in source
    # And the reason is recorded where the next reader will look.
    assert "NOT detectable from edge lengths" in source


def test_the_length_rule_that_does_exist_is_about_edge_length() -> None:
    """`too_short` stays what it says: edges shorter than 2R, nothing more."""
    source = inspect.getsource(PartDesignTools._fillet_all_edges)
    assert "too_short = [value for value in lengths if value < 2 * radius]" in source
