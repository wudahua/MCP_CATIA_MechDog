"""Shared GSD constants, argument normalisers, and pure geometry helpers."""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any

from catia_mcp import dialogs, fidelity
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    envelope_message,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import ORIGIN_AXIS, plane_angle_frame, point_world
from catia_mcp.topo_search import search_topology, topology_cells


# Origin plane aliases (same convention as sketcher.py)
PLANE_MAP = {
    "xy": "PlaneXY",
    "yz": "PlaneYZ",
    "zx": "PlaneZX",
    "xz": "PlaneZX",  # alias
}

# The same idea under a different key, tool by tool: "the plane this sits on" is
# support_plane in catia_gsd_circle, support in catia_gsd_project and base_plane
# in catia_gsd_plane_offset. A wrong spelling does not fail loudly - it lands in
# **args, the tool asks for its own key, and the caller gets
# "KeyError: 'support_plane'", which reads like a server bug rather than a typo
# (cost on 2026-11-04: one debugging round, writing a probe by hand).
#
# catia_gsd_intersection is here for the opposite reason and it matters more:
# its second element is `element2`, so a caller who wrote `cutter` - the name
# catia_gsd_split uses for the same job - got a KeyError that sat inside a
# try/except and was reported as "the surfaces do not intersect". A wrong
# ANSWER, not an error, which is the worst of the three outcomes.
_ARGUMENT_ALIASES: dict[str, dict[str, str]] = {
    "catia_gsd_circle": {"support": "support_plane", "plane": "support_plane"},
    "catia_gsd_project": {"support_plane": "support", "plane": "support"},
    "catia_gsd_plane_offset": {"support": "base_plane", "plane": "base_plane"},
    "catia_gsd_intersection": {"cutter": "element2", "element": "element1"},
    "catia_gsd_split": {"element2": "cutter"},
    "catia_gsd_symmetry": {"mirror_plane": "plane"},
}

# What to do after a split refuses to update. The ORDER is the fix: until 0.3.97
# the first item was "measure a few points of the cutter", which is exactly the
# instruction the 2026-11-10 report followed three times - rebuilding a cutter
# that lay on the surface by construction, because the message body had just
# measured that combination as unsupported. Advice that contradicts the
# measurement is worse than no advice, so the unsupported case now comes first
# and "measure points" is scoped to the one case where it decides anything.
_SPLIT_FAILURE_ACTIONS = (
    "If the cutter came from catia_gsd_project onto a CURVED surface, stop "
    "rebuilding it: that combination is measured-unsupported on B30 - the "
    "projection itself, an extract of it, and a projected circle all failed "
    "(2026-11-10). Use one of the routes below instead",
    "If the element is a JOIN or an array, split the PIECE before the join and "
    "join the results afterwards",
    "If the centre of the part is not flat, do not split: cap the hole with "
    "catia_gsd_circ_pattern(cap_center=true, cap_curve=<the hole's own edge>), "
    "which needs no coplanar disc",
    "To remove material inside a closed curve on a curved surface, build a "
    "solid tool body and call catia_boolean(operation='remove') - its depth "
    "follows an axis, not the surface normal",
    "To trim a NON-PLANAR surface by a CLOSED OUTLINE SKETCH (a front-view "
    "outline), extrude the outline into a surface and split by THAT surface: "
    "one single-curve sketch per outline piece -> catia_gsd_extract each -> "
    "catia_gsd_join into one closed wire -> catia_gsd_extrude along the sketch "
    "normal past both sides -> catia_gsd_split(element=surface, cutter=<the "
    "extruded surface>). Measured on B30 2026-12-23 on the Sport_Glasses "
    "surface: the raw outline sketch as cutter failed, the extruded surface "
    "split it cleanly (3146.53 mm2 kept inside, reverse flips the side)",
    "Only for a PLANE patch is measuring points the right next step: "
    "catia_measure_distance other than 0.0000 mm there means the contour is "
    "not on the surface at all",
)


def _normalise_arguments(tool_name: str,
                         arguments: dict[str, Any]) -> dict[str, Any]:
    """Rename known alternate spellings to the key the tool actually reads.

    Never overrides a key the caller already passed, so an alias can only fill a
    hole and an explicit call stays exactly as explicit as it was.
    """
    aliases = _ARGUMENT_ALIASES.get(tool_name)
    if not aliases or not arguments:
        return arguments
    renamed = dict(arguments)
    for alias, canonical in aliases.items():
        if alias in renamed and canonical not in renamed:
            renamed[canonical] = renamed.pop(alias)
    return renamed


