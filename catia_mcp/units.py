"""One table for the length units a placement can be expressed in.

CATIA's `Position` returns its components in the SESSION's length unit, which is
a global option (`Tools > Options > General > Units`) and measurable only by
writing a known number in and reading it back:

* B30 2026-12-12: writing (-50, -40, 140) into a component's Position and reading
  the twelve components back gives (-50, -40, 140) - millimetres.
* The 2026-12-12 report's machine disagrees, and its own numbers say how: an
  instance whose local centre of gravity is (0, 0, 0) came back as
  (-0.0527, -0.0378, 0.0855), which is exactly that instance's origin divided by
  1000. Every other number in that report follows from the same factor.

The option cannot be READ: `app.SettingControllers.Count` answers 84 on B30, but
`Item(i)` raises for every index, and `Document`/`Part`/`Product`/`Application`
expose no unit attribute (probed 2026-12-12). So the unit is not something this
code can discover - it is something a caller has to state, and the tools say which
one they used. This module is the one place that turns that statement into a
number, so the two code paths cannot disagree about it.
"""

from __future__ import annotations

from catia_mcp.results import ArgumentRejected

#: millimetres per unit. mm is the default because that is what B30 returns and
#: what every other number in this codebase is in.
LENGTH_UNITS: dict[str, float] = {"mm": 1.0, "cm": 10.0, "m": 1000.0}

DEFAULT_LENGTH_UNIT = "mm"


def factor_for(unit: object) -> float:
    """Millimetres per ``unit``, or a refusal naming the ones that exist.

    ``None`` and "" mean the default rather than an error: a caller who says
    nothing gets millimetres, which is what this build measurably returns.
    """
    text = str(unit or DEFAULT_LENGTH_UNIT).strip().lower()
    if text not in LENGTH_UNITS:
        raise ArgumentRejected(
            f"position_unit must be one of {sorted(LENGTH_UNITS)} - got {unit!r}. "
            "It says what unit CATIA's Position values are in for this session; "
            "mm is what B30 returns, and 'm' is what the 2026-12-12 report's "
            "machine returned.")
    return LENGTH_UNITS[text]


def label_for(unit: object) -> str:
    """The canonical spelling of a unit argument, after the same validation."""
    text = str(unit or DEFAULT_LENGTH_UNIT).strip().lower()
    factor_for(text)                     # raises on anything unknown
    return text


def to_mm(values: list[float], unit: object) -> list[float]:
    """Scale a placement (or any Position-derived triple) into millimetres."""
    factor = factor_for(unit)
    return [float(value) * factor for value in values]


def suspect_metres(magnitudes: list[float], sizes: list[float]) -> bool:
    """True when every placement is far smaller than the parts it places.

    A unit mix is the only common cause of a whole assembly whose instances all
    sit within a tenth of a millimetre of the origin while their parts are
    millimetres to centimetres across, AND whose placements are not all the same
    (an assembly genuinely centred on its origin has one distinct translation, so
    it cannot trip this).

    Deliberately one-sided: a false positive here costs one sentence, and the
    caller has the exact remedy in it. A false negative would leave the 1000x
    silent, which is what the report is about.
    """
    if len(magnitudes) < 2 or not sizes:
        return False
    if len({round(value, 9) for value in magnitudes}) < 2:
        return False
    worst_part = max(sizes)
    if worst_part < 1.0:
        return False
    largest = max(magnitudes)
    # RELATIVE to the parts, not an absolute 0.05: the 2026-12-12 report's own
    # numbers put its instances 0.152 mm from the origin while its parts are
    # ~9 mm across, and an absolute floor of 0.05 missed that by 3x. Five per
    # cent of the largest part is the shape of the mistake - every instance
    # essentially on top of every other one - and a legitimate assembly has
    # instances spaced by something comparable to the parts they carry.
    return largest < 0.05 * worst_part and largest < 1.0
