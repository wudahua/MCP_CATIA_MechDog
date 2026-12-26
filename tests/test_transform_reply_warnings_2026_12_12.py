"""Two things a write reply should say before the caller acts on it.

From the 2026-12-12 B32 report (§2.4, §4), neither a new capability — both are
about telling the caller what it already got:

  * the delivered assembly is *placed*, not *constrained*: assembly constraints
    answer E_FAIL on every route this server can reach, so a dragged instance
    does not move its neighbours. That used to be discoverable only from a
    separate refusal, and the reader treated the assembly as parametric until
    then.
  * a 13-tuple written row-major is a transpose of what `transform_13` expects,
    and the result is self-consistent — positions right, orientations wrong.
    The nail-clipper table is written row-major, so this is not hypothetical.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from catia_mcp.tools.assembly import AssemblyTools


_ASM_DIR = Path(__file__).resolve().parent.parent / "catia_mcp" / "tools" / "assembly"
SOURCE = "\n".join(p.read_text(encoding="utf-8") for p in sorted(_ASM_DIR.glob("*.py")))


def test_write_reply_states_parameterised_false() -> None:
    """Every single-component write says the placement is not parametric."""
    block = SOURCE[SOURCE.index("def _set_component_transform"):]
    assert '"parameterised": False' in block
    assert '"parameterised_because"' in block
    # It has to be in the report the caller reads, not in a docstring.
    assert block.index('"parameterised": False') < block.index(
        "return success_result(")


def test_transpose_risk_is_measured_from_the_given_numbers() -> None:
    """The gap is computed from the nine numbers, not guessed from prose."""
    block = SOURCE[SOURCE.index("def _set_component_transform"):]
    assert "_transposed_reading_deg" in block
    assert "transpose_risk" in block


def test_batch_entries_still_parse_when_the_reply_grows() -> None:
    """`_apply_placements` reads the single-call reply; new keys must not break it."""
    block = SOURCE[SOURCE.index("def _apply_placements"):]
    assert "isinstance(raw, dict)" in block and "json.loads(raw)" in block


def test_transposed_gap_of_a_real_row_major_table_clears_the_threshold() -> None:
    """I03's rotation written row-major is 9.25 deg off — a weak but real case.

    I03 is near 180 deg about Y, and a exact 180 deg turn IS its own transpose,
    so this instance is the weakest in the table: it still comes out 9.25 deg.
    (The figure earlier quoted for I03, 0.242 deg, is a DIFFERENT measurement —
    how far the local-Y image moves; the rotation as a whole moves 9.25 deg.
    Both are true; the warning must quote the rotation, because that is what
    tilts the part.)
    """
    i03 = [[-0.995397202, 0.052162474, -0.080395812],
           [0.051608569, 0.998627251, 0.008953746],
           [0.080752498, 0.004763421, -0.996722802]]
    flat = [v for row in i03 for v in row]
    gap = AssemblyTools._transposed_reading_deg(flat)
    assert gap == pytest.approx(9.246, abs=0.01)


def test_a_30_degree_turn_reports_sixty_degrees_of_gap() -> None:
    """The strongest case: transposing a 30 deg turn about Y flips it to -30."""
    import math
    t = math.radians(30.0)
    a = [[math.cos(t), 0.0, math.sin(t)], [0.0, 1.0, 0.0],
         [-math.sin(t), 0.0, math.cos(t)]]
    flat = [v for row in a for v in row]
    assert AssemblyTools._transposed_reading_deg(flat) == pytest.approx(60.0, abs=1e-6)


def test_a_symmetric_rotation_gets_no_warning() -> None:
    """A 180 deg turn about Z IS its own transpose — no false alarm."""
    a = [[-1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, 1.0]]
    flat = [v for row in a for v in row]
    assert AssemblyTools._transposed_reading_deg(flat) < 1e-6


def test_batch_reply_carries_parameterised_false() -> None:
    """The batch is how a table is applied; it must state the same fact.

    0.3.190 added `parameterised: false` to the single-component reply only.
    The 2026-12-12 B32 report wrote all five instances through
    placements=[...], so the reply it actually read said nothing about the
    delivery being placed rather than constrained.
    """
    source = SOURCE
    block = source[source.index("def _apply_placements"):]
    assert '"parameterised": False' in block
    assert '"parameterised_because"' in block


def test_batch_lifts_the_transpose_risk_to_the_top() -> None:
    """A 70-row reply hides a per-entry field; the top must name it."""
    source = SOURCE
    block = source[source.index("def _apply_placements"):]
    assert "transpose_risk" in block
    assert "max_differs_by_deg" in block