# Keys a tool cannot work without, checked AFTER the aliases are folded in.
#
# They are deliberately absent from each tool's JSON `required`, and that is not
# an oversight: a schema cannot express "one of three spellings" without anyOf,
# so listing the canonical name makes every alias unreachable - the client
# validates against the schema before the server sees the call. 0.3.60 shipped
# exactly that contradiction: the CHANGELOG said "all three answer to all three"
# while `required: [support_plane]` rejected `support` on the client side
# (reported 2026-11-04). The check moved here, where it can name the spellings.
_MISSING_KEYS: dict[str, tuple[str, ...]] = {
    "catia_gsd_circle": ("support_plane",),
    "catia_gsd_project": ("support",),
    "catia_gsd_plane_offset": ("base_plane",),
    "catia_gsd_intersection": ("element2",),
    "catia_gsd_split": ("cutter",),
}


def _missing_key_error(tool_name: str, arguments: dict[str, Any]) -> str | None:
    """The message for a call that gave none of a required key's spellings.

    Normalises internally so the answer does not depend on the caller having
    done it first, while still reporting the keys the CALLER typed.
    """
    resolved = _normalise_arguments(tool_name, arguments)
    missing = [key for key in _MISSING_KEYS.get(tool_name, ())
               if key not in resolved]
    if not missing:
        return None
    aliases = _ARGUMENT_ALIASES.get(tool_name) or {}
    spellings = []
    for key in missing:
        names = [key] + [alias for alias, canonical in aliases.items()
                         if canonical == key]
        spellings.append(" or ".join(f"'{name}'" for name in names))
    return (f"{tool_name} needs {' and '.join(spellings)}; got: "
            f"{sorted(arguments) or 'no arguments'}.")


# Schema fragment: an element addressed by tree name, or [x, y, z] coordinates
# (coordinates create a new 3D point on the fly).
POINT_OR_NAME = {
    "oneOf": [
        {"type": "string", "description": "Name of an existing point element"},
        {
            "type": "array",
            "items": {"type": "number"},
            "minItems": 3,
            "maxItems": 3,
            "description": "[x, y, z] coordinates in mm (creates a new point)",
        },
    ],
}


# A projection of a CLOSED curve onto a round support keeps about HALF of it,
# and that half is usable: the 0.3.98 acceptance geometry (a r=4 trace onto a
# r=40 cylinder) measured 47.2 % of the source and engraved correctly - 2.974
# mm3 out of a 5.9657 mm3 tube. So a "mostly missing" warning cannot sit at 50 %,
# which would fire on the one case that works. It sits below the half a closed
# curve legitimately loses, and above the fragment the 2026-11-10 bottle report
# got: 4.000 mm of a 63.947 mm outline = 6.3 %, one segment of seven.
_PROJECT_FRAGMENT_SHARE = 25.0

# HOW MUCH OF THE PREDICTED GROOVE THE MEASUREMENT HAS TO AGREE WITH.
#
# A tube centred ON a surface loses half of itself, so removed / predicted is 1
# when the curve lies on the material. Two ways it goes wrong, and the second is
# the dangerous one:
#
#   removed ~ 0            grazing or floating - the 2026-11-10 report, answered
#                          NO_MATERIAL, which is honest
#   0.5 .. 1.3             usable: the curve follows the surface closely enough.
#                          Measured 0.997 on a r=40 cylinder (2026-11-10), 0.997
#                          on an open line, and 0.69..0.89 on hand-calibrated
#                          points shifted 0.6 mm outward (2026-11-11) - all of
#                          those grooves were visible
#   removed ~ 2 (>= 1.3)   BURIED: the whole tube was inside the material, so
#                          what was cut is an invisible cavity under the surface.
#                          Measured 5.624 mm3 against a 2.816 mm3 prediction on a
#                          lofted bottle face (2026-11-11) while the reply said
#                          "a 0.4 mm deep groove ... HALF of it is inside" - every
#                          word of that was true only in the case that did not
#                          happen. This is worse than removing nothing, because
#                          the model changed and the surface looks untouched.
_ENGRAVE_BURIED_RATIO = 1.3
_ENGRAVE_FLOATING_RATIO = 0.5


