"""An exact-looking extreme, checked against the one bound that is available.

``catia_get_extreme_point`` reads an extreme by placing a plane outside the solid
and subtracting the gap the plane-to-solid distance reports. The answer LOOKS
proved, because two plane positions agree - and that agreement is exactly what
does not prove it: it proves the operator is CONSISTENT, not that it is right.
Measured on B30 2026-12-11 against the 2026-12-11 report's wheel:

=============  ===============  ================================
position       operator says    the truth
=============  ===============  ================================
x = 330.0      0.0 mm gap       the solid ends at 322.32
x = 400.0      0.0 mm gap       idem
x = 401.0      1.0 mm gap       idem
(600, 0, 0)    200.0 mm         idem; the real distance is 277.7
=============  ===============  ================================

so the operator answers as if the surface were at x = 400, with slope 1. Two
plane positions then agree perfectly and the tool published ``+x = 400.000000``
as proved for a part whose mesh ends at 322.125 - 77.9 mm too large - while
refusing the other four axes because the same operator answered nothing there.

Nothing inside that route can see the error. What can see it is the STL mesh: its
facets tessellate the surface, so the mesh box differs from the real box by the
chord sag and nothing else - measured at 0.47-1.52 % of the extent on every part
this project has checked. A claim that sits FURTHER OUT than the mesh by far more
than that sag is not an extreme of this solid, however well its readings agree.

The check is deliberately one-sided. The mesh exported here covers every VISIBLE
element of the document, not only the body being measured, so extra geometry can
make the mesh box larger than the body's - which makes the outward test more
permissive (it can never refuse a legitimate claim) and makes the inward test
meaningless. So only the outward side is checked, and a claim that falls INSIDE
the mesh box is reported as unproven rather than refused.

This module is the arithmetic of that check and nothing else: no COM, no CATIA,
so the rule is testable on its own.
"""
from __future__ import annotations

from typing import Any

#: The chord sag measured on this project's parts, as a fraction of the extent.
#: Documented in ``catia_get_bounding_box``'s own bounds text: 0.47-0.73 % on the
#: parts it was first measured on, 1.52 % on an R12 cylinder.
CHORD_RATE = 0.015

#: Twice the measured rate: the check exists to catch a claim tens of millimetres
#: out, not to refuse a legitimate chording, and a false refusal costs a caller
#: the number they came for.
CHORD_SAFETY = 2.0

#: A floor, so a 2 mm pin is not held to a 0.06 mm allowance.
CHORD_FLOOR_MM = 0.05

#: What a claim gets called in a reply.
VERDICT_OK = "consistent"
VERDICT_HIGH = "beyond_mesh"
VERDICT_NO_MESH = "no_mesh"


def chord_allowance(extent_mm: float,
                    rate: float = CHORD_RATE,
                    safety: float = CHORD_SAFETY,
                    floor_mm: float = CHORD_FLOOR_MM) -> float:
    """How far beyond the mesh box a TRUE extreme may legitimately sit.

    ``extent_mm`` is the mesh extent along the same axis - the sag scales with
    the feature, so a 644 mm wheel is allowed a coarser mesh than a 20 mm block
    without either of them being read as a broken operator.
    """
    extent = abs(float(extent_mm))
    return max(abs(float(rate)) * abs(float(safety)) * extent, abs(float(floor_mm)))


def check_claim(claim_mm: float | None,
                mesh_low_mm: float | None,
                mesh_high_mm: float | None,
                allowance_mm: float,
                want_max: bool = True) -> dict[str, Any]:
    """Whether one axis's claim can be an extreme of the solid.

    The solid CONTAINS its tessellation, so on the outward side the real extreme
    is at or beyond the mesh's - by the sag and no more. ``want_max`` says which
    side of the box the claim describes: ``+x`` is anchored on the mesh's high
    side, ``-x`` on its low side. That is the whole rule; on the wheel it reads

        400.000000  vs  anchor 322.125   -> 77.875 mm out, 4.0x the 19.328 mm
                                            allowance  -> beyond_mesh
        322.320000  vs  anchor 322.125   -> 0.195 mm out   -> consistent

    so it refuses what the operator invented and keeps what the drawing says.
    """
    if claim_mm is None or mesh_low_mm is None or mesh_high_mm is None:
        return {"verdict": VERDICT_NO_MESH, "allowance_mm": round(float(allowance_mm), 6)}
    claim = float(claim_mm)
    allowance = abs(float(allowance_mm))
    anchor = float(mesh_high_mm) if want_max else float(mesh_low_mm)
    outward = (claim - anchor) if want_max else (anchor - claim)
    if outward > allowance:
        return {
            "verdict": VERDICT_HIGH,
            "claim_mm": round(claim, 6),
            "anchor_mm": round(anchor, 6),
            "side": "high" if want_max else "low",
            "excess_mm": round(outward, 6),
            "allowance_mm": round(allowance, 6),
            "multiple": round(outward / allowance, 2) if allowance else None,
        }
    return {
        "verdict": VERDICT_OK,
        "claim_mm": round(claim, 6),
        "anchor_mm": round(anchor, 6),
        "side": "high" if want_max else "low",
        "excess_mm": round(outward, 6),
        "allowance_mm": round(allowance, 6),
        "inside_mesh": outward < 0.0,
    }


def proved_interval(anchor_mm: float, allowance_mm: float,
                    want_max: bool = True) -> dict[str, float]:
    """The interval the real extreme is PROVED to lie in, when a claim failed.

    Not a measurement of the extreme: the mesh is exact up to the chording, so
    the true value is at or beyond the mesh's own side and at most one sag
    further out. On the wheel that is 322.125 .. 341.45 for a design value of
    322.32 - wide, and the only honest thing this build can say there.
    """
    anchor = float(anchor_mm)
    span = abs(float(allowance_mm))
    low, high = (anchor, anchor + span) if want_max else (anchor - span, anchor)
    return {"low_mm": round(low, 6), "high_mm": round(high, 6),
            "width_mm": round(span, 6)}


def describe(refuted: list[dict[str, Any]], axis_label: str = "") -> str:
    """One sentence naming what was refused and by how much."""
    if not refuted:
        return ""
    parts = []
    for item in refuted:
        which = str(item.get("axis") or "?")
        if item.get("verdict") == VERDICT_HIGH:
            side = "outside" if item.get("side") == "high" else "lower than"
            parts.append(
                f"{which} claimed {item['claim_mm']:.6f} mm, which is "
                f"{item['excess_mm']:.6f} mm {side} the mesh's "
                f"{item.get('anchor_mm', 0.0):.6f} on that side - "
                f"{item.get('multiple', 0.0):.1f}x the {item['allowance_mm']:.3f} mm "
                "chording allowance, so it is not an extreme of this solid")
    label = f" on {axis_label}" if axis_label else ""
    return "; ".join(parts) + label