def _answered_boxes(reply: str, clicks: int) -> str:
    """Say that CATIA put a message box up during the call, if it did.

    A modal box blocks the STA worker that runs every tool call, so one unanswered
    box ends the session - not the call, the session (2026-10-24: 2 h 14 min). The
    2026-11-11 report lost a run to ``选定的元素不可用于此操作`` the same way. So
    ``catia_surface_engrave`` answers them while it works and reports the count.

    It reports ONLY the count. The text of the box belongs to another process and
    is not read back, so this must never claim to know which warning appeared -
    "something was answered" and "the operation was fine" are different claims,
    and the caller is told to look at the tree before trusting the result.
    """
    if clicks < 0:
        return reply
    if clicks == 0:
        # A heartbeat, asked for by the 2026-11-11 report: with nothing printed,
        # a caller cannot tell "the watcher ran and found nothing" from "the
        # watcher was never armed", and this task lost two runs to modal boxes.
        return reply + " (dialogs answered: 0)"
    count = "1 message box" if clicks == 1 else f"{clicks} message boxes"
    # DEGRADED is a marker a caller can grep, asked for by the 2026-11-12 report:
    # "读不回来之后没有任何降级信号". The sentence stays, because a machine flag
    # with no instruction is no better than none - but the flag is what lets an
    # automated caller branch without parsing English.
    return reply + (
        f" DEGRADED(result unverified): CATIA raised {count} during this call and "
        "this tool answered it, because an unanswered box freezes the whole "
        "session, not just this call. WHAT IT SAID COULD NOT BE READ BACK - the "
        "text lives in a Win32 dialog owned by another process, and the only API "
        "that would return it (WM_GETTEXT across processes) is exactly what the "
        "box does not answer while it waits for a click. So this is not a report "
        "that the operation was clean. VERIFY before relying on the result above: "
        "catia_gsd_list_elements (or catia_list_features) for how many elements "
        "and which names this call should have added; if the count is short, "
        "re-send the call rather than assuming it half-worked."
    )


def _engrave_outcome(removed: float | None, expected: float | None,
                     depth: float) -> tuple[str, str, str]:
    """Judge a cut by what it removed, and say only what that supports.

    Returns ``(kind, verdict, tail)``: ``kind`` is one of ``ok``, ``buried``,
    ``floating`` or ``unknown``. ``verdict`` is a warning or note (empty when
    there is nothing to say) and ``tail`` is the sentence about the depth, which
    is TRUE ONLY in the ``ok`` band - it says the tube is half inside the
    material, and that is exactly what is false when the curve is buried.

    Pure, so the numbers can be tested without a CATIA session: the report that
    produced this (2026-11-11) paired 2.00 with the sentence "HALF of it is
    inside the material", and no test could have caught that while the judgement
    lived inline in a 400-line function.
    """
    if removed is None or not expected:
        return ("unknown", "",
                " The depth is the tube's radius only when the curve really lies "
                "on the surface; this call could not measure enough to say whether "
                "it did.")
    ratio = removed / expected
    if ratio > _ENGRAVE_BURIED_RATIO:
        return ("buried", (
            f" WARNING: THE CURVE IS BURIED IN THE MATERIAL. Removed/predicted "
            f"is {ratio:.2f}, so the WHOLE tube was inside the body: what this "
            "call cut is a CAVITY UNDER THE SURFACE, not a visible groove. The "
            "model HAS changed and the surface looks untouched. The depth is "
            "NOT the radius here. A tube centred on the surface loses half of "
            f"itself; this one lost all of it, so the curve sits at least one "
            f"radius ({depth:g} mm) below the surface it was meant to lie on. "
            f"Move the curve OUT along the local normal by at least {depth:g} "
            "mm - and expect to need more, because a curve computed from a "
            "formula is only as good as the surface that formula describes."),
            "")
    if ratio < _ENGRAVE_FLOATING_RATIO:
        return ("floating", (
            f" WARNING: THE CURVE IS FLOATING. Removed/predicted is {ratio:.2f}, "
            f"under the {_ENGRAVE_FLOATING_RATIO:g} a curve lying on the surface "
            "would give: it is above the material or only grazing it, so the "
            "groove is shallower than asked for or stops part-way along. "
            "Compare the swept length with the element the curve came from "
            "before relying on the depth."), "")
    note = ""
    if abs(ratio - 1.0) > 0.15:
        # A SHORTFALL HAS TWO CAUSES AND THIS CALL CANNOT PICK BETWEEN THEM.
        # The old sentence picked one ("the curve does not follow the surface"),
        # and the 2026-11-12 report hit the other: on a PLANE the curve cannot
        # leave the surface at all, so the 0.81 it measured was the letter A's
        # crossbar running into the slot its own two diagonals had already cut -
        # strokes of one glyph overlap. Naming both is what the measurement
        # supports; naming one is how a caller ends up chasing a projection that
        # was never wrong.
        note = (f" NOTE: removed/predicted is {ratio:.2f}. Two things produce a "
                "shortfall and this call cannot tell them apart: the curve may "
                "leave the surface somewhere along its length, OR part of the "
                "groove may fall where material was already gone - strokes of the "
                "same glyph crossing does exactly that, and a plane cannot make "
                "the first cause happen at all. If the curve was placed with "
                "catia_curve_on_surface and reported 0.0000 mm of movement, the "
                "second is the one to suspect; read the depth, not this ratio, as "
                "the result.")
    return ("ok", note, (
        " The tube is centred on the curve, which lies on the surface, so "
        "HALF of it is inside the material and the depth is the radius - "
        f"{depth:g} mm along the surface normal everywhere, which is what a "
        "planar pocket cannot do."))


def _deviation_verdict(rows: list[tuple[float, float | None]],
                       tolerance: float | None) -> tuple[tuple[float, float] | None, str]:
    """(worst sample, verdict) for a sampled deviation profile.

    Pure, because every sentence here is a claim about numbers - which sample is
    the worst, whether a tolerance was met, and whether a tolerance was given at
    all. The last one is the easiest to get wrong: "within tolerance" on a call
    that passed no tolerance is a verdict the caller never asked for.
    """
    readable = [(ratio, distance) for ratio, distance in rows
                if distance is not None]
    if not readable:
        return None, (" No sample could be measured, so this call says nothing "
                      "about how far the curve is from the target.")
    worst_ratio, worst = max(readable, key=lambda row: row[1])
    if tolerance is None:
        return (worst_ratio, worst), (
            " No tolerance was given, so this is reported and not judged: the "
            f"number to read is the MAXIMUM, {worst:.4f} mm at "
            f"t={worst_ratio:.3f}.")
    over = [(ratio, distance) for ratio, distance in readable
            if distance > tolerance]
    if not over:
        return (worst_ratio, worst), (
            f" Within the {tolerance:g} mm you allowed: the worst of the "
            f"{len(readable)} readable sample(s) is {worst:.4f} mm at "
            f"t={worst_ratio:.3f}.")
    listed = ", ".join(f"t={ratio:.3f} at {distance:.4f} mm"
                       for ratio, distance in over[:5])
    return (worst_ratio, worst), (
        f" WARNING: {len(over)} of {len(readable)} sample(s) exceed the "
        f"{tolerance:g} mm you allowed, worst {worst:.4f} mm at "
        f"t={worst_ratio:.3f} ({listed}"
        + (f", and {len(over) - 5} more" if len(over) > 5 else "") + ").")


def _probe_points(raw: Any) -> list[list[float]]:
    """Validate the probe station list BEFORE anything is built.

    Same rule as 0.3.127: a rejected argument must not need CATIA to be reachable,
    let alone leave six probe points in the tree. The ceiling on the count is a
    cost, not a style choice - each probe is a real element CATIA builds, updates
    and measures.
    """
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ArgumentRejected(
            f"'points' must be a non-empty list of [x, y, z] stations; got "
            f"{type(raw).__name__}. Nothing was read.", code="BAD_ARGUMENT",
            stage="validate")
    if len(raw) > 200:
        raise ArgumentOutOfRange(
            f"{len(raw)} probe points is over the 200 ceiling. Each one is a point "
            "CATIA builds, updates and measures, so 200 is already the slow end of "
            "this call; split the stations into two calls. Nothing was read.",
            code="TOO_MANY_PROBES", stage="validate")
    points: list[list[float]] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            raise ArgumentRejected(
                f"probe {index} is {item!r}; every station is [x, y, z]. Nothing "
                "was read.", code="BAD_ARGUMENT", stage="validate")
        try:
            points.append([float(value) for value in item])
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"probe {index} holds a non-number: {item!r}. Nothing was read.",
                code="BAD_ARGUMENT", stage="validate")
    return points


def _probe_direction(raw: Any) -> list[float] | None:
    """Validate the optional axis. A zero vector is refused, not normalised."""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise ArgumentRejected(
            f"'direction' must be [dx, dy, dz]; got {raw!r}. Omitting it means "
            "'nearest point', which is a different answer, so a malformed one is "
            "refused rather than ignored. Nothing was read.",
            code="BAD_ARGUMENT", stage="validate")
    try:
        vector = [float(value) for value in raw]
    except (TypeError, ValueError):
        raise ArgumentRejected(
            f"'direction' holds a non-number: {raw!r}. Nothing was read.",
            code="BAD_ARGUMENT", stage="validate")
    if max(abs(value) for value in vector) < 1e-12:
        raise ArgumentRejected(
            "'direction' is the zero vector, so there is no line to meet the "
            "surface along. Nothing was read.", code="BAD_ARGUMENT",
            stage="validate")
    return vector




