"""Generative Shape Design (GSD) tools for CATIA V5.

Wireframe and surface creation via Part.HybridShapeFactory:
points, lines, planes, 3D splines, circles, projections, intersections,
multi-sections surface (loft), sweep, extrude, revolve, fill, blend, offset,
join, split, trim, symmetry — plus ThickSurface/CloseSurface to turn
surfaces back into Part Design solids.

All GSD features live in a Geometrical Set (HybridBody). Elements are
addressed by their tree name; most creation tools accept an optional
'name' to rename the result so later tools can reference it.
All dimensions are in millimeters, angles in degrees.
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any

from catia_mcp import dialogs, fidelity
from catia_mcp.connection import CATIAConnection
from catia_mcp.sketch_frames import ORIGIN_AXIS, plane_angle_frame, point_world
from catia_mcp.results import (ArgumentOutOfRange, ArgumentRejected,
                               CodedError, PreconditionRejected,
                               operation_result)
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




class GSDTools:
    """Tools for Generative Shape Design (wireframe & surface) in CATIA V5."""

    DEFAULT_GEOSET = "GSD_Set"

    #: Tools of this class that carry a semantic check catia_run_plan can pre-run
    #: (see planner's _semantic_problems). A station table is the one part of a
    #: variable sweep that cannot be inspected afterwards, so a bad one must be
    #: refused BEFORE the plan builds twenty helpers - not at the station it
    #: happens to reach.
    PRE_CHECKS = {"catia_solid_sweep_variable": "_precheck_sweep"}

    def _precheck_sweep(self, args: dict[str, Any]) -> None:
        """Refuse a station table the sweep itself would refuse.

        Calls the same pure function the tool calls, so the reading of
        ``[r, ...]`` / ``[[t, r], ...]`` / ``[[t, rx, ry], ...]`` cannot diverge
        between the dry run and the build. A missing or non-list ``sections`` is
        left to the schema, which already names it.
        """
        sections = args.get("sections")
        if not isinstance(sections, (list, tuple)):
            return
        self._sweep_stations(sections)
        axis = args.get("major_axis")
        if axis is None:
            return
        if not isinstance(axis, (list, tuple)) or len(axis) != 3:
            raise ArgumentRejected(
                "'major_axis' must be [x, y, z] - a direction in mm, not a "
                "point. Nothing was created.", code="BAD_MAJOR_AXIS",
                stage="validate")
        try:
            values = [float(value) for value in axis]
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"'major_axis' is not numeric: {axis!r}. Nothing was created.",
                code="BAD_MAJOR_AXIS", stage="validate") from error
        if math.sqrt(sum(value * value for value in values)) < 1e-9:
            raise ArgumentRejected(
                "'major_axis' is the zero vector, which has no direction. "
                "Nothing was created.", code="BAD_MAJOR_AXIS", stage="validate")

    # Below this a fill is not a face, it is the degenerate result of boundaries
    # that do not close a region (measured 2026-11-09: an open 25.0000 mm line
    # came back as a face with no area at all, while a real closed loop measured
    # 314.1593 mm2). 0.001 mm2 is 30 micrometres square - below anything a caller
    # can mean, above the noise of a legitimate tiny patch.
    _FILL_MIN_AREA_MM2 = 0.001

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_geoset_name: str | None = None
        # Which document the remembered geoset belongs to. CATIA reuses the
        # auto-name 几何图形集.1 / Part1 in every new part, so a name alone
        # cannot tell a fresh document from the one that is gone.
        self._active_geoset_doc: str | None = None
        # How many point features the CURRENT call turned coordinates into.
        # Every one of them is a real tree element, which is the whole reason a
        # 90-point spline leaves 91 elements behind; the count goes into the
        # reply so the caller can see the cost instead of discovering it when
        # catia_gsd_list_elements prints 666 names (reported 2026-11-03).
        self._coordinate_points = 0
        # The names of those points, so the feature built from them can be
        # deleted together with them (catia_delete_feature cascade=true).
        self._coordinate_point_names: list[str] = []
        # The tool name of the current execute() call, so the shared
        # success-envelope helper answers with the actual tool name.
        self._current_tool: str | None = None

    # ────────────────────────────────────────────────────────────
    # Tool definitions
    # ────────────────────────────────────────────────────────────

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_gsd_create_geoset",
                "description": (
                    "Create a new Geometrical Set (HybridBody) in the active Part and "
                    "make it the active target for subsequent GSD elements. Pass "
                    "'parent' to create it INSIDE another set: without that, a set "
                    "created while another was active still landed at the root, so "
                    "no caller could build the nested tree that "
                    "catia_set_visibility descends into (reported 2026-11-08)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name for the new geometrical set",
                            "default": "GSD_Set",
                        },
                        "parent": {
                            "type": "string",
                            "description": (
                                "Name of an existing geometrical set to create "
                                "this one inside. Omit for the root of the part."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_gsd_set_active_geoset",
                "description": (
                    "Select which Geometrical Set receives subsequently created GSD elements."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name of an existing geometrical set",
                        },
                    },
                    "required": ["name"],
                },
            },
            {
                "name": "catia_gsd_list_elements",
                "description": (
                    "List all geometrical sets with their wireframe/surface elements and "
                    "sketches, plus sketches in solid bodies. Use this to find element "
                    "names for other GSD tools."
                ),
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "catia_gsd_point",
                "description": "Create a 3D point at (x, y, z). Coordinates in mm.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "number", "description": "X coordinate (mm)"},
                        "y": {"type": "number", "description": "Y coordinate (mm)"},
                        "z": {"type": "number", "description": "Z coordinate (mm)"},
                        "name": {"type": "string", "description": "Optional name for the point"},
                    },
                    "required": ["x", "y", "z"],
                },
            },
            {
                "name": "catia_gsd_line",
                "description": (
                    "Create a 3D line between two points. Each point is an existing "
                    "element name or [x, y, z] coordinates."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "point1": POINT_OR_NAME,
                        "point2": POINT_OR_NAME,
                        "name": {"type": "string", "description": "Optional name for the line"},
                    },
                    "required": ["point1", "point2"],
                },
            },
            {
                "name": "catia_gsd_plane_offset",
                "description": (
                    "Create a plane offset from a reference plane. Reference is 'xy', 'yz', "
                    "'zx', or the name of an existing plane element."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "base_plane": {
                            "type": "string",
                            "description": "Reference plane: 'xy', 'yz', 'zx', or element name",
                        },
                        "support": {
                            "type": "string",
                            "description": "Alias for base_plane",
                        },
                        "plane": {
                            "type": "string",
                            "description": "Alias for base_plane",
                        },
                        "offset": {"type": "number", "description": "Offset distance (mm)"},
                        "reverse": {
                            "type": "boolean",
                            "description": "Offset in the opposite direction",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the plane"},
                    },
                    # base_plane left out of required so its aliases can stand in.
                    "required": ["offset"],
                },
            },
            {
                "name": "catia_gsd_plane_3points",
                "description": "Create a plane through three points (element names or [x,y,z]).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "point1": POINT_OR_NAME,
                        "point2": POINT_OR_NAME,
                        "point3": POINT_OR_NAME,
                        "name": {"type": "string", "description": "Optional name for the plane"},
                    },
                    "required": ["point1", "point2", "point3"],
                },
            },
            {
                "name": "catia_gsd_plane_normal_to_curve",
                "description": (
                    "Create a datum plane NORMAL to a curve, with its origin ON that "
                    "curve at a given fraction of its length - the tutorial's "
                    "'Normal to Curve + Set Origin on Curve'. 'position' is 0..1 "
                    "(0 start, 1 end, 0.5 middle) and it IS a fraction: measured on "
                    "B30 2026-11-08, a point at 0.5 on a 100 mm line put the plane "
                    "0.000 mm from a datum point at z=50. The reply states the "
                    "curve's measured length and the distance along it, because the "
                    "point's own coordinates cannot be read back on this build. Both "
                    "halves are real type-library members (AddNewPlaneNormal(iCurve, "
                    "iPt) and AddNewPointOnCurveFromPercent(iCrv, iLong, "
                    "iOrientation) - note the THREE arguments, a two-argument call "
                    "answers 'invalid number of arguments'), and the plane this "
                    "produces is a TREE ELEMENT: unlike the frame sketch that used "
                    "to be the only way, later features can reference it."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curve": {
                            "type": "string",
                            "description": "Name of the curve (line, spline, circle, edge) the plane is normal to",
                        },
                        "position": {
                            "type": "number",
                            "description": "Fraction of the curve's length for the plane's origin (0..1, default 0.5)",
                            "default": 0.5,
                        },
                        "name": {"type": "string", "description": "Optional name for the plane"},
                    },
                    "required": ["curve"],
                },
            },
            {
                "name": "catia_gsd_plane_angle",
                "description": (
                    "Create a datum plane rotated a given angle about an axis - "
                    "the tutorial's Step 3 ('以轴线为参考，新建 36.00° 的基准面'), "
                    "and the general way to take one 1/N sector of a revolved "
                    "part. 'plane' is 'xy'/'yz'/'zx' or the name of any planar "
                    "element in the tree; 'axis' is 'x'/'y'/'z' (a line on the "
                    "origin axis is built for you) or the name of a line. The "
                    "result is a TREE ELEMENT: visible, named, editable and "
                    "referenceable - which is what the frame-sketch workaround "
                    "could never be. "
                    "TWO MEASURED RULES. (1) THE AXIS HAS TO LIE IN THE "
                    "REFERENCE PLANE. Rotating a plane about its own normal "
                    "leaves it where it was, and CATIA answers with a generic "
                    "E_FAIL that looks like a bad argument - measured on B30 "
                    "2026-11-09, eight argument shapes were refused before the "
                    "geometry was blamed: plane='xy' with axis='z' can never "
                    "work, plane='yz' with axis='z' does. (2) The angle is in "
                    "DEGREES: 72 put the plane 0.0000 mm from a point at 72 "
                    "degrees, while 1.2566 (the same angle in radians) was read "
                    "as 1.2566 degrees."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "plane": {
                            "type": "string",
                            "description": "Reference plane: 'xy', 'yz', 'zx', or "
                                           "the name of a planar element in the tree",
                        },
                        "axis": {
                            "type": "string",
                            "description": "Rotation axis: 'x', 'y', 'z', or the "
                                           "name of a line element. It must lie in "
                                           "the reference plane",
                        },
                        "angle": {
                            "type": "number",
                            "description": "Rotation angle in DEGREES (72 for a "
                                           "five-fold sector)",
                        },
                        "orientation": {
                            "type": "integer",
                            "description": "Passed to AddNewPlaneAngle unchanged "
                                           "(default 0). Measured: 0, 1 and -1 all "
                                           "gave the same plane on a YZ/Z case, so "
                                           "this is not interpreted here",
                            "default": 0,
                        },
                        "name": {"type": "string",
                                 "description": "Optional name for the plane"},
                    },
                    "required": ["plane", "axis", "angle"],
                },
            },
            {
                "name": "catia_gsd_spline",
                "description": (
                    "Create a 3D spline through a list of points. Each point is an "
                    "existing element name or [x, y, z] coordinates in mm. "
                    "Pass 'element' instead of 'points' to take the corners of a "
                    "sketch THIS SERVER drew in this session: useful when the "
                    "sketch holds a polygon (catia_sketch_rectangle, or a chain of "
                    "catia_sketch_line calls), because a loft section is ONE curve "
                    "and a polygon outline is four - the spline turns it into a "
                    "curve that can be lofted. The corners come back in loop order "
                    "and in global XYZ, converted through the plane the sketch was "
                    "created on (xy/yz/zx; a sketch on a face has no readable "
                    "frame and is refused rather than guessed). It also saves "
                    "transcribing coordinates: they were typed once, when the "
                    "polygon was drawn. "
                    "WHAT YOU GET IS A SPLINE, NOT THE POLYGON: the curve "
                    "interpolates, so it bulges outward between the corners and "
                    "bulges most across the short side - a closed spline through "
                    "the corners of a 20 x 12 rectangle measured 24.04 x 21.46 on "
                    "B30 2026-10-25 (+20 % / +79 %). If the sections are a "
                    "specification with tolerances, that bulge is a shape change, "
                    "not a conversion; check the envelope after using this, or "
                    "cancel it: scale the points toward their centroid by "
                    "k = sqrt(target area / measured area) and rebuild once - "
                    "measured on a nine-section blade, k=0.76 landed within 2 %. "
                    "SHORTER ROUTE on the sketch side: catia_sketch_spline("
                    "closed=true) draws the same interpolating curve INSIDE the "
                    "sketch, so the sketch is already one curve and can be a loft "
                    "section directly - measured on B30 2026-10-25, such a sketch "
                    "lofts and closes into a solid. Use this 3D spline when the "
                    "curve has to live in GSD (blend, trim, offset); use the sketch "
                    "spline when it just has to be loftable. "
                    "NARROW FEATURE: DO NOT PUT A PLATEAU AND A NARROW TRANSITION "
                    "BAND SIDE BY SIDE IN ONE CLOSED SECTION. A section that is "
                    "flat over an arc and then transitions over a much shorter arc "
                    "cannot be sampled: at 4 degrees per point a 0.6 degree band "
                    "falls between two samples and the section jumps (13 mm on a "
                    "16 mm claw), and tightening the sampling to catch it drives "
                    "the spacing below 0.1 mm. The way through is one continuous "
                    "function whose SHAPE is changed instead of its piecewise "
                    "structure: z = z_valley + (z_foot - z_valley) * "
                    "smoothstep((psi/11)**n), which puts plateau and transition on "
                    "the same curve, and n = ln(0.5)/ln(W_half/11) sets the "
                    "half-height width W_half directly. Reported from a five-petal "
                    "bottle base on B32 SP6 2026-11-03: with that mapping a "
                    "8.50 mm valley width, a 50 degree claw width and a 0.3 mm wall "
                    "offset all held in one 12-step plan at a uniform 4 degree "
                    "sampling, where the plateau+band version had twice failed to "
                    "thicken. Reported, not measured here - the arithmetic is the "
                    "caller's, but the sampling argument is worth reading before "
                    "declaring a shape impossible."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "points": {
                            "type": "array",
                            "items": POINT_OR_NAME,
                            "minItems": 2,
                            "description": "Points the spline passes through, in order",
                        },
                        "element": {
                            "type": "string",
                            "description": (
                                "Sketch name (e.g. '草图.1') whose drawn outline "
                                "becomes the point list, in loop order. Only "
                                "sketches this server drew in this session, on a "
                                "datum plane. Mutually exclusive with 'points'."
                            ),
                        },
                        "closed": {
                            "type": "boolean",
                            "description": "Close the spline into a loop",
                            "default": False,
                        },
                        "create_points": {
                            "type": "boolean",
                            "description": (
                                "Put the coordinate points in the tree as Point "
                                "features. Default false: the points are still "
                                "created, still referenced by the spline and still "
                                "saved with the part (measured 2026-11-03: save + "
                                "reopen keeps the curve at its exact length), they "
                                "are just not listed - which keeps a hundred-point "
                                "ring at one tree element instead of a hundred and "
                                "one. Set true only when you want to select, "
                                "measure or move the individual points."
                            ),
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the spline"},
                        "deviation": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "With 'element' AND closed=true: measure how far "
                                "the spline strayed from the outline's own sides "
                                "and report deviation_mm. The probes are the "
                                "midpoints of the outline's sides - where an "
                                "interpolating curve bulges - plus three corners, "
                                "which must read 0.0000 mm; when they do not, the "
                                "reply says the reading is NOT calibrated instead "
                                "of quoting it. Measured on B30 2026-11-15 on a "
                                "100 x 40 rectangle: a corner reads 0.0000 mm and "
                                "a side midpoint 25.6325 mm. Costs one point "
                                "element per probe (24 by default) and they are "
                                "deleted again. A 2D sketch spline through the "
                                "same corners reads 33.1387 mm at that same "
                                "midpoint - the two interpolants differ, so this "
                                "number describes THIS curve only."
                            ),
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "catia_gsd_splines",
                "description": (
                    "Several 3D splines in ONE call - the section chain of a loft, or "
                    "any set of curves that is produced by the same loop. Asked for by "
                    "the 0.3.120 acceptance report (P2-3): a 17-section handle dome "
                    "cost 17 calls and 380 hand-fed coordinates, and a 13-section "
                    "bend the same, with the 429 rate limit waiting in between. "
                    "Everything each spline gets is the same as catia_gsd_spline - "
                    "points as [x, y, z] or element names, closed, create_points, "
                    "name - so the two calls do not drift apart: this one loops over "
                    "that one. "
                    "WHAT IT DOES NOT HIDE: a closed ring that repeats its first "
                    "point has that repeat dropped (a closed spline already joins "
                    "back to its start, and keeping the repeat makes CATIA refuse the "
                    "whole curve), and the reply counts how many entries that "
                    "happened to, so a 21-point ring that becomes 20 is stated and "
                    "not discovered later in a volume. "
                    "PARTIAL FAILURE IS NOT A SUCCESS: if entry 12 of 17 is refused, "
                    "the reply is an error carrying the 11 that DO exist (checked by "
                    "name in the tree after the update) and the entry that failed - "
                    "nothing is rolled back, because deleting a coordinate spline "
                    "leaves its points behind (measured on B30 2026-11-03: six "
                    "points stayed after the spline went), so a rollback would leave "
                    "more clutter than it removes. Build the rest, or delete the "
                    "named ones with catia_delete_feature. "
                    "THE BULGE WARNING OF catia_gsd_spline APPLIES TO EVERY ENTRY: "
                    "the curve interpolates and bulges between points (+20 % / +79 % "
                    "measured on a 20 x 12 rectangle's corners), so a chain of "
                    "sections made this way is an approximation of the polygon it "
                    "came from. "
                    "PASS A FILE INSTEAD OF A LIST: source_file= reads the same "
                    "entries from a JSON or CSV file, so coordinates that already "
                    "live in a file do not have to be pasted into a tool call and "
                    "retyped into the next one."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "entries": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "points": {
                                        "type": "array",
                                        "items": POINT_OR_NAME,
                                        "minItems": 2,
                                    },
                                    "element": {"type": "string"},
                                    "closed": {"type": "boolean"},
                                    "create_points": {"type": "boolean"},
                                    "name": {"type": "string"},
                                },
                                "additionalProperties": False,
                            },
                            "description": (
                                "One object per spline: {name?, points?|element?, "
                                "closed?, create_points?}. Same meaning as the "
                                "arguments of catia_gsd_spline; unknown keys are "
                                "refused rather than ignored, so a typo in 'closed' "
                                "cannot silently produce an open section."
                            ),
                        },
                        "source_file": {
                            "type": "string",
                            "description": (
                                "Read the entries from a file instead of passing "
                                "them inline - the 2026-11-13 report (P1-4) had to "
                                "paste 380 coordinates into one call, then 1 440 "
                                "more for a 15-section flare body. JSON is either "
                                "{'entries': [...]} or the list itself (a bare list "
                                "of points is wrapped as one entry); CSV is one "
                                "point per row, 'x,y,z' or 'name,x,y,z', a blank "
                                "line or a '#' comment ending a section, and a run "
                                "of rows sharing a name is one section. A section "
                                "is CLOSED when its last point repeats its first or "
                                "when the file has a '# closed' line ('# closed: "
                                "false' turns that off) - CSV has no boolean "
                                "column, and a ring read as an open spline lofts "
                                "to nothing. Files are "
                                "read as UTF-8 (a BOM is ignored), capped at 8 MB, "
                                "and must end in .json/.csv/.txt. Entries from a "
                                "file are validated by exactly the same rules as "
                                "inline ones. Mutually exclusive with 'entries'."
                            ),
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "catia_gsd_circle",
                "description": (
                    "Create a full 3D circle from a center point, a support plane, and a "
                    "radius. Useful as a section for multi-sections surfaces."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "center": POINT_OR_NAME,
                        "support_plane": {
                            "type": "string",
                            "description": "Support plane: 'xy', 'yz', 'zx', or element name",
                        },
                        # The same idea under the names the sibling tools use.
                        # Declared here because a client validates against this
                        # schema BEFORE the server can normalise anything, so an
                        # alias the schema does not list is unreachable no matter
                        # what execute() accepts (reported 2026-11-04 - the
                        # CHANGELOG claimed "all three answer to all three" while
                        # the schema refused two of them).
                        "support": {
                            "type": "string",
                            "description": "Alias for support_plane",
                        },
                        "plane": {
                            "type": "string",
                            "description": "Alias for support_plane",
                        },
                        "radius": {"type": "number", "description": "Radius (mm)"},
                        "name": {"type": "string", "description": "Optional name for the circle"},
                    },
                    # support_plane is NOT required here for the sole reason that
                    # aliases have to be able to stand in for it; the server
                    # rejects the call when none of the three is given. Message is
                    # from _MISSING_KEYS below.
                    "required": ["center", "radius"],
                },
            },
            {
                "name": "catia_gsd_project",
                "description": (
                    "Project a curve or point onto a support surface or plane, and "
                    "MEASURE WHAT LANDED. A projection runs along the support's own "
                    "normal, so on a curved support part of the element can miss it "
                    "entirely: measured on B30 2026-11-10, a 63.947 mm glyph "
                    "outline onto a lofted bottle face produced a 4.000 mm curve - "
                    "6.3 %, one segment - and the reply said only 'created'. "
                    "catia_measure_distance then answered 0.0000 mm, because that "
                    "is a MINIMUM: the fragment touches, so the number looks "
                    "perfect. The reply now starts with WARNING and carries the "
                    "projected length against the source's, so a fragment cannot be "
                    "mistaken for the whole element. That matters downstream: "
                    "catia_surface_engrave sweeps a tube along THIS curve, and a "
                    "4 mm tube removes nothing (measured the same day)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {
                            "type": "string",
                            "description": "Name of the element to project",
                        },
                        "support": {
                            "type": "string",
                            "description": "Projection support: 'xy', 'yz', 'zx', or element name",
                        },
                        "support_plane": {
                            "type": "string",
                            "description": "Alias for support",
                        },
                        "plane": {
                            "type": "string",
                            "description": "Alias for support",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    # 'support' left out of required so its aliases can stand in;
                    # the server rejects a call that gives none of the three.
                    "required": ["element"],
                },
            },
            {
                "name": "catia_gsd_extract",
                "description": (
                    "Extract a curve or surface from existing geometry into the active "
                    "geometrical set. Needed whenever a downstream feature demands a "
                    "wire/surface but you only have a sketch or a solid's topology: "
                    "catia_gsd_fill's boundaries, and loft sections that came from a "
                    "multi-entity outline, both fail on a raw sketch reference and work "
                    "on the Extract."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {
                            "type": "string",
                            "description": (
                                "Element to extract: a tree name, or 'Edge.N' / 'Face.N' "
                                "taken from the active body (see catia_list_edges)"
                            ),
                        },
                        "propagation": {
                            "type": "integer",
                            "enum": [1, 2, 3, 4],
                            "default": 1,
                            "description": (
                                "1 = none (this element only), 2 = point, 3 = tangent "
                                "continuity, 4 = curvature continuity"
                            ),
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element"],
                },
            },
            {
                "name": "catia_gsd_heal",
                "description": (
                    "STITCH separate surfaces into one: closes the gaps between "
                    "them up to 'merging_distance', and that is all it does. "
                    "MEASURED on B30 2026-11-03 with every state isolated in its "
                    "own STL - two lofts whose sections sit 0.05 mm apart start "
                    "with 48 open edges at the seam; healing them at Continuity 1 "
                    "with merging_distance 0.5 turns those into 24 interior edges "
                    "and 0 open ones (the same 112 triangles, same extent), while "
                    "merging_distance 0.001 leaves all 48 open. So the distance "
                    "has to exceed the gap. "
                    "WHAT IT DOES NOT DO: it does not change CONTINUITY. Two lofts "
                    "sharing a section exactly - one geometry, two "
                    "parametrisations, 0.52 deg across the seam - came out "
                    "identical at Continuity 1 and 2: same 112 triangles, same 24 "
                    "interior edges, same 0.52 deg. And an honest G0 fold stays: "
                    "two walls at 90 deg read 90.0 before and after, 4 triangles "
                    "either way. If a seam is already joined and you want it "
                    "smooth, the surfaces have to be rebuilt tangent "
                    "(catia_gsd_blend, or sections that meet properly) - there is "
                    "no smoothing operator in this automation. "
                    "WHY THAT IS WORTH SAYING TWICE: HybridShapeHealing exposes "
                    "AddBodyToHeal, SetMergingDistance, SetTangencyAngle and more, "
                    "and with NO body registered it is a pass-through that reports "
                    "success. 0.3.51 concluded 'healing does nothing' from exactly "
                    "that pass-through; this tool registers every element you name."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "elements": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "description": (
                                "Surfaces (or curves) to stitch, by tree name. "
                                "Two or more for a seam; one is accepted and "
                                "heals that element's own gaps."),
                        },
                        "continuity": {
                            "type": "integer",
                            "enum": [0, 1, 2],
                            "default": 1,
                            "description": (
                                "0 = threshold (no curvature change), 1 = tangent, "
                                "2 = curvature. Measured: the value changes nothing "
                                "about an already closed seam, so 1 is the honest "
                                "default."),
                        },
                        "merging_distance": {
                            "type": "number",
                            "default": 0.1,
                            "description": (
                                "Gaps up to this size are closed, in mm. Measured: "
                                "0.001 left a 0.05 mm gap open, 0.5 closed it. Read "
                                "the gap with catia_measure_distance first; too "
                                "large a value merges things you meant to keep "
                                "apart."),
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["elements"],
                },
            },
            {
                "name": "catia_gsd_fillet_surface",
                "description": (
                    "Round the edge where TWO SURFACES meet: a rolling-ball fillet "
                    "of the given radius, as a GSD surface. "
                    "MEASURED on B30 2026-11-03, and the reason this tool exists: "
                    "AddNewFilletBiTangent(el1, el2, r, o1, o2, trim, relim) "
                    "updates for exactly ONE of the four orientation pairs on a "
                    "straight corner, (-1, +1), and what it builds is a real "
                    "fillet - on 60/90/120 deg wedges every mesh vertex sat at "
                    "exactly r from the rolling-ball axis (min = max = r, area "
                    "314.159 mm2 for r=5 on a 40 mm 90 deg edge, i.e. "
                    "(pi - theta) * r * L to 0.001 %), and the same held for a "
                    "floor-and-wall corner built in a different direction - so "
                    "(-1,+1) is a property of the call, not of the build order. "
                    "This tool tries all four and keeps what CATIA accepts, but "
                    "ONLY when exactly one survives. None surviving means the two "
                    "surfaces do not form a corner (measured: two disjoint "
                    "parallel cylinders, 0 of 9 combinations, which is the "
                    "arrangement 0.3.53 mistook for a verdict). MORE THAN ONE "
                    "surviving means the pair is not a plain corner: a disc with a "
                    "cylinder standing on it built both (+1,+1) and (+1,-1), "
                    "573.4 and 391.3 mm2, two different surfaces - and then this "
                    "tool refuses rather than picking one for the caller. "
                    "Trim is fixed at 0 on purpose: trim=1 also trims the SUPPORT "
                    "surfaces, so the result covers the walls as well (measured: "
                    "the same 90 deg case jumped from 314.159 to 4714.159 mm2). "
                    "Round a SOLID edge with catia_fillet when the wall is thick "
                    "enough for the radius; catia_gsd_blend joins two curves, it "
                    "does not round an edge."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface1": {
                            "type": "string",
                            "description": "First surface, by tree name",
                        },
                        "surface2": {
                            "type": "string",
                            "description": (
                                "Second surface, by tree name. It has to share an "
                                "edge with the first: two surfaces that meet at a "
                                "corner, not two that merely exist."),
                        },
                        "radius": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                            "description": "Fillet radius in mm",
                        },
                        "name": {"type": "string", "description": "Optional name"},
                    },
                    "required": ["surface1", "surface2", "radius"],
                },
            },
            {
                "name": "catia_gsd_spine",
                "description": (
                    "Create a SPINE: the curve normal to a series of section "
                    "curves - reference geometry for carrying sweep sections "
                    "along. Feed the result to catia_gsd_sweep as its 'guide'. "
                    "CORRECTION to what 0.3.53 wrote: 'the typelib names no way to "
                    "give it sections' was wrong. HybridShapeSpine declares 40 "
                    "members, among them AddSection(iSection), AddGuide(iGuide), "
                    "GetNumberOfSections(), GetSection and ModifySectionCurve; the "
                    "0.3.53 probe listed dir(spine) filtered for 'Add' and found "
                    "nothing, which for a late-bound COM object proves nothing at "
                    "all. "
                    "MEASURED on B30 2026-11-03: AddSection takes a circle, "
                    "GetNumberOfSections counts it, and UpdateObject SUCCEEDS - "
                    "the failure 0.3.53 measured was on an EMPTY spine, which is a "
                    "different statement. One section is not enough (update "
                    "fails). And it is a spine, not a line through the centres: "
                    "three parallel rings 40 mm apart gave 40.0000 mm along their "
                    "common axis and stayed there when a centre was offset 30 mm "
                    "sideways, because a spine follows the sections' NORMALS; a "
                    "second ring tilted 45 deg turned it into a 37.9224 mm curve "
                    "that leaves that axis by 7.05 mm at z=10. "
                    "Guides are accepted too (AddGuide moved the guide count to 1 "
                    "and the update stayed clean)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sections": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": (
                                "Section curves by tree name, at least two. Their "
                                "orientation decides the spine's direction, so "
                                "tilted sections make it curve."),
                        },
                        "guides": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional guide curves",
                        },
                        "name": {"type": "string", "description": "Optional name"},
                    },
                    "required": ["sections"],
                },
            },
            {
                "name": "catia_gsd_boundary",
                "description": (
                    "Extract the BOUNDARY CURVE of a surface into the active "
                    "geometrical set. This is how a patch is rebuilt from its own "
                    "border: take the boundary, delete the face, loft again over the "
                    "same outline - the workflow a C0 seam between two joined "
                    "patches needs, and the one catia_gsd_extract cannot do (an "
                    "extract of a face gives a surface, not a wire). "
                    "MEASURED on B30 2026-11-03: AddNewBoundaryOfSurface takes ONE "
                    "argument and updates; on the 30 mm extrusion of a r=10 circle "
                    "the result measured 125.664 mm, exactly the two circles. A "
                    "closed surface gives one curve carrying both loops, so the "
                    "length is the sum of the borders - that is not a defect. "
                    "TAKING ONE LOOP (0.3.85): pass 'edge' and the reply is that "
                    "loop alone - AddNewBoundary(edge, support, propagation) has "
                    "the selector AddNewBoundaryOfSurface lacks (three arguments "
                    "against one). Measured on a cone: propagation 0 -> 188.496 mm "
                    "(both loops), 1 -> 62.832 mm (the r=10 loop) or 125.664 mm "
                    "(the r=20 loop) depending on which edge is named, 2 -> the "
                    "same as 1 on a smooth border. This is a SINGLE-FEATURE tool: "
                    "on a JOIN result (an array) all 30 border edges of a "
                    "five-patch base refused at update, while the whole-border "
                    "call on that same surface worked. "
                    "NOT the same tool as catia_gsd_extract (which copies the "
                    "element you name, keeping its type). "
                    "This does NOT smooth a seam: CATIA V5 automation exposes no "
                    "Match and AddNewHealing leaves a 90-degree fold at 90 degrees "
                    "(measured), so a G0 seam stays G0 unless the surfaces are "
                    "rebuilt tangent."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {
                            "type": "string",
                            "description": (
                                "Surface whose border you want: a tree name, or "
                                "'Face.N' from the active body"),
                        },
                        "edge": {
                            "type": "integer",
                            "minimum": 1,
                            "description": (
                                "Take ONE loop of the border instead of all of "
                                "them: the number of the surface-border edge, "
                                "counted within 'surface'. Without it the reply is "
                                "one curve carrying every loop (fill that and you "
                                "rebuild every loop as a separate face). Measured "
                                "on a cone (B30 2026-11-09): edge 1 -> 62.832 mm "
                                "(r=10 loop), edge 2 -> 125.664 mm (r=20 loop); "
                                "the fills were 314.159 and 1256.637 mm2, against "
                                "1570.796 for both loops at once (the two discs "
                                "ADDED, not the lateral area). "
                                "ON AN ARRAY RESULT THIS REFUSES: all 30 border "
                                "edges of a five-patch join failed at "
                                "UpdateObject while the whole-border call on the "
                                "same surface worked. Take the loop from the "
                                "source piece before the join, or let "
                                "catia_gsd_circ_pattern cap the centre."
                            ),
                        },
                        "propagation": {
                            "type": "integer",
                            "enum": [0, 1, 2],
                            "default": 1,
                            "description": (
                                "Only used with 'edge'. 0 returns the whole border "
                                "(all loops, same as omitting 'edge'), 1 the loop "
                                "the chosen edge belongs to, 2 the tangent chain "
                                "from it. 1 and 2 gave identical results on a "
                                "smooth border (measured); they differ where the "
                                "border has corners."
                            ),
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["surface"],
                },
            },
            {
                "name": "catia_gsd_intersection",
                "description": "Create the intersection of two elements (e.g. surface ∩ plane).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element1": {"type": "string", "description": "First element name"},
                        "element2": {
                            "type": "string",
                            "description": "Second element: 'xy', 'yz', 'zx', or element name",
                        },
                        "cutter": {
                            "type": "string",
                            "description": "Alias for element2 (the name catia_gsd_split uses)",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    # element2 left out of required so 'cutter' can stand in - and
                    # so a caller who writes it does not get a KeyError that reads
                    # as "the surfaces do not intersect".
                    "required": ["element1"],
                },
            },
            {
                "name": "catia_gsd_multi_section_surface",
                "description": (
                    "Create a Multi-sections Surface (loft) through 2+ section curves "
                    "(sketches, circles, splines...), optionally following guide curves. "
                    "Sections should be listed in order along the lofting direction. A "
                    "section may also be a solid's own topology - 'Edge.3' takes it "
                    "straight from the finished body (see catia_list_edges), which is "
                    "how you loft from an existing end-face edge without redrawing it. "
                    "Set 'ruled' for a STRAIGHT-SIDED loft: it is built as one blend "
                    "per section pair, joined, which reproduces a 'loft with no end "
                    "tangency' (measured on B30: 73304.7 mm3 vs 73303.8 analytic for "
                    "r=10/20/10, against 90059.0 for the smooth loft). The default "
                    "smooth loft interpolates THROUGH the sections and bulges between "
                    "them, so a spec whose ends are straight cannot be met that way. "
                    "Note on tangency: the API does have an end condition - "
                    "SetStartSectionTangent / SetEndSectionTangent, one support "
                    "surface each - so 'keep the loft tangent to the boss it grows "
                    "out of' is possible: pass the surface as start_tangent / "
                    "end_tangent. Measured on B30 2026-10-24: a cylindrical surface "
                    "through the first section attached as start_tangent updates and "
                    "changes the area by -4.9 % (10701.639 -> 10174.914 mm2 on "
                    "r=10/20/10), while the same surface attached to the far end "
                    "fails to update - the support has to touch that section. What "
                    "does NOT exist: a tangent factor, a curvature factor, or a "
                    "MaintainTangency switch (every *TangentFactor / MaintainTangency "
                    "name is absent from the object; HybridShapeLoft exposes 78 "
                    "members on B30, read from its type information 2026-11-10). "
                    "TUTORIAL PARAMETERS: 'normal_to_profile', 'tangent_factor' "
                    "and 'guide_influence' are accepted as aliases, so a tutorial "
                    "recipe gets an answer about the tutorial - a coded refusal "
                    "naming the measurement and the route that does work - instead "
                    "of 'root: must NOT have additional properties'. "
                    "BUILD SENSITIVITY: reported failing on V5-6R2022 (B32) with "
                    "'UpdateObject failed' even for two coaxial equal-radius circles "
                    "whose pair catia_gsd_blend accepts in the same session "
                    "(reported 2026-10-23, 7 configurations, one B32 SP6 session). "
                    "Two later B32 SP6 sessions built both the smooth and the ruled "
                    "loft and matched B30 to 0.02 mm3 (2026-10-24), so treat this as "
                    "SESSION-sensitive, not build-determined: if it fails, retry once "
                    "in a fresh session before working around it, and prefer "
                    "catia_gsd_blend for the same section pair in the meantime. "
                    "ONE CURVE PER SECTION, and 'closed' is not the same as 'one "
                    "curve'. Measured on B30 2026-10-25, two sections each: "
                    "gsd_circle builds, a SKETCH CIRCLE builds, a closed 3D spline "
                    "through the corners builds - but a sketch rectangle (four "
                    "edges) fails, and so does its Extract. The rectangle is a "
                    "closed loop, yet the sketch stores it as four curves, and a "
                    "loft section is ONE curve: CATIA does not associate a loop. "
                    "Extracting the profile does not help either, because the "
                    "extract is still four cells. So to loft a polygon, pass a "
                    "closed catia_gsd_spline through its corners - or draw the "
                    "section as a closed catia_sketch_spline, which is one curve "
                    "already - that is the only form measured to work, and it is "
                    "also why a spec that gives corner coordinates ends up as a "
                    "spline section rather than the polygon it describes. "
                    "A SPLINE IS NOT THE POLYGON: it interpolates, so it bulges "
                    "outward between the corners, and it bulges most across the "
                    "SHORT side. Measured on B30 2026-10-25, a closed spline "
                    "through the corners of a 20 x 12 rectangle swept "
                    "24.04 x 21.46 - +20 % in x and +79 % in y. Expect the same "
                    "sign of error whenever a quadrilateral section is replaced by "
                    "a spline through its corners; it is a substitution, not a "
                    "neutral conversion. "
                    "SPAN LIMIT, and it is about the OFFSET, not this tool: a "
                    "smooth loft that builds is not a loft that can be thickened. "
                    "Because it interpolates through the sections, a rapid change "
                    "of section size tightens the curvature BETWEEN two sections, "
                    "and that tightened region is what refuses a thin-wall offset "
                    "later. Reported 2026-11-03 from a five-petal bottle base: "
                    "the six-section span [02..07] of ten built a surface and then "
                    "catia_gsd_thick_surface refused 0.3 mm, where every 2-3 "
                    "section span of the same sections thickened; the 7 and 10 "
                    "section spans did not build at all for that model. So a 6-10 "
                    "section span building is not permission to offset it - when "
                    "the part needs a thin wall, build 2-3 section pieces and "
                    "catia_gsd_join them, and read catia_check_surface before "
                    "offsetting. "
                    "WHEN THE LOFT REFUSES TO UPDATE ON A REAL PART, check the "
                    "ARRANGEMENT before the curve type. This surface interpolates "
                    "through the sections and stays inside their hull, so a section "
                    "that sits past the turn of its neighbours makes it "
                    "self-intersect. Measured on B30 2026-11-03: sections r 2.9 / "
                    "3.0 / 8 with the middle one at z -17.58 above both neighbours "
                    "(-19 and -25) fail as circles, as 12-point closed splines and "
                    "as 90-point closed splines alike, while the same three radii in "
                    "a monotone stack build. Changing a circle into a closed spline "
                    "is therefore NOT a fix for that failure; keeping the sections "
                    "monotone, splitting the loft at the turn, or 'ruled' are. "
                    "WHEN ADJACENT SECTIONS HAVE THEIR ANGULAR FEATURES OUT OF "
                    "PHASE (lobes, claws or ribs sitting at different angles), a "
                    "report from a five-petal bottle base says the loft builds and "
                    "catia_gsd_thick_surface then refuses 0.3 mm, because the "
                    "interpolation between the two rings makes an S-twist whose "
                    "curvature is too tight. Measured on B30 2026-11-03 on an "
                    "isolated three-ring lobed loft (r = R + 2*cos(5t + phase), "
                    "phases 0/30/0 degrees - a far bigger shift than the 10-12 "
                    "degrees in that model): the loft built AND thickened 0.3 mm, "
                    "at 40 and at 90 points per section, as did 0/15/0 and 0/0/0. "
                    "So a phase shift on its own is not enough to reproduce it. In "
                    "the model that reported it, the failing span also crossed "
                    "joins between six patches and a split, so before re-cutting "
                    "the sections find out whether the refusal is at a JOINED SEAM: "
                    "run catia_check_surface with region={'z': [...]} (or r) over "
                    "the span and see whether the tight edges cluster at one seam."
                    "POINT AND VERTEX SECTIONS ARE NOT SUPPORTED: the automation "
                    "loft accepts a datum point and then fails the update, and "
                    "refuses a solid Vertex.N outright with 'invalid number of "
                    "arguments', even though the CATIA UI lets you pick a vertex as "
                    "an end section (measured on B30 2026-11-03, both orders). Both "
                    "are now refused before anything is built; end the loft on a "
                    "small closed section where the apex would be and cap it with "
                    "catia_gsd_fill instead. "
                    "WHEN THE SOURCE BULGES PAST ITS OWN SECTIONS: this surface "
                    "interpolates through the sections and never runs outside "
                    "them, and neither does a spline through the same corners. If "
                    "the source part's envelope is larger than its sections, the "
                    "extra comes from a tangency condition with a tension factor "
                    "(SolidWorks 'maintain tangency, factor 1.0'), and CATIA's GSM "
                    "loft has no such control: the two end conditions it does have "
                    "are support-surface tangency, which needs a surface touching "
                    "the section. The same gap shows up as SolidWorks' 'Normal to "
                    "Profile' with a strength/tangent factor (1.5, say): there is no "
                    "1:1 equivalent, so following the tutorial produces a different "
                    "end curvature and a different bulge - a caller abandoned that "
                    "route for exactly this (reported 2026-11-08); it is not a "
                    "parameter under another name. "
                    "The way through is to model the bulge instead of "
                    "asking the loft for it - add sections where the source is "
                    "thickest, with area and span read off measured cross-sections "
                    "of the source part. Worked example, a propeller blade whose "
                    "sections at z=0/19.05/158.75 span x -4.604..16.256 while the "
                    "part reaches x +-23.222: add a section at z=30 of 78.0 mm2 "
                    "(x span 25.7, y span 13.7) and one at z=70 of 106.4 mm2 "
                    "(x span 30.1, y span 14.6), and the envelope lands within "
                    "5 %. 'ruled' is not the alternative here: it reproduces a "
                    "straight-sided frustum, which came out 67 % short on that "
                    "same part."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "sections": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": "Section curve element names, in lofting order",
                        },
                        "guides": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional guide curve element names. Each guide MUST "
                                "geometrically intersect every section, or the surface fails."
                            ),
                        },
                        "ruled": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Straight sides between consecutive sections "
                                "(piecewise ruled, built from blends and joined) "
                                "instead of one interpolated NURBS surface. Use this "
                                "when the spec says the ends are tangent-continuous "
                                "or the volume must match the analytic frustum - and "
                                "also when the smooth loft refuses to update because "
                                "it would self-intersect: ruled covers all sections "
                                "in one call (10 sections measured at 1.39 s, "
                                "2026-11-03). Both are C0; the only difference is "
                                "whether the tool or the caller joins the pieces."
                            ),
                        },
                        "start_tangent": {
                            "type": "string",
                            "description": (
                                "Element name of a surface (or face) the FIRST section "
                                "lies on; the loft leaves that section tangent to it. "
                                "This is 'keep tangency' in the UI. The support must "
                                "actually touch the section - CATIA accepts the setter "
                                "and then fails the update otherwise. No tangent factor "
                                "is exposed by the API."
                            ),
                        },
                        "end_tangent": {
                            "type": "string",
                            "description": (
                                "Element name of a surface (or face) the LAST section "
                                "lies on; the loft leaves that section tangent to it. "
                                "Same rule as start_tangent: the support has to touch "
                                "the section, and no tangent factor is exposed."
                            ),
                        },
                        "orientations": {
                            "type": "array",
                            "items": {"type": "integer", "enum": [1, -1]},
                            "description": (
                                "Optional per-section orientation, same length/order as "
                                "sections. Set -1 for a section whose curve direction opposes "
                                "the others (otherwise the loft twists or fails). Default: all 1."
                            ),
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                        "tangent_factor": {
                            "type": "number",
                            "description": (
                                "TUTORIAL ALIAS, accepted so the answer is about the "
                                "tutorial and not about JSON Schema. A guide that "
                                "says 'strength 1.5' means CATIA's tension field; "
                                "HybridShapeLoft exposes 78 members on B30 and none "
                                "of them carries a tension (measured 2026-11-10). "
                                "1.0 is accepted and changes nothing - it is the "
                                "only value this API has. Any other value is refused "
                                "with the measurement and the two things that do "
                                "change the shape: an end tangency support, or an "
                                "extra section where the bulge belongs."),
                        },
                        "normal_to_profile": {
                            "type": "boolean",
                            "description": (
                                "TUTORIAL ALIAS for the end condition 'Normal to "
                                "Profile'. The nearest member is start_tangent / "
                                "end_tangent with a support the section lies on, and "
                                "a DATUM PLANE is one (measured 2026-11-10: two "
                                "circles r=10 and r=14 give 3030.971 mm2 open, "
                                "2869.025 with start_tangent='xy', 3202.807 with "
                                "end_tangent='xy'). Note what that means: tangent TO "
                                "the plane, so the surface leaves flat - not the same "
                                "as leaving perpendicular to the section. Setting "
                                "this true without a support named is refused with "
                                "that choice spelled out."),
                        },
                        "guide_influence": {
                            "type": "string",
                            "description": (
                                "TUTORIAL ALIAS for CATIA's 'Guide influence' "
                                "('To Next Guide' / 'To End Points'). Not exposed by "
                                "the API on this build: HybridShapeLoft has "
                                "AddGuide / AddGuideWithTangent / GetGuide and no "
                                "per-guide influence member (78 members read "
                                "2026-11-10). Passing it is refused with that fact "
                                "and the routes that do control where a guide acts: "
                                "an extra section, or moving the guide's own control "
                                "points."),
                        },
                    },
                    "required": ["sections"],
                },
            },
            {
                "name": "catia_gsd_sweep",
                "description": (
                    "Create a swept surface by sweeping a profile curve along a guide curve "
                    "(explicit sweep). THE GUIDE MUST BE ONE CURVE (a GSD curve, or a "
                    "sketch that holds exactly one curve): measured on B30 2026-12-23, "
                    "AddNewSweepExplicit answers 'update failed' when the guide sketch "
                    "holds several curves (two tangent arcs + one line failed), while "
                    "the same profile sweeps cleanly along a single arc or along the "
                    "three curves extracted one by one and joined with catia_gsd_join. "
                    "A multi-curve guide sketch therefore needs catia_gsd_extract per "
                    "single-curve sketch + catia_gsd_join into one curve first."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile curve element name"},
                        "guide": {"type": "string", "description": "Guide curve element name"},
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "guide"],
                },
            },
            {
                "name": "catia_surface_engrave",
                "description": (
                    "Engrave a CONSTANT-DEPTH groove along a curve that lies ON a "
                    "surface - the 'cut text into a curved face' step. Depth is "
                    "measured along the SURFACE NORMAL everywhere, which is what a "
                    "planar pocket cannot do (its depth follows an axis). "
                    "HOW IT WORKS, all measured on B30 2026-11-10: a datum plane "
                    "normal to the curve, a circle of radius = depth on that plane, "
                    "an explicit sweep of the circle along the curve (a tube), "
                    "CloseSurface to make it a solid, and catia_boolean(remove). "
                    "Because the tube is CENTRED on a curve that lies ON the surface, "
                    "exactly half of it is inside the material, so the groove depth "
                    "IS the radius. A r=4 trace on a r=40 cylinder gave a 5.9657 mm3 "
                    "tube (2*pi^2*R*r^2 = 5.97) and removed 2.974 mm3 - the half. "
                    "The reply JUDGES the removed volume against that prediction "
                    "instead of merely printing it: under half of it the curve is "
                    "called FLOATING (above the material or grazing it, so the "
                    "groove is shallow or short), over 1.3x it is called BURIED - "
                    "the whole tube was inside, so what was cut is an invisible "
                    "cavity under the surface and the model changed while the face "
                    "looks untouched - and only in between does the reply say the "
                    "depth is the radius. Measured on B30 2026-11-11 on a lofted "
                    "face: 5.624 mm3 removed against 2.816 predicted, ratio 2.00, "
                    "which is the buried case; the reply used to describe it as a "
                    "0.4 mm deep groove. The reply also names the boolean feature, "
                    "so a cut that has to come out can be deleted by name. "
                    "IT IS A GROOVE ALONG THE CURVE, NOT A FILLED GLYPH. To engrave a "
                    "letter, give its OUTLINE (catia_sketch_strokes draws a whole "
                    "outline in one call), project it onto the face with "
                    "catia_gsd_project, and engrave along the projection. The curve "
                    "must LIE ON the target body; the tool cannot make it do so. "
                    "CHECK THAT THE PROJECTION KEPT YOUR CURVE: catia_gsd_project "
                    "now prints the projected length against the source's and puts "
                    "a WARNING in front when most of the element did not land. A "
                    "fragment still measures 0.0000 mm to the face - that number is "
                    "a MINIMUM - and it engraves NOTHING: measured on a lofted "
                    "bottle face (2026-11-10), a 63.947 mm outline projected to "
                    "4.000 mm, the tube measured 2.0106 mm3, sat 0.0000 mm from the "
                    "body, and removed no material at all. When that happens this "
                    "tool now reports the tube's volume, its swept length and its "
                    "distance to the body, because the boolean consumes the cutter "
                    "and those numbers are otherwise unrecoverable. "
                    "WHICH CURVES IT ACCEPTS, measured on B30 2026-11-11 with one "
                    "fresh document per case: catia_gsd_line, the extract of a "
                    "gsd_line, an OPEN catia_gsd_spline, and a SKETCH outline "
                    "projected onto the face. A catia_gsd_circle, the extract of "
                    "one, a CLOSED spline, and the projection of any of those are "
                    "refused with ENGRAVE_CURVE_UNPARAMETRISABLE - the route needs a "
                    "point-on-curve on the guide, and a closed curve will not carry "
                    "one. The guide being OPEN is fine: CloseSurface closes the ends "
                    "of the swept pipe, measured 2026-11-11 (a 50 mm segment on a "
                    "generator, 0.5 mm deep, removed 19.5829 mm3 of a predicted "
                    "19.635). "
                    "DO THE PROJECTION AND THE ENGRAVE IN ONE SESSION: an engrave "
                    "that removed 9.991 mm3 in the session that made its projection "
                    "removed NOTHING after the document was saved, closed and "
                    "reopened, with the curve still measuring 17.7831 mm and 0.0000 "
                    "mm from the body. A condition of the reopened file is what "
                    "changes, not the curve - the cause is not known (measured "
                    "2026-11-11), so it is measured here and not explained. "
                    "WHAT IT LEAVES IN THE TREE, and why it cannot be deleted: each "
                    "stroke adds four helpers - the point-on-curve, the normal "
                    "plane, the r=depth circle and the swept tube - plus the "
                    "CloseSurface and the boolean. They are HIDDEN by default "
                    "(helpers='hide'), because they are clutter and nothing else; "
                    "measured on B30 2026-11-13, hiding all four leaves the part "
                    "updating with the volume unchanged ('Part updated successfully', "
                    "23987.4336 mm3 either way). They CANNOT be deleted: in four "
                    "separate documents, deleting any ONE of the four left a part "
                    "whose update fails for good. They are the boolean's history, "
                    "and 'only the boolean references them' is exactly why - the "
                    "2026-11-12 report's proposed test was backwards. "
                    "BATCH: pass 'curves' instead of 'curve' to engrave several "
                    "already-built elements with ONE boolean. Measured on B30 "
                    "2026-11-13, three routes, one document each: joining three "
                    "disjoint tubes with catia_gsd_join is REFUSED ('UpdateObject "
                    "failed', feature removed from the tree), three CloseSurfaces "
                    "in ONE tool body then one boolean removed 37.699 mm3, and "
                    "three separate engraves removed 37.698 - the same cut from one "
                    "boolean instead of three. What that saves is a cutter body, a "
                    "boolean feature and an update per curve; it does NOT save the "
                    "helpers, because every curve still needs its own point, "
                    "plane, circle and tube. One boolean can only be judged on the "
                    "TOTAL, so the reply says so instead of dividing by the count; "
                    "use curve= when a single curve has to be judged by itself."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curves": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Several curves to engrave in ONE call: each gets "
                                "its own tube, every tube goes into one cutter "
                                "body, and one boolean removes them together. All "
                                "the names are resolved before anything is built, "
                                "so a typo costs nothing. Same acceptance rules as "
                                "'curve', and one 'depth' for all of them - a "
                                "per-curve depth would need a per-curve boolean."
                            ),
                        },
                        "helpers": {
                            "type": "string",
                            "enum": ["hide", "show", "keep"],
                            "default": "hide",
                            "description": (
                                "What to do with the four helper elements each "
                                "stroke creates (point-on-curve, normal plane, "
                                "profile circle, swept tube). 'hide' (default) sets "
                                "them invisible, which is a display state only - "
                                "measured 2026-11-13, the part still updates and the "
                                "volume is unchanged. 'show' leaves them visible, "
                                "and 'keep' does not touch their visibility at all. "
                                "NONE of the three deletes them: measured 4/4, "
                                "deleting any one of the four breaks the part's "
                                "update for good, because they are the boolean's "
                                "history. A failed engrave still removes everything "
                                "it made - that is a different path."
                            ),
                        },
                        "curve": {
                            "type": "string",
                            "description": (
                                "The curve to engrave along - normally the element "
                                "catia_gsd_project produced. It has to lie ON the "
                                "target body, or the tube misses the material. It "
                                "also has to carry a point-on-curve parameter: a "
                                "gsd_line, an OPEN gsd_spline or a PROJECTED SKETCH "
                                "outline do; a circle, a closed spline and the "
                                "projection of either do not (measured 2026-11-11)."
                            ),
                        },
                        "depth": {
                            "type": "number",
                            "description": (
                                "Groove depth in mm. This is also the sweep radius: "
                                "half the tube ends up inside the material."
                            ),
                        },
                        "target_body": {
                            "type": "string",
                            "description": (
                                "Body to cut. Default: the body that is active now."
                            ),
                        },
                        "position": {
                            "type": "number",
                            "default": 0.5,
                            "description": (
                                "Where along the curve the profile plane sits, as a "
                                "fraction of its length (0.5 = the middle). It only "
                                "orients the circle; a closed guide is closed at "
                                "every position."
                            ),
                        },
                        "name": {
                            "type": "string",
                            "description": (
                                "Base name for the four elements and the cutter body "
                                "this call creates (the cutter body is consumed by "
                                "the boolean, so only the tree elements survive)."
                            ),
                        },
                    },
                    "required": ["depth"],
                },
            },
            {
                "name": "catia_solid_tube",
                "description": (
                    "A SOLID round tube along a curve - the one call both 0.3.120 "
                    "acceptance reports asked for ('six steps to a constant-radius "
                    "bend', 'Rib/Tube missing, 18 calls and 380 coordinates for a "
                    "handle dome'). It runs the chain that catia_surface_engrave "
                    "already used internally and nothing else: datum plane normal "
                    "to the curve at 'position', circle of radius 'radius' on that "
                    "plane, explicit sweep of the circle along the curve, then "
                    "CloseSurface to turn the pipe into a solid. The helpers it "
                    "needs (a point-on-curve, the normal plane, the profile circle, "
                    "the swept surface) are created and HIDDEN by default; they "
                    "cannot be deleted afterwards - measured on B30 2026-11-13, "
                    "deleting any one of them leaves a part whose update fails for "
                    "good, because the CloseSurface references them. "
                    "CONSTANT SECTION ONLY. A radius that varies along the spine is "
                    "not offered: it needs one section per station, which is what "
                    "catia_solid_loft does with a chain of closed splines (the "
                    "route the 2026-11-13 report used for its 17-section handle, "
                    "and the one to keep using when the section changes). An "
                    "THE SECTION CAN VARY by using catia_solid_sweep_variable, which "
                    "places one circle per station and lofts through them. "
                    "AN ELLIPSE SECTION is not offered BY THIS TOOL, because it "
                    "makes one circle - but the ellipse primitive does exist, in "
                    "the SKETCH: catia_sketch_ellipse wraps "
                    "Factory2D.CreateClosedEllipse, and catia_solid_loft takes "
                    "those sketches as sections. (An earlier version of this text "
                    "said no ellipse primitive existed anywhere, which was wrong.) "
                    "WHERE THE SOLID GOES: into a NEW body by default (named after "
                    "'name'), so nothing merges behind the caller's back - pass "
                    "'body' to put it into an existing body, where Part Design "
                    "semantics union it with what is already there, the same way a "
                    "second catia_solid_loft does. "
                    "THE NUMBER IS JUDGED, NOT JUST PRINTED: the reply compares the "
                    "measured volume with pi*r^2*length of the guide and says which "
                    "way it is off, because a sweep whose profile plane sits at a "
                    "skew angle, or a guide with a kink, gives a tube that is "
                    "plausible and wrong."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curve": {
                            "type": "string",
                            "description": (
                                "The spine: an element name (a catia_gsd_line or an "
                                "OPEN catia_gsd_spline). It has to carry a "
                                "point-on-curve parameter, which is the same rule "
                                "engrave lives by: an open line or open spline does, "
                                "a circle and a CLOSED spline do not (measured on "
                                "B30 2026-11-11, one fresh document per case)."
                            ),
                        },
                        "radius": {
                            "type": "number",
                            "description": (
                                "Tube radius in mm. The solid is this radius all "
                                "round the spine, so a tube of radius r is 2r across."
                            ),
                        },
                        "position": {
                            "type": "number",
                            "default": 0.5,
                            "description": (
                                "Where along the spine the profile plane is placed, "
                                "as a fraction of its length. It only has to make "
                                "the circle square to the spine - the radius is the "
                                "same everywhere, so any position gives the same "
                                "tube on a constant-radius bend."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "description": (
                                "Existing body to put the tube into. Omit it and the "
                                "tube gets a body of its own, so a caller who wanted "
                                "a separate solid is not surprised by a union."
                            ),
                        },
                        "name": {
                            "type": "string",
                            "description": (
                                "Base name for the tube's elements and body "
                                "('<name>_N' plane, '<name>_P' profile, '<name>_T' "
                                "swept surface, '<name>.Body'). Default "
                                "'Tube_<curve>'."
                            ),
                        },
                        "helpers": {
                            "type": "string",
                            "enum": ["hide", "show", "keep"],
                            "default": "hide",
                            "description": (
                                "What to do with the four helper elements. 'hide' "
                                "(default) sets them invisible, a display state "
                                "only - measured 2026-11-13, hiding them all leaves "
                                "the part updating with the volume unchanged. "
                                "'show' leaves them visible and 'keep' does not "
                                "touch their visibility. None of the three deletes "
                                "them: deleting any one breaks the part's update."
                            ),
                        },
                    },
                    "required": ["curve", "radius"],
                },
            },
            {
                "name": "catia_solid_sweep_variable",
                "description": (
                    "A solid whose RADIUS CHANGES along the spine - the take on "
                    "catia_solid_tube that the 2026-11-13 report (P1-4) needed for "
                    "a 'rounded, thick handle with a soft dome' and could only "
                    "reach with 17 sections and 380 hand-fed coordinates. "
                    "HOW IT WORKS, and it is deliberately not a new CATIA "
                    "capability: at each station it puts a point on the spine, a "
                    "datum plane normal to it, and a circle of that station's "
                    "radius on the plane; then ONE catia_solid_loft runs through "
                    "the circles. Measured on B30 (2026-10-25) that a loft through "
                    "two circles is the RULED surface between them - r8 at z=0 and "
                    "r16 at z=40 gave 18765.8 mm3, exactly pi*h/3*(R^2+Rr+r^2) - so "
                    "the reply can compare the volume with that formula instead of "
                    "printing it and hoping. "
                    "SECTIONS: either [[t, radius], ...] where t is a FRACTION of "
                    "the spine's length in 0..1 (strictly increasing, same "
                    "convention as catia_gsd_plane_normal_to_curve), or a bare "
                    "[r0, r1, ...] spread evenly from t=0 to t=1, or "
                    "[[t, rx, ry], ...] for ELLIPTIC stations (rx and ry are "
                    "SEMI-axes, not full widths - an earbud stem is 5.4 x 4.8 mm "
                    "across, which is rx=2.7 ry=2.4). The three forms mix only "
                    "where they carry t: [[0, 8], [0.5, 5, 3]] is a circle that "
                    "becomes an ellipse, which is the transition this was built "
                    "for. A station with rx == ry is built as a GSD circle, which "
                    "is exact and one element; only a real ellipse costs anything. "
                    "The first and last station's planes are the end faces; the "
                    "result is always a solid. "
                    "AN ELLIPTIC STATION IS A CLOSED SPLINE THROUGH 64 POINTS ON "
                    "THE ELLIPSE, not an ellipse primitive: GSD has no "
                    "AddNewEllipse (measured on B30 2026-11-14 - the factory "
                    "answers no to that name, yes to AddNewConic and AddNewSpline, "
                    "and a conic is an OPEN curve so a loft through it does not "
                    "close). Points that lie on a curve make the spline that curve: "
                    "a 10 x 6 ellipse came back 51.0540 mm against the exact "
                    "51.0543, and a 10x6 -> 5x3 loft held 1099.56 mm3 against the "
                    "analytic 1099.56. rx runs along the FIRST station's plane "
                    "axis, and every later station's axes are carried onto its own "
                    "plane so the loft does not twist; pass 'major_axis' to choose "
                    "that first direction. "
                    "THE SPINE HAS TO CARRY A POINT-ON-CURVE PARAMETER: an open "
                    "catia_gsd_line or an OPEN catia_gsd_spline does, a circle and "
                    "a CLOSED spline do not (the matrix measured on B30 2026-11-11 "
                    "and written into the engrave code). A closed spine is refused "
                    "before anything is built. "
                    "THE HELPERS CANNOT BE DELETED, only hidden: the points, planes "
                    "and circles are the loft's history, and removing one leaves a "
                    "part whose update fails for good (measured 2026-11-13 on the "
                    "engrave chain, same structure). 'helpers' controls their "
                    "display state, defaulting to hidden."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "spine": {
                            "type": "string",
                            "description": (
                                "Curve to sweep along, by tree name - an open "
                                "catia_gsd_line or an open catia_gsd_spline. A "
                                "circle or a closed spline cannot carry a "
                                "point-on-curve parameter and is refused."
                            ),
                        },
                        "sections": {
                            "type": "array",
                            "minItems": 2,
                            "description": (
                                "[[t, radius], ...] with t in 0..1 as a fraction of "
                                "the spine's length, strictly increasing - or a bare "
                                "[r0, r1, ...] spread evenly from start to end - or "
                                "[[t, rx, ry], ...] for elliptic stations, where rx "
                                "and ry are SEMI-axes in mm (a 5.4 x 4.8 mm section "
                                "is rx=2.7 ry=2.4). At least two stations. All "
                                "sizes must be positive."
                            ),
                            "items": {},
                        },
                        "major_axis": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                            "description": (
                                "Optional [x, y, z] direction: where the FIRST "
                                "station's rx points. It is projected onto that "
                                "station's plane, so it only has to be roughly "
                                "across the spine. Omit it and CATIA's own first "
                                "axis is used - stable on a straight spine, but "
                                "CATIA's choice, not yours. Only matters when a "
                                "station is elliptic."
                            ),
                        },
                        "name": {
                            "type": "string",
                            "description": (
                                "Base name: '<name>_01_P' point, '_N' plane, '_S' "
                                "circle per station, and '<name>.Body' for the body "
                                "when 'body' is omitted. Default 'Sweep'."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "description": (
                                "Existing body to build the solid into. Omit it and "
                                "the solid gets a body of its own, so a caller who "
                                "wanted a separate solid is not surprised by a "
                                "union. When the body already holds material, Part "
                                "Design UNIONS the new solid with it - the volume in "
                                "the reply is then the body's total."
                            ),
                        },
                        "helpers": {
                            "type": "string",
                            "enum": ["hide", "show", "keep"],
                            "default": "hide",
                            "description": (
                                "What to do with the station helpers (points, "
                                "planes, circles). 'hide' (default) sets them "
                                "invisible; 'show' leaves them visible; 'keep' does "
                                "not touch their visibility. None of them deletes: "
                                "they are the loft's history."
                            ),
                        },
                    },
                    "required": ["spine", "sections"],
                },
            },
            {
                "name": "catia_measure_deviation",
                "description": (
                    "Sample a curve ALONG its length and report how far each "
                    "sample is from a body or a face - the MAXIMUM deviation, "
                    "which catia_measure_distance cannot give. That tool returns a "
                    "MINIMUM, and a minimum is 0 for any curve that touches the "
                    "target once: measured on B30 2026-11-14, a 50 mm line running "
                    "from a face up to 3 mm above it measures 0.0000 mm. Sampling "
                    "the same line returned 0.0000 / 0.7500 / 1.5000 / 2.2500 / "
                    "3.0000 mm at t = 0, 0.25, 0.5, 0.75, 1 - the exact values, "
                    "which is why this is a measurement and not an estimate. "
                    "HOW IT WORKS: one point per sample "
                    "(AddNewPointOnCurveFromPercent, updated) and GetMinimumDistance "
                    "from that point to the target; the points are deleted again "
                    "unless keep_points=true. Deleting them was measured safe on "
                    "B30 2026-11-14 - they are referenced by nothing, so they went "
                    "and the part kept updating with its volume unchanged. "
                    "'t' IS THE CURVE'S OWN PARAMETER, the same fraction "
                    "catia_gsd_plane_normal_to_curve takes; on a straight line it "
                    "equals the fraction of the length (0.25 of a 50 mm ramp is "
                    "12.5 mm along). LIMITS, STATED BECAUSE THE NUMBER LOOKS MORE "
                    "CERTAIN THAN IT IS: the samples are a GRID, so a curve can "
                    "leave the target and come back between two of them - raise "
                    "'samples' where clearance matters; and 0.0000 mm means ON or "
                    "INSIDE the body, because the distance is to a solid. Which "
                    "curves can carry a point-on-curve is the same rule engrave "
                    "uses: open lines, open splines and projected outlines can, a "
                    "circle or a closed spline cannot."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curve": {
                            "type": "string",
                            "description": (
                                "The curve to sample - typically the projection "
                                "catia_gsd_project made, or a curve you computed "
                                "and want to know the clearance of."
                            ),
                        },
                        "surface": {
                            "type": "string",
                            "description": (
                                "What to measure against: an element name (a face "
                                "'Face.3', a set, a surface) or omitted for the "
                                "active body. Naming a face measures the EXTRACT "
                                "this server makes of it, which is not one face: "
                                "measured on B30 2026-11-16, the extract of "
                                "Face.1 on a 40x30x20 box answers Area 5200.000 "
                                "mm2 - the whole shell - while the face is "
                                "1200.000. The numbers are still distances to a "
                                "real surface (a curve 2 mm inside the body reads "
                                "2.0000 mm against it, 0.0000 against the body), "
                                "but do not read them as \"distance to THIS face\". "
                                "catia_surface_probe takes Face.N directly and "
                                "does report per-face distances."
                            ),
                        },
                        "samples": {
                            "type": "integer",
                            "default": 9,
                            "description": (
                                "How many points to place along the curve, both "
                                "ends included (2-51). Each one is a real element "
                                "CATIA builds and updates, so this is the cost of "
                                "the call as well as its resolution."
                            ),
                        },
                        "tolerance": {
                            "type": "number",
                            "description": (
                                "Optional allowed deviation in mm. Given, the "
                                "reply says whether every sample is within it and "
                                "names the ones that are not; omitted, it reports "
                                "the maximum and judges nothing."
                            ),
                        },
                        "keep_points": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Leave the sample points in the tree (named "
                                "'<curve>_t00' ...) instead of deleting them. They "
                                "are useful to look at, and they are also N extra "
                                "elements per call."
                            ),
                        },
                    },
                    "required": ["curve"],
                },
            },
            {
                "name": "catia_surface_probe",
                "description": (
                    "ASK A SURFACE WHERE IT IS, at points you choose: for each "
                    "point it returns the CLOSEST POINT ON THE SURFACE, the "
                    "distance, the unit NORMAL there, and - with 'direction' - "
                    "the height of the surface along YOUR axis. This is the "
                    "primitive the 2026-11-16 report needed to put a shallow dome "
                    "on a bottle handle and could not find: 'know the exact y of "
                    "the bottle's front at every (z,x) on the spine'. "
                    "HOW IT IS MEASURED, and why it is exact: "
                    "Measurable.GetMinimumDistancePoints returns the closest point "
                    "on each side, read through SystemService.Evaluate. Verified "
                    "on B30 2026-11-16 against a cone built from two circles "
                    "(r30 at z=0, r12 at z=60), whose answer is analytic: from "
                    "(0,-25,30) the closest point came back (-0.0000, -21.3303, "
                    "28.8991), whose radius 21.3303 IS the cone's radius at "
                    "z=28.8991 (30 - 0.3z) to six decimals; a second station, "
                    "same zero. The NORMAL is not estimated: the vector from the "
                    "foot to the query point IS the surface normal at the foot - "
                    "that is what a foot point is - so no stencil is involved. "
                    "EVERY CALL CALIBRATES ITSELF, in the mode it is in: a "
                    "nearest call steps the first foot 0.5 mm along its normal and "
                    "re-reads it (the same foot and 0.5000 mm is the pass mark); an "
                    "along call starts the SAME ray 0.5 mm earlier, where the "
                    "expectation is exact on any surface - the hit point cannot "
                    "move and the offset must grow by exactly 0.5000 mm. "
                    "'calibration.ok' is true or false accordingly, and null only "
                    "when NO station gave anything to check against - the "
                    "reason then says which of the two it was. "
                    "IT IS NOT PINNED TO STATION 1: on a real skin the first "
                    "station is the one most likely to sit in the tightest "
                    "curvature and miss, so the step runs on the first station "
                    "that can carry it and 'calibration.station' says which "
                    "(1-based) - a silent calibration on station 1 is not the "
                    "same fact as a silent calibration everywhere. "
                    "DISTANCE vs HEIGHT: a nearest point is NOT the height on your "
                    "axis, and on a sloped face the difference is real - on that "
                    "cone a query at (0,-25,30) looking along -y had its nearest "
                    "point 1.10 mm away in z. Pass 'direction' (e.g. [0,-1,0]) and "
                    "each probe is instead solved by projection iteration until the "
                    "line through your point along that direction meets the surface "
                    "('offset_mm' is then the signed distance along it, and it is "
                    "NEGATIVE when the surface is met BEHIND the start point - "
                    "the axis is a line, not a ray). 'converged' is true only "
                    "when the solved point is within tolerance_mm of the surface "
                    "in EVERY direction, not just along the axis: a step that "
                    "stopped moving because the remaining gap is tangential is "
                    "NOT a hit, which is the fake hit the 2026-11-16 round-15 "
                    "report found. A VANISHED STEP IS NOT A MISSED SURFACE: the "
                    "walk can only move by the gap's axial component, so a nearest "
                    "point at right angles to the axis stops it while the line "
                    "still crosses the surface further along - measured on B30 "
                    "2026-11-16 on a r=15 cylinder whose answers are analytic, both "
                    "stalled stations were answered converged once the walk "
                    "RESTARTED at the distance it had already measured: start "
                    "(0,0,25) -> 15.000 with gap 0.0000, start (5,0,25) -> "
                    "14.142016 against 14.142136. That restart runs once per "
                    "station, forward first, and 'stalled' / 'restart_mm' on the "
                    "row say it happened; a restart that does not converge is "
                    "reported as a miss. THAT RULE COSTS, and the cost is paid in "
                    "the "
                    "payload, not in a footnote: a row that did not reach the "
                    "surface answers offset_mm, surface_point and along_point as "
                    "null, usable as false, and keeps what it did reach under "
                    "last_iterate_mm / last_surface_point with gap_mm saying how "
                    "far off that is. Six decimals next to a 0.19-0.79 mm gap is "
                    "how round 16 found stations that read like hits and were "
                    "not; a caller that reads only offset_mm can now never act "
                    "on a miss without meeting the null. Without 'direction' the "
                    "call is ONE read per point; with it, up to max_iterations. "
                    "'start_distance_mm' is that station's own distance to the "
                    "target, read for free on the first iteration. START OUTSIDE: "
                    "a probe point inside the solid still gives real numbers "
                    "against a face, and those rows carry 'inside_solid': true "
                    "- not an error, but not a skin offset either. "
                    "WHAT DOES NOT WORK, measured the same day so nobody rebuilds "
                    "it: AddNewProject(point, surface) is a projection along the "
                    "support's normal and landed 0.4128 mm off the true foot; "
                    "AddNewIntersection(line, surface) builds but its coordinates "
                    "cannot be read back (Evaluate raises); PointCoord.X/Y/Z are "
                    "NOT writable, so each probe is its own point (they are deleted "
                    "again, 'left_behind' counts any CATIA kept). "
                    "TARGETS: a GSD surface, a topological face ('Face.3'), or a "
                    "solid body. 'Face.N' IS TAKEN STRAIGHT FROM THE TOPOLOGY "
                    "SEARCH, not through the generic resolver - measured on B30 "
                    "2026-11-16, that resolver's Extract answers an AREA of "
                    "5200.000 mm2 on a 40x30x20 box, which is the whole shell, "
                    "while Face.1 is 1200.000; probing through it reports the "
                    "nearest point of a DIFFERENT face than the one you named. "
                    "The measurable here reports 1200/1200/600/800/600/800 for "
                    "that box's six faces, and creates no element in the tree. "
                    "A BODY CANNOT TELL INSIDE FROM ON: an inside point "
                    "reads 0.0000 mm and hands back the query point as the 'closest "
                    "point' (measured on a 40x30x20 box), so those rows carry "
                    "'on_surface_or_inside' - use a face or a surface when the side "
                    "matters, and there 'inside_solid' answers it. "
                    "WHAT 'inside_solid' MEANS, in BOTH modes alike: true when "
                    "the query point is in the solid and NOT on the target face; "
                    "false when it is outside the solid; null when there is "
                    "nothing to ask - the target IS the body, the check itself "
                    "failed, or the query point lies exactly ON the target "
                    "surface, where 'in the material' and 'on the skin' are "
                    "one spot and this tool will not pick. It is the QUERY "
                    "point, never the hit. Round 16 caught the along path "
                    "answering null for stations whose ray missed - the ray's "
                    "verdict standing in for the point's; measured back on B30 "
                    "2026-11-16, an inside station 10 mm under the top face of "
                    "a 40x30x20 box now reads true in both modes, whether or not "
                    "the axis reaches that face. IT ASKS EVERY BODY, and "
                    "names them in 'inside_checked_against': 'inside the "
                    "material' is a fact about the part, not about one body - "
                    "asking part.MainBody alone answered false for a station "
                    "inside a second body 100 mm higher (measured the same day), "
                    "which reads exactly like a station in thin air. "
                    "RELATED TOOL: catia_curve_on_surface snaps a whole outline "
                    "onto a body and threads it into a spline, and reports how far "
                    "each point travelled; it cannot report WHERE each point landed "
                    "or which way the surface faces. Use that one to build, this one "
                    "to know."),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {
                            "type": "string",
                            "description": (
                                "What to probe: a GSD surface name, 'Face.N' of the "
                                "active body, or a body name. Naming a FACE is the "
                                "stricter question - a point 2 mm inside the solid "
                                "reads 0.0000 mm against the body and 2.0000 mm "
                                "against the face it was meant to lie on."),
                        },
                        "points": {
                            "type": "array",
                            "minItems": 1,
                            "maxItems": 200,
                            "items": {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 3,
                                "maxItems": 3,
                            },
                            "description": (
                                "Model-space points [x, y, z] in mm - the stations "
                                "to ask about. Each one becomes a real element "
                                "CATIA builds and updates, so the count is the cost "
                                "of the call."),
                        },
                        "direction": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                            "description": (
                                "Optional axis to solve the surface HEIGHT along, "
                                "e.g. [0,-1,0] for 'where is the front skin at "
                                "this (z,x)'. Given, offsets are measured along "
                                "this axis and the answer is the point where the "
                                "line through each probe along it meets the "
                                "surface. Omitted, the answer is the nearest point."),
                        },
                        "tolerance_mm": {
                            "type": "number",
                            "default": 0.001,
                            "description": (
                                "With 'direction': how close the line is required "
                                "to meet the surface before the iteration stops. "
                                "Unconverged probes are reported as unconverged, "
                                "not silently rounded."),
                        },
                        "max_iterations": {
                            "type": "integer",
                            "default": 12,
                            "description": (
                                "With 'direction': the iteration ceiling per probe "
                                "(each one is a point built, updated and read)."),
                        },
                    },
                    "required": ["surface", "points"],
                },
            },
            {
                "name": "catia_curve_on_surface",
                "description": (
                    "PUT A PLANAR OUTLINE ON A CURVED FACE, point by point, and say "
                    "how far each point had to move. This is the step the "
                    "2026-11-11 report called the one structural gap left after "
                    "seven reports: 'computed on the surface' needed the surface's "
                    "own equation, so the caller had to know the formula, map the "
                    "glyph by hand, guess an offset, and then calibrate by carving, "
                    "reading removed/predicted, deleting and re-carving. MEASURED "
                    "END TO END on B30 2026-11-11: a 18-point 'C' placed on a plane "
                    "in front of a closed lofted bottle was snapped onto the skin "
                    "and threaded into one open spline; catia_surface_engrave then "
                    "removed 3.026 mm3 against a 3.042 mm3 prediction - ratio 0.99 "
                    "with NO offset tuning at all. The glyph that used to need one "
                    "fixed offset and came back 0.93/1.45/1.40/1.20/1.42/1.24 needs "
                    "one call per stroke now. WHAT THE SNAP ACTUALLY DOES, measured: "
                    "each point lands on the NEAREST point of the target body's "
                    "surface (a point already on it moved 0.0022 mm). The direction "
                    "argument and WHICH face you name were both measured to make no "
                    "difference - four directions (+Y/-Y/+Z/+X) and three faces of "
                    "one body all moved the same point 26.0052 mm - so this tool "
                    "takes no direction and uses the first face of the body. That "
                    "also means a point cannot be told which of two nearby walls to "
                    "land on: put it closer to the one you mean. A SOLID BODY IS NOT "
                    "A VALID SUPPORT (every point fails 'UpdateObject 失败'), which "
                    "is why 'support' is resolved to a face."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "strokes": {
                            "type": "array",
                            "description": (
                                "2D polylines in the sketch plane of 'plane', e.g. "
                                "[[[0,0],[10,0],[10,10]], ...]. One spline is built "
                                "per stroke. catia_text_strokes can supply these."
                            ),
                        },
                        "points": {
                            "type": "array",
                            "description": (
                                "One 3D polyline: [[x,y,z], ...]. Use this instead of "
                                "'strokes' when the coordinates are already in world "
                                "mm."
                            ),
                        },
                        "plane": {
                            "type": "string",
                            "description": (
                                "Which plane the 2D 'strokes' are measured in: xy, yz, "
                                "zx. Ignored when 'points' is used."
                            ),
                        },
                        "offset": {
                            "type": "number",
                            "description": (
                                "Distance of that plane from the origin along its "
                                "normal, in mm - so a glyph can be put in FRONT of the "
                                "body rather than cut by it. Default 0."
                            ),
                        },
                        "support": {
                            "type": "string",
                            "description": (
                                "The body, face or surface to land on. A body name is "
                                "resolved to one of its faces (a body reference itself "
                                "is refused by CATIA); omit it for the active body. "
                                "Measured: which face is not what decides the landing."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "description": "Which solid body, when the part has more "
                                           "than one. Default: the active body.",
                        },
                        "name": {
                            "type": "string",
                            "description": (
                                "Base name for the splines; they get .1, .2, ... when "
                                "there is more than one stroke."
                            ),
                        },
                        "closed": {
                            "type": "boolean",
                            "description": (
                                "Close each spline with SetClosing(1) - a GSD spline can "
                                "do that, unlike a sketch Spline2D. Default false: an "
                                "open stroke is what engraving wants."
                            ),
                            "default": False,
                        },
                        "measure_moved": {
                            "type": "boolean",
                            "description": (
                                "Measure how far each point travelled, and report "
                                "min/max/mean. Default true; it is one measurement per "
                                "point, so a long outline takes noticeably longer."
                            ),
                            "default": True,
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "catia_gsd_extrude",
                "description": (
                    "Extrude a profile (curve/sketch) into a surface along a direction "
                    "vector. limit1/limit2 are the extents on each side (mm). THE PROFILE "
                    "MUST BE A 3D GSD CURVE / WIRE: measured on B30 2026-12-23, "
                    "AddNewExtrude accepts a GSD circle/spline and an Extract of a "
                    "single-curve sketch, but a raw Sketch reference and the Extract of a "
                    "multi-curve sketch both fail with a bare 'update failed' (nothing "
                    "left in the tree). For a multi-curve outline draw each piece as a "
                    "single-curve sketch, extract each (catia_gsd_extract) and join them "
                    "with catia_gsd_join into one closed wire first."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile element name"},
                        "direction": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                            "description": "Extrusion direction vector [x, y, z]",
                        },
                        "limit1": {"type": "number", "description": "Length along direction (mm)"},
                        "limit2": {
                            "type": "number",
                            "description": "Length opposite to direction (mm)",
                            "default": 0,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "direction", "limit1"],
                },
            },
            {
                "name": "catia_gsd_revolve",
                "description": (
                    "Revolve a profile curve around an axis line to create a "
                    "surface of revolution. Angles in degrees. "
                    "angle1/angle2 ARE NOT A START ANGLE AND AN END ANGLE. They are "
                    "the typelib's iOffsetDebut / iOffsetFin: how far to sweep from "
                    "the PROFILE PLANE toward each side, and the surface spans "
                    "angle1 + angle2. The default angle1=360 covers the full turn; "
                    "angle1=72 with angle2=72 gives a 144 degree sector centred on "
                    "the profile, not a sector from 72 to 72 (measured on B30 "
                    "2026-11-04, by STL: the sector covered 144). This matters the "
                    "moment a sector has to land at a particular place: the angles "
                    "only ever say HOW MUCH, so POSITION COMES FROM WHERE THE "
                    "PROFILE IS - draw the profile along the first edge of the "
                    "sector you want, or rotate the profile with catia_gsd_rotate "
                    "first. Building the same sector five times by rebuilding the "
                    "profile five times is the mistake catia_gsd_rotate exists to "
                    "remove."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Profile element name"},
                        "axis": {
                            "type": "string",
                            "description": (
                                "Rotation axis: a line element name, or 'x'/'y'/'z' "
                                "(built as a line on first use, like catia_gsd_rotate)"
                            ),
                        },
                        "angle1": {
                            "type": "number",
                            "description": (
                                "Degrees swept from the profile plane (sweep total = "
                                "angle1 + angle2), NOT a start angle"
                            ),
                            "default": 360,
                        },
                        "angle2": {
                            "type": "number",
                            "description": (
                                "Degrees swept from the profile plane toward the "
                                "other side; 0 for a one-sided revolve"
                            ),
                            "default": 0,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["profile", "axis"],
                },
            },
            {
                "name": "catia_gsd_fill",
                "description": (
                    "Create a Fill surface bounded by a closed contour of curves "
                    "(one closed curve or several connected curves). "
                    "CLOSENESS IS NOT CHECKED BEFORE THE FEATURE IS BUILT. A "
                    "single open curve can come back as a \"successful\" fill that "
                    "is a degenerate face, and CATIA does not complain (measured "
                    "2026-11-09: a 25.0000 mm straight edge filled and produced a "
                    "surface, while the same edge passed as 'Edge.N' was refused "
                    "with \"needs CLOSED boundaries\" - two routes, two answers, "
                    "same geometry). The degenerate face then shows up at a "
                    "thickening or an export, where it reads as a geometry "
                    "problem. Close the contour with catia_gsd_join first, or use "
                    "catia_gsd_circ_pattern(cap_center=true) for a ring's centre. "
                    "DO NOT PASS IT A catia_gsd_boundary CURVE FROM A SURFACE "
                    "WITH A HOLE: one boundary curve carries every loop, so the "
                    "fill comes back as a face covering the whole original - "
                    "overlapping geometry that joins without complaint and then "
                    "breaks the thickening (measured 2026-11-09 on a five-lobe "
                    "base: 1714 edges shared by more than two triangles). The "
                    "same measurement, on a cone, came to 1570.796 mm2 = pi*400 + "
                    "pi*100: one flat face per loop, stacked - not the lateral "
                    "area of the surface it came from. "
                    "IF YOU NEED ONE LOOP ONLY, ask catia_gsd_boundary for it by "
                    "index (edge=N): that curve carries one loop and its fill "
                    "covers only that loop (314.159 and 1256.637 mm2 measured, "
                    "one per loop). That works on a single feature, not on a "
                    "join. "
                    "TO CAP A HOLE, cut first: catia_gsd_split(element=surface, "
                    "cutter=<circle>) leaves the outer piece with that circle as "
                    "its inner border, and filling the CIRCLE then joining the "
                    "two shares the edge by construction. Whole chain measured "
                    "on B30 2026-11-09: 1600.000 -> split 1486.903 -> fill "
                    "113.097 -> join 1600.000 mm2, thickness 0.5 -> 800.0 mm3."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "boundaries": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "description": (
                                "Boundary curve element names, in contour order. "
                                "'Edge.N' is accepted too and is extracted to a "
                                "curve first - a raw topological edge is not one "
                                "(Fill.AddBound answers E_INVALIDARG). On a "
                                "surface in a geometrical set, N counts that "
                                "set's SURFACE-BORDER edges; construction-line "
                                "edges are not counted, because a GSD line's edge "
                                "can measure the same as a border circle "
                                "(measured: both 50.0000 mm on B30 2026-11-09). "
                                "The extract returns the WHOLE border ring of the "
                                "patch, not the single edge (91.1450 mm for a "
                                "four-sided sector, measured), so filling it "
                                "covers that patch's outline - use it when the "
                                "outline is what you want to cap."
                            ),
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["boundaries"],
                },
            },
            {
                "name": "catia_gsd_blend",
                "description": "Create a Blend surface connecting two curves.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "curve1": {"type": "string", "description": "First curve element name"},
                        "curve2": {"type": "string", "description": "Second curve element name"},
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["curve1", "curve2"],
                },
            },
            {
                "name": "catia_gsd_offset_surface",
                "description": "Create a surface offset from an existing surface.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                        "offset": {"type": "number", "description": "Offset distance (mm)"},
                        "reverse": {
                            "type": "boolean",
                            "description": "Offset in the opposite direction",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the surface"},
                    },
                    "required": ["surface", "offset"],
                },
            },
            {
                "name": "catia_gsd_join",
                "description": (
                    "Join (assemble) two or more curves or surfaces into one element. "
                    "The list argument is 'elements'; 'surfaces' is accepted as a "
                    "synonym because every other GSD tool names it after its content. "
                    "Join needs a SHARED EDGE between consecutive elements and says "
                    "nothing when there is none - the update just fails. That is what "
                    "a split causes: cutting away the edge two surfaces shared leaves "
                    "the piece with nothing to join on (measured 2026-11-03). Join "
                    "first, split afterwards. "
                    "WHAT A SHARED EDGE IS NOT: it does not have to be the same curve "
                    "OBJECT. Two lofts whose facing sections are separate circles "
                    "built from the same parameters join fine (measured on B30 "
                    "2026-11-03), and so do two lofts rebuilt from scratch with the "
                    "shared section also rebuilt - so a deleted-and-rebuilt piece "
                    "does not by itself break a join, whatever the delete did to its "
                    "internals. What DOES break the picture is a tree holding two "
                    "elements with one name: 'elements' is resolved by name, so a "
                    "join can silently take the stale twin of a piece you thought you "
                    "had rebuilt. Check with catia_gsd_list_elements when a join "
                    "fails for no geometric reason. "
                    "WHERE TO PUT THE SEAM ON A THIN WALL: in a CURVED region, not "
                    "on a flat or plateau section. The mesh uses its largest triangles "
                    "where curvature is near zero, and a 0.3 mm wall is narrow "
                    "enough for one of them to bridge the two skins; the resulting "
                    "triangle's normal sits between them and catia_check_surface "
                    "then reports a 100 deg+ 'fold' that the surface does not have "
                    "(reported 2026-11-04: a five-petal base whose seam fell on the "
                    "near-flat bottom of its R3 foot read 124.05 deg there and "
                    "nothing above 47.59 deg anywhere else; moving the seam off "
                    "that radius took the extremes to 27.42 deg). Those edges are "
                    "flagged cross_wall, and check_surface raises seam_hint when it "
                    "sees them."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "elements": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": "Element names to join",
                        },
                        "surfaces": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 2,
                            "description": "Synonym for 'elements'",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                },
            },
            {
                "name": "catia_gsd_split",
                "description": (
                    "Split an element by a cutting element, keeping one side. "
                    "DEFAULT SIDE, measured on B30 2026-11-03 (cylinder r10 "
                    "z 0..40 cut by the xy plane at z=10): the default keeps the "
                    "side the cutter's NORMAL points to - z 10..40 above the "
                    "plane, so splitting a 133 mm bottle at z=100 keeps the "
                    "100..133 stub, not the bottle. reverse=true keeps the other "
                    "side. The reply names the side it kept. Also worth knowing: "
                    "join FIRST and split afterwards when the neighbour shares the "
                    "edge you are cutting away - a split piece no longer has that "
                    "edge to join on (measured the same day: join then fails with "
                    "the generic update error). "
                    "THE CUTTER CAN BE A CURVE THAT LIES ON THE SURFACE, and that "
                    "is how a hole gets capped: split the surface with a circle "
                    "(or any closed curve) drawn over the hole, keep the outer "
                    "piece, then catia_gsd_fill that curve and catia_gsd_join - "
                    "the two share the edge because the split created it. Measured "
                    "on B30 2026-11-09 on a 40x40 patch: split by a r=6 circle "
                    "kept 1486.903 mm2 (= 1600 - pi*36), fill gave 113.097, join "
                    "gave 1600.000, thickness 0.5 gave 800.0 mm3. THAT PATCH IS A "
                    "PLANE, and what it demonstrates is narrower than it looks: "
                    "the curve has to LIE ON the surface, not merely cross it. A "
                    "planar circle over a CURVED surface touches it at some "
                    "points and leaves it in between, so there is no contour to "
                    "cut along - measured on B30 2026-11-09, a circle 3 mm above "
                    "a patch and a circle over a five-lobe loft both failed with "
                    "nothing but 方法 UpdateObject 失败. So this call measures the "
                    "closest approach BEFORE building: a cutter that does not "
                    "reach the element is refused as SPLIT_CUTTER_MISSES with "
                    "that distance, and a refusal at update is reported as "
                    "SPLIT_FAILED with the distance and both candidate causes. "
                    "Where the centre of a part is not flat, do not split at all: "
                    "catia_gsd_circ_pattern(cap_center=true, cap_curve=<the hole's "
                    "own edge>) caps the hole in its OWN border shape and needs no "
                    "coplanar disc. TRIMMING A NON-PLANAR SURFACE BY A CLOSED "
                    "OUTLINE SKETCH: measured on B30 2026-12-23, passing the "
                    "outline sketch as the cutter fails; extrude the outline into "
                    "a surface (catia_gsd_extrude along the sketch normal, past "
                    "both sides) and split by that SURFACE instead. WHICH SIDE IS "
                    "KEPT DEPENDS ON THE CUTTER'S ORIENTATION - measured on B30 "
                    "2026-12-23 (R105 base surface, convex lens outline extruded "
                    "along +Y from y=-60 to +60): reverse=false kept the "
                    "OUTSIDE region (thickened 0.9/0.9 -> 26,964.5 mm3, a panel "
                    "with a hole around the outline) and reverse=true kept the "
                    "INSIDE lens region (3,307.86 mm3 = 2 x 1,837.7 mm2). Read the "
                    "result's area before thickening, and flip reverse if the "
                    "region is the wrong one. NON-CONVEX OUTLINES ARE NOT CLEAN "
                    "ON THIS ROUTE: the same run with an outline that had a notch "
                    "at the bottom gave, with reverse=false, a 3-face narrow "
                    "strip (thickened 2.2/2.2 -> 32,143.8 mm3) and with "
                    "reverse=true a 40,959.4 mm3 sheet that still carried the "
                    "base surface's own rectangular border faces - neither was "
                    "one clean region. For a notched outline, split by a CONVEX "
                    "outline and cut the notches in the solid stage "
                    "(closed spline sketch -> catia_pad as cutter -> "
                    "catia_boolean(remove)). TWO CUTS IN SERIES: the second "
                    "call must name the FIRST RESULT - "
                    "catia_gsd_split(element='Base', cutter='C1', name='Cut1') "
                    "then catia_gsd_split(element='Cut1', cutter='C2', "
                    "name='Cut2'). Running both cuts from 'Base' gives two "
                    "surfaces that were each cut once, NOT one surface cut twice. "
                    "RUNTIME FACTS (0.3.204): a successful split reports area_mm2, "
                    "faces and boundary edge count in the message and data. When "
                    "the cutter was built by catia_gsd_extrude in THIS session "
                    "from a closed NON-CONVEX spline (through-point test recorded "
                    "at creation), data.nonconvex_cutter=true and a WARNING names "
                    "the profile and the convex-outline workaround. Convexity of "
                    "a curve joined from several pieces or from disk is reported "
                    "unknown, not guessed."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to split"},
                        "cutter": {
                            "type": "string",
                            "description": "Cutting element: 'xy', 'yz', 'zx', or element name",
                        },
                        "element2": {
                            "type": "string",
                            "description": "Alias for cutter",
                        },
                        "reverse": {
                            "type": "boolean",
                            "description": "Keep the other side",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element"],
                },
            },
            {
                "name": "catia_gsd_trim",
                "description": (
                    "Mutually trim two elements, keeping one side of each. "
                    "Use reverse flags to flip which sides are kept."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element1": {"type": "string", "description": "First element name"},
                        "element2": {"type": "string", "description": "Second element name"},
                        "reverse1": {
                            "type": "boolean",
                            "description": "Keep the other side of element1",
                            "default": False,
                        },
                        "reverse2": {
                            "type": "boolean",
                            "description": "Keep the other side of element2",
                            "default": False,
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element1", "element2"],
                },
            },
            {
                "name": "catia_gsd_symmetry",
                "description": "Mirror an element about a plane ('xy', 'yz', 'zx', or plane name).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to mirror"},
                        "plane": {
                            "type": "string",
                            "description": "Mirror plane: 'xy', 'yz', 'zx', or element name",
                        },
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "plane"],
                },
            },
            {
                "name": "catia_gsd_rotate",
                "description": (
                    "Copy an element and rotate the copy about an axis. The "
                    "original stays where it is - that is a property, not a "
                    "hidden default: SetCreationMode/GetCreationMode exist on "
                    "this interface and were measured on B30 2026-11-05 (a fresh "
                    "rotate reads mode 1; SetCreationMode(0) reads back as 2, "
                    "modes 1 and 2 read back as 1; the source line stayed in the "
                    "geometrical set in all of them). No mode consumes the "
                    "original, so none is set - hard-coding a number whose enum "
                    "the type library does not name would be inventing a "
                    "constant. 'axis' is 'x', 'y' or 'z' (the "
                    "origin axis, built as a line on first use) or the name of an "
                    "existing line/axis element; 'angle' is in degrees, positive "
                    "counter-clockwise looking down the axis toward its origin "
                    "(right-hand rule along +x/+y/+z). "
                    "THIS IS THE PRIMITIVE BEHIND A GSD PATTERN. A five-lobe "
                    "base is one lobe plus four rotations of 72 degrees; "
                    "rebuilding the lobe at five positions instead costs five "
                    "extra constructions of the same geometry and is what this "
                    "tool exists to stop (2026-11-04). For the whole pattern in "
                    "one call use catia_gsd_circ_pattern, which calls this "
                    "count-1 times and joins the copies - the single-feature "
                    "member ShapeFactory.AddNewGSDCircPattern exists but refuses "
                    "to update on this build (measured 2026-11-09). "
                    "Rotating about an arbitrary axis needs a LINE, not a "
                    "direction: pass the name of a line you built."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to copy and rotate"},
                        "axis": {
                            "type": "string",
                            "description": "Rotation axis: 'x', 'y', 'z', or a line/axis element name",
                        },
                        "angle": {"type": "number", "description": "Angle in degrees"},
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "axis", "angle"],
                },
            },
            {
                "name": "catia_gsd_circ_pattern",
                "description": (
                    "Repeat one surface/curve N times around an axis and join the "
                    "copies into a single element - the GSD pattern the tutorial "
                    "route needs, in one call instead of count-1 rotations plus a "
                    "join. 'total_angle' (default 360) is the span; the step is "
                    "total_angle / count, so count=5 total_angle=360 gives 72 "
                    "degrees, which is what a five-lobe base needs. "
                    "WHAT THIS IS NOT: a single pattern node. The member DOES "
                    "exist - on the Part Design factory, "
                    "ShapeFactory.AddNewGSDCircPattern, which takes 14 "
                    "arguments - and an earlier version of this text said GSD "
                    "patterns were not declared anywhere. That was wrong, and "
                    "the 2026-11-09 report was right to call it out. What had "
                    "actually been measured is only that HybridShapeFactory "
                    "declares none: 160 members in all, 131 of them AddNew*, "
                    "and not one name contains 'Pattern' (the two numbers count "
                    "different things and both are quoted here so a recheck "
                    "does not stall on them). "
                    "What has been measured NOW (B30 2026-11-09, seven call "
                    "shapes): the ShapeFactory member returns an object, and "
                    "that object then refuses part.UpdateObject in every "
                    "combination tried - iType 0/1/2, completeCrown on and off, "
                    "a GSD surface and a Part Design pad as the source, the body "
                    "set as the in-work object. A declared member that cannot be "
                    "updated is not a capability, so the rotation path below is "
                    "not a preference: it is what this build can do. "
                    "CAPPING THE CENTRE: cap_center=true closes the hole a full "
                    "ring leaves in the middle, which is the tutorial's Step 6. "
                    "It does NOT use a circle: a five-sided hole's nearest point "
                    "to the axis is 5*cos36 = 4.045, so a circle at that radius "
                    "lies wholly inside the hole and splits nothing (measured), "
                    "and a circle that does cut it leaves a wavy border no join "
                    "will take. It rotates the hole's own edge (cap_curve) count-1 "
                    "times and joins those copies - geometry that meets exactly. "
                    "So the cap has the HOLE'S OWN SHAPE: a five-sided hole gets a "
                    "five-sided cap, and a round cap is not something this build "
                    "can produce here (the 2026-11-09 report asked for the "
                    "tutorial's circular cover and settled for this - correctly). "
                    "Consequences to plan around: the tree gets count-1 rotate "
                    "features plus one join instead of one node, editing 'count' "
                    "afterwards means calling again, and a join can refuse when "
                    "the copies do not share an edge (the reply measures the "
                    "distance rather than guessing why). Each copy is a real "
                    "element with its own name, so the rotation angles are "
                    "readable in the tree, and the copies are NOT removed on "
                    "failure: a join that fails leaves the rotations in place "
                    "and says so, because deleting them would also delete "
                    "whatever the caller built on them."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {
                            "type": "string",
                            "description": "Surface or curve to repeat",
                        },
                        "count": {
                            "type": "integer",
                            "description": "Total number of instances, including the "
                                           "original (count=5 makes 4 rotated copies)",
                            "minimum": 2,
                        },
                        "axis": {
                            "type": "string",
                            "description": "'x', 'y', 'z' (origin axis, built as a line on "
                                           "first use) or the name of a line element",
                            "default": "z",
                        },
                        "total_angle": {
                            "type": "number",
                            "description": "Angular span to fill, in degrees (default 360)",
                            "default": 360,
                        },
                        "join": {
                            "type": "boolean",
                            "description": (
                                "Join the copies into one element (default true). Set "
                                "false to get the rotations alone - the way out when the "
                                "join is refused because the copies do not share edges "
                                "pairwise (measured 2026-11-08: three coplanar patches "
                                "all touching the SAME axis line cannot be joined - one "
                                "edge, three faces)"
                            ),
                            "default": True,
                        },
                        "cap_center": {
                            "type": "boolean",
                            "description": (
                                "Close the hole the ring leaves in the middle, in "
                                "the same call (default false). Needs cap_curve and "
                                "a full turn. The cap is built from the hole's OWN "
                                "edge: that curve is rotated count-1 times about "
                                "the same axis, the copies are joined into the "
                                "hole's border, filled, and joined onto the result. "
                                "Measured on B30 2026-11-09 on a five-lobe base "
                                "(2080.436 mm2, hole at r=5): border 29.3893 mm, "
                                "cap 59.441 mm2, closed 2139.877 mm2 - exact. If "
                                "the cap fails, the elements this call built for it "
                                "are deleted again and the array is left alone."
                            ),
                            "default": False,
                        },
                        "cap_curve": {
                            "type": "string",
                            "description": (
                                "The curve that runs along the hole's border on "
                                "'element' - a tree name, required when "
                                "cap_center=true. It has to be the edge of ONE "
                                "period: rotating it count-1 times must close the "
                                "ring (on a five-lobe base, the inner edge of one "
                                "72-degree sector). There is no automatic way to "
                                "pick it - measured: AddNewBoundary(edge, surface, "
                                "1) returns the WHOLE border ring of a filled patch "
                                "(91.1450 mm for a four-sided sector) and so does "
                                "an extract of one of its edges, so the name has "
                                "to come from the caller. "
                                "ON A LOFT THIS CURVE HAS TO BE ONE OF THE "
                                "GUIDES, and the sections' corresponding points "
                                "have to lie on it. A loft's inner border is an "
                                "interpolated curve, not an element; a curve that "
                                "merely touches it (0.0000 mm apart, measured) is "
                                "not the same edge, so the cap is refused even "
                                "though the geometry looks right. Pass it as a "
                                "third entry in catia_gsd_multi_section_surface's "
                                "guides and make the sections start on it - then "
                                "the border IS that curve and the cap shares an "
                                "edge by construction. This is how the 2026-11-09 "
                                "tutorial build succeeded after two failures that "
                                "looked like parameter errors."
                            ),
                        },
                        "name": {
                            "type": "string",
                            "description": "Name for the joined result",
                        },
                    },
                    "required": ["element", "count"],
                },
            },
            {
                "name": "catia_gsd_translate",
                "description": (
                    "Copy an element and move the copy along a direction. "
                    "'direction' is [x, y, z], 'x'/'y'/'z', or the name of a "
                    "line element whose direction is used; 'distance' is in mm, "
                    "positive along that direction. The original stays - same "
                    "measurement as catia_gsd_rotate (B30 2026-11-05): "
                    "GetCreationMode reads 1, mode 0 reads back as 2, and the "
                    "source line is still in the tree in every mode. "
                    "Measured on B30 2026-11-04: a cylinder spanning z 0..20 "
                    "translated 30 along +z spans 30..50, so the sign is the "
                    "direction's, not a guess. The direction is created as a "
                    "Direction element in the geometrical set (the translate "
                    "keeps a dependency on it) - that is a real tree element, "
                    "not a hidden one."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "element": {"type": "string", "description": "Element to copy and move"},
                        "direction": {
                            "description": "Direction vector, 'x'/'y'/'z', or a line element name",
                            "oneOf": [
                                {
                                    "type": "array",
                                    "items": {"type": "number"},
                                    "minItems": 3,
                                    "maxItems": 3,
                                },
                                {"type": "string"},
                            ],
                        },
                        "distance": {"type": "number", "description": "Distance in mm"},
                        "name": {"type": "string", "description": "Optional name for the result"},
                    },
                    "required": ["element", "direction", "distance"],
                },
            },
            {
                "name": "catia_gsd_thick_surface",
                "description": (
                    "Turn a surface into a SOLID by adding thickness (Part Design "
                    "ThickSurface). The solid is created in the active body. "
                    "IT RETRIES ONCE BY ITSELF, with identical arguments, before it "
                    "reports a failure - and the reply says so when the second "
                    "attempt is the one that worked. This operator is "
                    "session-sensitive the way the loft is: reported 2026-11-04, a "
                    "0.3 mm thickening failed on the last step of a 13-step plan, "
                    "then succeeded called alone, then succeeded again with the whole "
                    "tree visible - same document, same session, same numbers. So a "
                    "single failure is not evidence about the geometry; two are. "
                    "EACH SIDE'S OFFSET MUST STAY BELOW THE LOCAL RADIUS OF "
                    "CURVATURE - not the total. Four measurements on B30 "
                    "2026-11-09 agree with that reading and disagree with the "
                    "old \"total below twice the radius\" one: 0.5/0 refused (one "
                    "side of 0.5 over a 0.355 mm radius), 0.25/0.25 BUILT a "
                    "0.500 mm wall (each side 0.25 under 0.355, total above it), "
                    "2.54/0 refused on a 2.30 mm section, 1.27/1.27 refused "
                    "there too. So when a wall you asked for is refused, the "
                    "answer is often not \"thicken less\" but \"split the same "
                    "total across both sides\": 0.25/0.25 and 0.5/0 produce the "
                    "same 0.500 mm wall on the good side of the limit, and only "
                    "the first one is inside it. The failure message carries the "
                    "measured radius, so compare it with each side before giving "
                    "up a wall thickness the design needs (reported 2026-11-09: "
                    "the old text read as \"this wall can never be 0.5 mm\" and "
                    "the caller abandoned it). "
                    "If a section is thinner than either offset, model the part as "
                    "a padded polygon - or better, use catia_solid_loft, which "
                    "builds the same shape as a solid in one feature with no "
                    "thickness to add and therefore no limit to hit (measured: a "
                    "2.30 mm lens section that refuses every offset here lofts to "
                    "a 720.5 mm3 solid there). "
                    "A SMOOTH LOFT THAT BUILT IS NOT A LOFT THAT CAN BE "
                    "THICKENED. A multi-section surface interpolates through its "
                    "sections, so where the sections change size quickly the "
                    "surface's curvature tightens between them - the very thing "
                    "that makes the loft build is the thing that limits the "
                    "offset. Reported 2026-11-03 from a five-petal bottle base: "
                    "the six-section span [02..07] built a surface and then "
                    "refused 0.3 mm, while every 2-3 section span of the same ten "
                    "sections thickened; the failure reads \"surface thinner than "
                    "offset\" and names nothing about the loft. So for thin walls, "
                    "split the loft into 2-3 section pieces and catia_gsd_join "
                    "them rather than trusting a 6-10 section span because it "
                    "built. The same rule applies to any patch: check "
                    "catia_check_surface after building and before offsetting. "
                    "SECTIONS WHOSE ANGULAR FEATURES ARE OUT OF PHASE are the "
                    "other candidate - reported from the same bottle model - but "
                    "measured on B30 2026-11-03 an isolated three-ring lobed loft "
                    "with a 30 degree lobe shift still thickened 0.3 mm, so check "
                    "the joined seams with catia_check_surface region={} before "
                    "re-cutting the sections."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                        "thickness1": {
                            "type": "number",
                            "description": "Thickness on the primary side (mm)",
                        },
                        "thickness2": {
                            "type": "number",
                            "description": "Thickness on the other side (mm)",
                            "default": 0,
                        },
                    },
                    "required": ["surface", "thickness1"],
                },
            },
            {
                "name": "catia_gsd_close_surface",
                "description": (
                    "Turn a closed (watertight) surface into a SOLID (Part Design "
                    "CloseSurface). The solid is created in the active body."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "surface": {"type": "string", "description": "Surface element name"},
                    },
                    "required": ["surface"],
                },
            },
            {
                "name": "catia_helix",
                "description": (
                    "Create a HELIX (a 3D spiral curve) in the active geometrical "
                    "set: the path a thread is swept along. Measured on B30 "
                    "2026-12-16: R3, pitch 0.75, height 4.5 (6 turns) gave length "
                    "113.1868 mm = sqrt((2*pi*R)^2+pitch^2)*turns. Give 'height' "
                    "plus EITHER 'pitch' (mm per turn) OR 'turns' (pitch becomes "
                    "height/turns), never both. "
                    "The axis passes through 'center' along 'axis'. 'start_angle' "
                    "(degrees) places the start point around it: axis z -> "
                    "center + radius*(cos a, sin a, 0); axis x -> (0, cos a, sin a); "
                    "axis y -> (sin a, 0, cos a). 'clockwise' is CATIA's own "
                    "iClockwiseRevolution and 'invert_axis' its iInvertAxis - the "
                    "pair sets the hand. "
                    "This is a CURVE, not a solid. To CUT along it use "
                    "catia_sweep_cut(profile=..., guide=<this helix>): Part Design "
                    "Rib/Slot do NOT accept a GSD curve as center curve on this "
                    "build (measured 2026-12-16: AddNewSlot/AddNewRib with a GSD "
                    "line or helix answer 'type mismatch', and the *FromRef variants "
                    "answer 'method failed'), so the cut goes sweep -> CloseSurface "
                    "-> boolean remove."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "radius": {"type": "number", "description": "Radius of the base circle (distance from the axis to the start point), mm."},
                        "height": {"type": "number", "description": "Total height along the axis, mm."},
                        "pitch": {"type": "number", "description": "Advance per full turn, mm. Give pitch or turns, not both."},
                        "turns": {"type": "number", "description": "Number of turns; pitch = height/turns. Give pitch or turns, not both."},
                        "axis": {"type": "string", "enum": ["x", "y", "z"], "default": "z", "description": "Axis direction."},
                        "center": {"type": "array", "items": {"type": "number"}, "description": "Point the axis passes through, [x, y, z] mm. Default [0, 0, 0]."},
                        "start_angle": {"type": "number", "default": 0, "description": "Start angle around the axis, DEGREES (see the mapping in the description)."},
                        "clockwise": {"type": "boolean", "default": False, "description": "CATIA's iClockwiseRevolution - flip it (or invert_axis) for the other hand."},
                        "invert_axis": {"type": "boolean", "default": False, "description": "CATIA's iInvertAxis - reverses the direction the helix advances along."},
                        "taper_angle": {"type": "number", "default": 0, "description": "Taper in degrees; 0 is a cylindrical helix."},
                        "taper_outward": {"type": "boolean", "default": False, "description": "CATIA's iTaperOutward."},
                        "name": {"type": "string", "description": "Name for the helix in the tree (e.g. the one catia_sweep_cut will name as guide)."},
                    },
                    "required": ["radius", "height"],
                },
            },
            {
                "name": "catia_sweep_cut",
                "description": (
                    "CUT material by sweeping a closed PROFILE along a GUIDE curve "
                    "(a helix from catia_helix, a spline, any curve) and subtracting "
                    "the solid it encloses - the 'thread along a helix' route the "
                    "2026-12-16 report found missing. Measured on B30 2026-12-16: "
                    "20x20x8 block, R3 helix (pitch 0.75, height 6), a triangle "
                    "profile -> 3200.0 -> 3150.49 mm3, via GSD sweep + CloseSurface "
                    "+ boolean remove. "
                    "PROFILE: give 'profile' - the name of an existing SINGLE closed "
                    "curve (a circle sketch, a closed-spline sketch, a GSD join) - "
                    "OR 'profile_points': [[x, y, z], ...] world mm for a closed "
                    "polygon (built as 3D lines joined into one curve). A sketch made "
                    "of SEVERAL separate lines is NOT one curve and refuses at "
                    "UpdateObject (measured 2026-12-16: a 3-line triangle sketch "
                    "failed, the same triangle built from 3D lines and joined "
                    "swept) - use profile_points for a polygon. "
                    "The cutter is a separate body that the boolean CONSUMES (as "
                    "CATIA does). The reply reports the volume before -> after, "
                    "names the surface and the feature, and warns when nothing was "
                    "removed."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "profile": {"type": "string", "description": "Name of an existing single closed curve (sketch with one closed element, or a GSD join/spline)."},
                        "profile_points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "Alternative to 'profile': [[x, y, z], ...] world mm corners of a closed polygon; the tool builds 3D lines and joins them into one curve."},
                        "guide": {"type": "string", "description": "Name of the guide curve (the helix from catia_helix, or any curve)."},
                        "target_body": {"type": "string", "description": "Body to cut (default: the active body / main body)."},
                        "name": {"type": "string", "description": "Name for the swept cutter surface (default SweepCut)."},
                    },
                    "required": ["guide"],
                },
            },
        ]

    # ────────────────────────────────────────────────────────────
    # Dispatch
    # ────────────────────────────────────────────────────────────

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        self._current_tool = tool_name
        arguments = _normalise_arguments(tool_name, arguments)
        problem = _missing_key_error(tool_name, arguments)
        if problem:
            raise ArgumentRejected(problem)
        match tool_name:
            case "catia_gsd_create_geoset":
                return self._create_geoset(arguments)
            case "catia_gsd_set_active_geoset":
                return self._set_active_geoset(arguments)
            case "catia_gsd_list_elements":
                return self._list_elements()
            case "catia_gsd_point":
                return self._point(arguments)
            case "catia_gsd_line":
                return self._line(arguments)
            case "catia_gsd_plane_offset":
                return self._plane_offset(arguments)
            case "catia_gsd_plane_3points":
                return self._plane_3points(arguments)
            case "catia_gsd_plane_normal_to_curve":
                return self._plane_normal_to_curve(arguments)
            case "catia_gsd_plane_angle":
                return self._plane_angle(arguments)
            case "catia_gsd_spline":
                return self._spline(arguments)
            case "catia_gsd_splines":
                return self._splines(arguments)
            case "catia_gsd_circle":
                return self._circle(arguments)
            case "catia_gsd_project":
                return self._project(arguments)
            case "catia_gsd_extract":
                return self._extract(arguments)
            case "catia_gsd_intersection":
                return self._intersection(arguments)
            case "catia_gsd_boundary":
                return self._boundary(arguments)
            case "catia_gsd_heal":
                return self._heal(arguments)
            case "catia_gsd_fillet_surface":
                return self._fillet_surface(arguments)
            case "catia_gsd_spine":
                return self._spine(arguments)
            case "catia_gsd_multi_section_surface":
                return self._multi_section_surface(arguments)
            case "catia_gsd_sweep":
                return self._sweep(arguments)
            case "catia_helix":
                return self._helix(arguments)
            case "catia_sweep_cut":
                return self._sweep_cut(arguments)
            case "catia_measure_deviation":
                return self._measure_deviation(arguments)
            case "catia_surface_probe":
                return self._surface_probe(arguments)
            case "catia_surface_engrave":
                # This is the most dialog-prone call in the package: it creates a
                # body, sweeps, closes a surface, runs a boolean that CONSUMES the
                # tool body, and then deletes four elements by name. Measured on
                # B30 2026-11-11 that a delete in the wrong order raises a modal
                # 警告, and a modal on this thread stops every later call, so the
                # boxes are answered while the work runs and the count is reported.
                with dialogs.watch() as boxes:
                    # A BOX THAT APPEARED BEFORE THE CALL FAILED STILL HAPPENED.
                    # The count used to be appended only on the success path, so
                    # a call that answered a 警告 and then threw reported nothing
                    # about the box - exactly the case where the caller most needs
                    # to know the operation was interfered with.
                    try:
                        reply = self._surface_engrave(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_solid_sweep_variable":
                with dialogs.watch() as boxes:
                    # Same reason as the tube case: a loft through generated
                    # circles can raise a modal, and a box answered before a
                    # failure is still a box that was answered.
                    try:
                        reply = self._solid_sweep_variable(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_solid_tube":
                with dialogs.watch() as boxes:
                    # Same reason as the engrave case: a sweep plus a CloseSurface
                    # can raise a modal, and a box answered before a failure is
                    # still a box that was answered.
                    try:
                        reply = self._solid_tube(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_curve_on_surface":
                with dialogs.watch() as boxes:
                    # Same reason as the engrave case above: a box answered
                    # before the failure is still a box that was answered.
                    try:
                        reply = self._curve_on_surface(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_gsd_extrude":
                return self._extrude(arguments)
            case "catia_gsd_revolve":
                return self._revolve(arguments)
            case "catia_gsd_fill":
                return self._fill(arguments)
            case "catia_gsd_blend":
                return self._blend(arguments)
            case "catia_gsd_offset_surface":
                return self._offset_surface(arguments)
            case "catia_gsd_join":
                return self._join(arguments)
            case "catia_gsd_split":
                return self._split(arguments)
            case "catia_gsd_trim":
                return self._trim(arguments)
            case "catia_gsd_symmetry":
                return self._symmetry(arguments)
            case "catia_gsd_rotate":
                return self._rotate(arguments)
            case "catia_gsd_circ_pattern":
                return self._circ_pattern(arguments)
            case "catia_gsd_translate":
                return self._translate(arguments)
            case "catia_gsd_thick_surface":
                return self._thick_surface(arguments)
            case "catia_gsd_close_surface":
                return self._close_surface(arguments)
            case _:
                raise ArgumentRejected(f"Unknown GSD tool: {tool_name}")

    # ────────────────────────────────────────────────────────────
    # Helpers: geoset management and element resolution
    # ────────────────────────────────────────────────────────────

    def _factory(self) -> Any:
        return self.conn.get_active_part().HybridShapeFactory

    def _iter_geosets(self, hybrid_bodies: Any):
        """Yield all geometrical sets, including nested ones."""
        for i in range(1, hybrid_bodies.Count + 1):
            hb = hybrid_bodies.Item(i)
            yield hb
            try:
                yield from self._iter_geosets(hb.HybridBodies)
            except Exception:
                pass

    def _geoset_index(self, part: Any) -> list[tuple[Any, str | None, int]]:
        """(set, parent name, depth) for every set, nested ones included.

        ``_iter_geosets`` yields the same sets but loses WHERE each one sits, and
        that omission is the reported defect: 0.3.78 added ``parent`` to
        catia_gsd_create_geoset and the reading side never caught up, so a set
        created inside another came back flat next to it, with no field a caller
        could check (reported 2026-11-08, M2). Depth is 0 at the root.
        """
        found: list[tuple[Any, str | None, int]] = []

        def walk(collection: Any, parent: str | None, depth: int) -> None:
            try:
                count = int(collection.Count)
            except Exception:  # noqa: BLE001 - an empty body has none
                return
            for index in range(1, count + 1):
                hb = collection.Item(index)
                found.append((hb, parent, depth))
                try:
                    walk(hb.HybridBodies, str(hb.Name), depth + 1)
                except Exception:  # noqa: BLE001 - leaves have no collection
                    continue

        walk(part.HybridBodies, None, 0)
        return found

    @staticmethod
    def _unique_geoset_name(taken: list[str], wanted: str) -> tuple[str, str]:
        """(name to use, note when it had to change).

        Same rule the sketcher applies to a duplicate sketch name, because it is
        the same problem: ``Collection.Item(name)`` answers the FIRST match, so a
        second set called 'OUTER' made every later lookup by that name point at
        the wrong branch of the tree while catia_set_visibility happily hid both
        (reported 2026-11-08, M1 - N2 in a different namespace).
        """
        lowered = {str(name).casefold() for name in taken}
        if str(wanted).casefold() not in lowered:
            return wanted, ""
        for suffix in range(2, 1000):
            candidate = f"{wanted}#{suffix}"
            if candidate.casefold() not in lowered:
                return candidate, (
                    f" A geometrical set named '{wanted}' already exists in this "
                    f"part, so this one was named '{candidate}' instead - "
                    "Collection.Item(name) answers the first match, and two sets "
                    "with one name make every later lookup by name ambiguous.")
        return wanted, ""

    def _get_geoset(self) -> Any:
        """Get the active geometrical set, falling back to the first existing
        one, or creating a default one if the part has none."""
        part = self.conn.get_active_part()
        hbs = part.HybridBodies

        if self._active_geoset_name and self._active_geoset_doc != self._doc_name():
            # Another document is active: the remembered set belongs to the
            # previous one, and its name very likely exists here too. Keeping
            # the name would silently retarget the next GSD element.
            self._active_geoset_name = None
            self._active_geoset_doc = None

        if self._active_geoset_name:
            for hb in self._iter_geosets(hbs):
                if hb.Name == self._active_geoset_name:
                    return hb
            # The remembered geoset is gone (document changed) — fall through
            self._active_geoset_name = None
            self._active_geoset_doc = None

        if hbs.Count > 0:
            hb = hbs.Item(1)
        else:
            hb = hbs.Add()
            hb.Name = self.DEFAULT_GEOSET
        self._active_geoset_name = hb.Name
        self._active_geoset_doc = self._doc_name()
        return hb

    def _doc_name(self) -> str | None:
        """Name of the active document, or None if there is not one yet."""
        try:
            return self.conn.active_document.Name
        except Exception:  # noqa: BLE001 - only used to invalidate a cache
            return None

    def _find_element(self, name: str) -> Any:
        """Find a wireframe/surface element or sketch by its tree name.

        Search order: origin planes (xy/yz/zx aliases), hybrid shapes and
        sketches in all geometrical sets (nested included), then sketches
        in solid bodies.
        """
        part = self.conn.get_active_part()

        key = name.lower()
        if key in PLANE_MAP:
            return getattr(part.OriginElements, PLANE_MAP[key])

        # A sketch rebuilt after a rollback answers to the name the caller used
        # before it, in the Part Design tools and in the sketcher. GSD searched
        # the tree verbatim, so an element that `catia_pad` could resolve was
        # "not found" here (reported 2026-10-28).
        alias = self._sketch_alias(name)
        candidates = [name] if not alias or alias == name else [name, alias]
        for candidate in candidates:
            found = self._lookup_element(part, candidate)
            if found is not None:
                return found

        # Not found. A bare "not found" was a lie often enough (a 2026-10-23
        # report: after three new_part/close_document rounds in one session,
        # elements that catia_gsd_list_elements could see became unreachable
        # here) that the failure has to carry its own evidence: which document
        # was searched, what it holds, and whether the name is sitting in a
        # different open document.
        searched = self._element_names(part)
        active = self._doc_name() or "the active document"
        message = (
            f"Element '{name}' not found in '{active}'. Searched "
            f"{len(searched)} tree name(s)"
            + (f": {self._name_preview(searched)}" if searched else " (none)")
            + ". If the element is on screen, the call may be running against a "
            "document that is no longer active."
        )
        elsewhere = self._documents_holding(name)
        if elsewhere:
            message = (
                f"Element '{name}' is not in '{active}'; it is in "
                f"{', '.join(elsewhere)}. Bring that document to the front with "
                "catia_activate_document and retry. "
            ) + message
        elif alias:
            message += (f" '{name}' was re-created as '{alias}' after a rollback, "
                        f"and '{alias}' is not in the tree either.")
        else:
            message += " Use catia_gsd_list_elements to see available names."
        raise ArgumentRejected(message)

    def _lookup_element(self, part: Any, name: str) -> Any | None:
        """One pass over the tree for that exact name, or None.

        Each collection is asked for its Count first: ``Item(name)`` on an EMPTY
        collection raises, and a raise costs ~15 ms against ~1 ms for the count,
        so asking a GSD-only part for a sketch name used to be the expensive half
        of every lookup (measured 2026-11-03 while timing the loft's point guard:
        236 ms for ten sections, down from 460 ms once the empty collections were
        skipped).
        """
        for hb in self._iter_geosets(part.HybridBodies):
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    items = getattr(hb, collection)
                    if not items.Count:
                        continue
                    return items.Item(name)
                except Exception:  # noqa: BLE001 - the next collection may have it
                    pass

        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            try:
                sketches = bodies.Item(i).Sketches
                if not sketches.Count:
                    continue
                return sketches.Item(name)
            except Exception:  # noqa: BLE001 - keep looking
                pass
        return None

    def _sketch_alias(self, name: str) -> str | None:
        """What this sketch name was rebuilt as, from the connection's table."""
        resolve = getattr(self.conn, "sketch_alias", None)
        return resolve(name) if resolve is not None else None

    def _element_names(self, part: Any) -> list[str]:
        """Every name the resolver can see in this part, for error messages."""
        names: list[str] = []
        for hb in self._iter_geosets(part.HybridBodies):
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    shapes = getattr(hb, collection)
                    for i in range(1, shapes.Count + 1):
                        names.append(shapes.Item(i).Name)
                except Exception:  # noqa: BLE001 - diagnostics only
                    continue
        try:
            bodies = part.Bodies
            for i in range(1, bodies.Count + 1):
                sketches = bodies.Item(i).Sketches
                for j in range(1, sketches.Count + 1):
                    names.append(sketches.Item(j).Name)
        except Exception:  # noqa: BLE001
            pass
        return names

    @staticmethod
    def _name_preview(names: list[str], limit: int = 12) -> str:
        shown = ", ".join(repr(n) for n in names[:limit])
        return shown + (f" (+{len(names) - limit} more)" if len(names) > limit else "")

    def _documents_holding(self, name: str) -> list[str]:
        """Names of the other open documents that do hold this element."""
        hits: list[str] = []
        try:
            docs = self.conn.documents
            active = self._doc_name()
            count = docs.Count
        except Exception:  # noqa: BLE001
            return hits
        for i in range(1, count + 1):
            try:
                doc = docs.Item(i)
                if doc.Name == active:
                    continue
                part = self.conn.part_of(doc)
                if name in self._element_names(part):
                    hits.append(doc.Name)
            except Exception:  # noqa: BLE001 - a Product document has no Part
                continue
        return hits

    _TOPO_NAME = re.compile(r"(edge|face|vertex)\s*\.\s*(\d+)", re.I)

    def _topology_reference(self, name: str) -> Any | None:
        """Resolve 'Edge.N' / 'Face.N' / 'Vertex.N' to a usable reference.

        Specs routinely loft from an existing solid's end-face edge ("loft from
        the Ø38.1 edge at x=254"), which has no tree name - the only handle is
        the indexed topology a search produces.

        A raw topological edge cannot be consumed by a loft: AddSectionToLoft
        rejects it ("invalid number of arguments", which is CATIA's misleading
        way of saying the type is wrong). Extracting it into a GSD curve first
        makes it a real section, so that happens here and the Extract lands in
        the active geometrical set.
        """
        match = self._TOPO_NAME.fullmatch(name.strip())
        if not match:
            return None
        kind = match.group(1).capitalize()      # Edge / Face / Vertex
        index = int(match.group(2))
        # A surface in a geometrical set has no body shape, so a body search
        # finds nothing and every "Edge.N" answered "the active body has no solid
        # shape yet" - true about the body, useless about the surface the caller
        # is pointing at. The set is searched instead (0.3.85).
        if kind == "Edge":
            body = None
            try:
                body = self.conn.get_active_part_body()
            except Exception:  # noqa: BLE001 - no body is exactly the case below
                body = None
            try:
                shaped = body is not None and int(body.Shapes.Count) > 0
            except Exception:  # noqa: BLE001
                # The body will not report its shapes - a test double, or a build
                # that hides the property. Keep the old path: switching to the set
                # search on a guess would change where Edge.N points.
                shaped = True
            if not shaped:
                return self._geoset_edge_reference(name)
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        sel = self.conn.hso
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, kind)
            total = sel.Count
            if not 1 <= index <= total:
                raise ArgumentOutOfRange(
                    f"'{name}' is out of range: the active body has {total} "
                    f"{kind.lower()}s. Use catia_list_edges / catia_list_faces."
                )
            raw = sel.Item(index).Reference
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

        # A vertex is already a point-like element; only edges and faces need
        # the Extract to become a curve/surface.
        if kind == "Vertex":
            return raw
        extract = self._factory().AddNewExtract(raw)
        try:
            # 1 = no propagation: this edge only, not the tangent chain.
            extract.PropagationType = 1
        except Exception:
            pass
        self._get_geoset().AppendHybridShape(extract)
        part.UpdateObject(extract)
        return part.CreateReferenceFromObject(extract)

    def _ref(self, name: str) -> Any:
        """Get a Reference to a named element."""
        part = self.conn.get_active_part()
        topology = self._topology_reference(name)
        if topology is not None:
            return topology
        return part.CreateReferenceFromObject(self._find_element(name))

    def _geoset_border_edges(self) -> tuple[Any, list[tuple[int, Any, float | None]]]:
        """Every surface-border edge in the active geometrical set.

        Returns the selection (left HOLDING the cells: a reference taken from
        ``Selection.Item(i).Reference`` dies the moment the selection is cleared,
        and a factory call given a dead reference answers "method failed" with no
        explanation) plus ``(index, reference, length)`` rows.

        Only ``Selection_BorderREdge`` rows come back. A GSD line's own edge sits
        in the same search and can measure exactly the same length as a border
        circle (measured on B30 2026-11-09: a 50 mm construction line and a
        r=7.96 border are both 50.0000), so an index over "all edges" points at
        the wrong element often enough to be unusable. ``WireREdge`` and
        ``BorderRVertex`` are CATIA's own labels for "not a surface border"
        (topo_search.construction_reason knows the rest).

        Lengths are read here, once, because the answer "which loop is the inner
        one" is a comparison of lengths and distances - a bare index would make
        the caller guess.
        """
        sel = self.conn.hso
        sel.Clear()
        house = self._get_geoset()
        sel.Add(house)
        search_topology(sel, "Edge")
        spa = None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001 - lengths become None, nothing else
            pass
        rows: list[tuple[int, Any, float | None]] = []
        for i in range(1, int(getattr(sel, "Count", 0)) + 1):
            try:
                item = sel.Item(i)
                nls = str(item.Value.Name)
            except Exception:  # noqa: BLE001 - an unreadable cell is not a border
                continue
            if not nls.startswith("Selection_BorderREdge"):
                continue
            # A DATUM PLANE carries the same Selection_BorderREdge label as a
            # surface (topo_search reads that label as "datum-plane border",
            # which is right in a BODY search and wrong in a set search). Its
            # four borders measure 2e7 mm - CATIA's idea of an infinite plane -
            # and including them turned "91.0844 mm of border" into
            # "80000091.0844" (2026-11-09). GSMPlane.N in the Brp path is the
            # datum plane; a surface reads GSMFill.N / GSMRevol.N / GSMLoft.N.
            if "GSMPlane" in nls:
                continue
            reference = item.Reference
            length = None
            if spa is not None:
                try:
                    length = float(spa.GetMeasurable(reference).Length)
                except Exception:  # noqa: BLE001 - a length is optional
                    length = None
            rows.append((i, reference, length))
        return sel, rows

    def _geoset_edge_reference(self, name: str) -> Any:
        """``Edge.N`` on a GSD surface: extract the nth surface-border edge.

        ``_topology_reference`` searches the active BODY, which is right for a
        solid's topology and useless here - a surface in a geometrical set has no
        body shape, so every ``Edge.N`` answered "the active body has no solid
        shape yet". The set is searched instead, and only surface borders are
        counted, so N means the same thing as it does in ``_boundary``.

        The extract is appended and updated because a raw topological edge is not
        a curve: ``Fill.AddBound`` and friends reject the reference (the same
        E_INVALIDARG that made ``_topology_reference`` extract in the first
        place). ``PropagationType`` is NOT set: measured on B30 2026-11-09, an
        extract of one edge of a filled quadrilateral came back as the WHOLE
        border ring (91.1450 mm = all four sides) with PropagationType=1, so
        setting it buys nothing and claiming "this edge only" would be false.
        """
        match = re.fullmatch(r"edge\s*\.\s*(\d+)", name.strip(), re.I)
        if not match:
            raise ArgumentRejected(
                f"'{name}' is not an edge index. Use 'Edge.N' where N counts the "
                "SURFACE BORDER edges of the active geometrical set.",
                code="EDGE_NAME_MALFORMED", stage="validate")
        index = int(match.group(1))
        sel, rows = self._geoset_border_edges()
        try:
            if not 1 <= index <= len(rows):
                listed = ", ".join(
                    f"Edge.{i}"
                    + (f" ({length:.4f} mm)" if length is not None else "")
                    for i, _r, length in rows) or "none"
                raise ArgumentOutOfRange(
                    f"Edge.{index} is out of range: the active geometrical set "
                    f"exposes {len(rows)} surface-border edge(s): {listed}. "
                    "Construction-line edges are NOT counted here - only curves "
                    "that border a surface, which is what a fill can use.",
                    code="EDGE_OUT_OF_RANGE", stage="validate")
            _i, reference, _length = rows[index - 1]
            part = self.conn.get_active_part()
            extract = self._factory().AddNewExtract(reference)
            self._get_geoset().AppendHybridShape(extract)
            part.UpdateObject(extract)
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        return part.CreateReferenceFromObject(extract)

    def _point_ref(self, spec: Any) -> Any:
        """Resolve points, sharing one part/factory/geoset lookup.

        Coordinates create a point feature in the active geoset. That point is a
        DEPENDENCY of the curve being built, so its own update is redundant - the
        feature-level update at the end of the tool cascades into it, and the
        curve comes out identical (188.496 mm for r=30 against 188.496 analytic).

        Do not read this as a speed fix. A cold-session A/B on B30 2026-11-03,
        one CATIA process per condition, 90 points: 3.50 s and 4.68 s WITH the
        per-point UpdateObject, 4.08 s and 4.19 s without - the update costs
        nothing measurable, and what a 90-point spline really spends is the 90
        datum points themselves (~39 ms each). Measured inside one session the
        same work ranged from 2.35 s to 13.65 s, which is why the first A/B run
        here looked like a 5x win and was not: CATIA slows down as the session
        fills. The count of those points is reported in the reply instead.
        """
        return self._point_refs([spec])[0]

    def _point_refs(self, specs: list[Any], in_tree: bool = True) -> list[Any]:
        """``_point_ref`` for a whole list, with the part resolved once.

        ``in_tree`` decides whether coordinates become Point FEATURES in the
        geometrical set. Leaving them out is not a shortcut that loses data: a
        point that is referenced by the spline is saved with the part even when
        it is not in the tree - measured on B30 2026-11-03, a 90-point spline
        built this way, saved, closed and reopened with its tree holding exactly
        one element (the spline) and its length still 188.496 mm for r=30, the
        analytic answer. What it changes is the tree: ten loft sections of
        coordinate splines used to leave 636 Point features behind (reported
        2026-11-03), which then took 28 s just to hide.
        """
        refs: list[Any] = []
        context: tuple[Any, Any, Any] | None = None
        self._coordinate_point_names = []
        for spec in specs:
            if isinstance(spec, str):
                refs.append(self._ref(spec))
                continue
            if not (isinstance(spec, (list, tuple)) and len(spec) == 3):
                raise ArgumentRejected(
                    f"Invalid point spec: {spec!r}. Use an element name or [x, y, z].")
            if context is None:
                context = (self.conn.get_active_part(), self._factory(),
                           self._get_geoset())
            part, factory, geoset = context
            point = factory.AddNewPointCoord(spec[0], spec[1], spec[2])
            if in_tree:
                geoset.AppendHybridShape(point)
            self._coordinate_points += 1
            if in_tree:
                try:
                    # Remember the name so the feature that uses it can be deleted
                    # together with it later (see CATIAConnection.note_owned).
                    self._coordinate_point_names.append(str(point.Name))
                except Exception:  # noqa: BLE001 - an unnamed point is still usable
                    pass
            refs.append(part.CreateReferenceFromObject(point))
        return refs

    def _safe_update(self, feature: Any) -> None:
        """Update a feature; if CATIA rejects it, delete the broken feature so
        failed attempts don't linger in the tree, then re-raise."""
        part = self.conn.get_active_part()
        try:
            part.UpdateObject(feature)
        except Exception as e:
            try:
                selection = self.conn.active_document.Selection
                selection.Clear()
                selection.Add(feature)
                selection.Delete()
            except Exception:
                pass
            raise RuntimeError(
                f"CATIA rejected the feature (update failed) and it was removed "
                f"from the tree: {e}"
            ) from e

    def _finish(self, shape: Any, name: str | None, message: str) -> dict[str, Any]:
        """Append a hybrid shape to the active geoset, rename, update, refresh."""
        geoset = self._get_geoset()
        geoset.AppendHybridShape(shape)
        return self._completed(shape, name, message, geoset)

    def _shape_area_mm2(self, shape: Any) -> float | None:
        """Area of a surface in mm2, or None when it cannot be measured.

        ``Measurable.Area`` answers in m2 (a 1600 mm2 face reads 0.0016) - the
        same unit trap as ``Volume`` in m3. It is ALSO the only number that can
        tell a real fill from the degenerate face this build builds when the
        boundary does not close (2026-11-09), so a failure to measure it is
        reported as "unknown", never as zero.
        """
        try:
            part = self.conn.get_active_part()
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            reference = part.CreateReferenceFromObject(shape)
            return float(spa.GetMeasurable(reference).Area) * 1e6
        except Exception:  # noqa: BLE001 - an unmeasurable shape is not a zero
            return None

    def _drop_element(self, shape: Any) -> None:
        """Delete an element this call created, best effort, leaving no trace."""
        try:
            selection = self.conn.active_document.Selection
            selection.Clear()
            selection.Add(shape)
            selection.Delete()
        except Exception:  # noqa: BLE001 - the caller is already being told
            pass
        try:
            self.conn.active_document.Selection.Clear()
        except Exception:  # noqa: BLE001
            pass

    def _name_gone(self, part: Any, name: str) -> bool:
        """Is ``name`` really out of the tree? False when the part cannot answer.

        Used right after a delete, because "I called delete" is not "it is gone".
        An unreadable answer counts as NOT gone: the cost of that mistake is a
        wrong claim that the part is clean, which is the mistake being fixed.
        """
        try:
            return part.FindObjectByName(str(name)) is None
        except Exception:  # noqa: BLE001 - unanswerable is not clean
            return False

    def _drop_probe(self, part: Any, shape: Any, name: str) -> bool:
        """Remove the throw-away first-pass projection; say whether it worked.

        ``name`` is passed in because a deleted COM object cannot be asked for its
        own name afterwards, and "I called delete" is not "it is gone".
        """
        self._drop_element(shape)
        if not name:
            return True
        return self._name_gone(part, name)

    def _free_name(self, part: Any, wanted: str) -> tuple[str, bool]:
        """``(name, verified)``: ``wanted``, or ``wanted.2`` / ``.3`` … if taken.

        Nothing in CATIA stops two elements from carrying the same name; this
        server used to produce them by assigning ``Name`` blindly, and a report
        then spent two hours on a join that kept failing after a rebuild it had
        already done (2026-11-03; measured: two elements named C_P, one delete
        removed one, the other C_P stayed and kept answering to that name).

        ``verified`` is False when ``FindObjectByName`` itself failed, in which
        case the caller has to say so: falling back to the requested name is the
        only thing that can be done, but it is also exactly the pre-0.3.52
        behaviour, so a silent fallback could recreate the duplicate this exists
        to prevent (raised by the 0.3.52 acceptance report, 2026-11-03).
        """
        candidate = wanted
        for index in range(2, 52):
            try:
                existing = part.FindObjectByName(candidate)
            except Exception:  # noqa: BLE001 - cannot tell, so take the caller's
                return candidate, False
            if existing is None:
                return candidate, True
            candidate = f"{wanted}.{index}"
        return candidate, True

    def _completed(self, shape: Any, name: str | None, message: str,
                   geoset: Any) -> dict[str, Any]:
        """Rename / update / refresh an element that is ALREADY in the geoset.

        ``_finish`` is ``AppendHybridShape`` + this. The split exists because an
        element that is already in a body cannot be appended a second time:
        CATIA answers "方法 AppendHybridShape 失败" (E_FAIL), not "already
        added".
        """
        part = self.conn.get_active_part()
        if name:
            wanted = str(name)
            unique, verified = self._free_name(part, wanted)
            shape.Name = unique
            if not verified:
                message += (
                    f" NOTE: the name could not be checked against the existing "
                    f"tree ({wanted} kept as given), so if another element already "
                    f"carries it the part now holds two with that name - CATIA "
                    f"allows it, and later calls by name are then ambiguous.")
            elif unique != wanted:
                # CATIA lets two elements share a name, and assigning Name does
                # not check. A tree with two "P_04_06" makes every later call by
                # name ambiguous: FindObjectByName returns one of them and
                # catia_delete_feature removes one of them, so a rebuild can look
                # like it did nothing (measured on B30 2026-11-03 - two elements
                # named C_P, one delete, one C_P left, and that is also the state
                # a report read as "delete + rebuild breaks the loft topology").
                # The acceptance report of the same day measured which one wins:
                # the OLD element keeps answering to the old name, deterministically
                # rather than at random, which is worth saying because a caller who
                # rebuilds and keeps the old name will keep getting the old element.
                message += (f" NOTE: the name '{wanted}' was already taken, so this "
                            f"element is '{unique}'. The element already holding "
                            f"'{wanted}' keeps that name and keeps answering to it, "
                            f"so a call by '{wanted}' still reaches the OLD element.")
        part.InWorkObject = shape
        self._safe_update(shape)
        # Whatever points this call turned coordinates into belong to this
        # element: record the pairing so catia_delete_feature can offer to take
        # them away too. CATIA has no reverse dependency query, and deleting a
        # spline leaves its points behind (measured 2026-11-03: six points stayed
        # after the spline was deleted).
        names = getattr(self, "_coordinate_point_names", None)
        if names:
            try:
                self.conn.note_owned(str(shape.Name), list(names))
            except Exception:  # noqa: BLE001 - bookkeeping, never the feature
                pass
            self._coordinate_point_names = []
        self.conn.refresh_display()
        # 0.3.202: GSD build tools used to answer in bare text, so a client got
        # no ok/code and structuredContent=None on success while a refusal came
        # back as an envelope. The 2026-12-23 acceptance report (P2, ten
        # versions open) counted 21 GSD tools outside the shared guard: its AST
        # walked one delegation level and `execute -> _finish -> _completed` is
        # two. One helper now returns the operation envelope for every builder;
        # the sentence stays in `message` unchanged.
        return operation_result(
            tool=self._current_tool or "unknown",
            ok=True,
            code="OK",
            message=f"{message} Element: '{shape.Name}' in geometrical set '{geoset.Name}'",
            modified=True,
            data={
                "element": str(shape.Name),
                "geometrical_set": str(geoset.Name),
            },
        )


    # ────────────────────────────────────────────────────────────
    # Geoset management
    # ────────────────────────────────────────────────────────────

    def _create_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        name = str(args.get("name", self.DEFAULT_GEOSET))
        parent_name = (args.get("parent") or "").strip() or None
        index = self._geoset_index(part)

        if parent_name:
            # Nested sets: without this, "create a set while another is active"
            # always landed at the root, so a set inside a set could not be
            # built at all - which made catia_set_visibility's recursive descent
            # (0.3.77) unreachable and untestable by any caller (reported
            # 2026-11-08, N5).
            matches = [item for item in index if str(item[0].Name) == parent_name]
            if not matches:
                available = [str(item[0].Name) for item in index]
                raise ArgumentRejected(
                    f"No geometrical set named '{parent_name}' to create '{name}' "
                    f"inside. Available: {available or 'none'}"
                )
            if len(matches) > 1:
                # Two sets can carry one name - this build does not enforce
                # uniqueness - and the old loop silently took the first, so
                # "create X inside OUTER" landed in an arbitrary branch of the
                # tree with no way to tell which (reported 2026-11-08, M1).
                # Numbered in catia_gsd_list_elements order, because two sets
                # with one name at the same depth are otherwise indistinguishable
                # in prose - the caller needs something to point at.
                where = ", ".join(
                    f"#{position} (depth {depth}"
                    + (f", inside '{parent}')" if parent else ", at the root)")
                    for position, (_hb, parent, depth)
                    in enumerate(matches, 1))
                raise CodedError(
                    f"'{parent_name}' is ambiguous: {len(matches)} geometrical sets "
                    f"carry that name ({where}). Nothing was created. Rename one of "
                    "them (there is no rename tool for a geometrical set - delete and "
                    "re-create the empty one), then repeat.",
                    code="GEOSET_AMBIGUOUS",
                    stage="validate",
                    modified=False,
                    data={"name": parent_name, "matches": [
                        {"parent": parent, "depth": depth}
                        for _hb, parent, depth in matches]},
                )
            parent = matches[0][0]
            try:
                hb = parent.HybridBodies.Add()
            except Exception as error:  # noqa: BLE001 - the nesting is refused
                raise PreconditionRejected(
                    f"CATIA refused to create a geometrical set inside "
                    f"'{parent_name}' ({str(error).splitlines()[0][:120]}). The "
                    "set was not created; the tree holds no nesting support on "
                    "this build for that parent."
                ) from error
        else:
            hb = part.HybridBodies.Add()
        # Checked across the WHOLE part, nested sets included: a duplicate name
        # is what makes a later Item(name) silent-wrong, and the tree does not
        # stop a caller from creating one (measured in the 2026-11-08 report:
        # two sets called OUTER, and set_visibility hid both while gsd_spline
        # drew into one of them).
        name, rename_note = self._unique_geoset_name(
            [str(item[0].Name) for item in index], name)
        hb.Name = name
        self._active_geoset_name = str(hb.Name)
        self._active_geoset_doc = self._doc_name()
        try:
            part.Update()
        except Exception:
            pass
        where = f" inside '{parent_name}'" if parent_name else " at the root of the part"
        return (f"Geometrical set '{hb.Name}' created{where} and set as active."
                + rename_note
                + (" A set inside a set is what catia_set_visibility recurses "
                   "into; a set holding only curves will NOT show up in a mesh "
                   "bounding box, because a curve cannot be triangulated - use a "
                   "surface to test visibility in the envelope."
                   if parent_name else ""))

    def _set_active_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        name = args["name"]
        index = self._geoset_index(part)

        matches = [item for item in index if str(item[0].Name) == name]
        if len(matches) == 1:
            _hb, parent, depth = matches[0]
            self._active_geoset_name = name
            self._active_geoset_doc = self._doc_name()
            where = (f"depth {depth}" if depth else "at the root of the part")
            if parent:
                where += f", inside '{parent}'"
            return f"Active geometrical set: '{name}' ({where})."
        if len(matches) > 1:
            # Answering "Active geometrical set: 'OUTER'" while silently picking
            # the first of two was the reported half of M1: catia_set_visibility
            # hid BOTH, so the caller had every reason to think one set was meant.
            where = ", ".join(
                f"#{position} (depth {depth}"
                + (f", inside '{parent}')" if parent else ", at the root)")
                for position, (_hb, parent, depth) in enumerate(matches, 1))
            raise CodedError(
                f"Cannot make '{name}' active: {len(matches)} geometrical sets carry "
                f"that name ({where}), and Collection.Item(name) would answer the "
                "first one without saying so. Nothing was changed. Delete the empty "
                "duplicate (or use the set that is already active) and repeat.",
                code="GEOSET_AMBIGUOUS",
                stage="validate",
                modified=False,
                data={"name": name, "matches": [
                    {"parent": parent, "depth": depth}
                    for _hb, parent, depth in matches]},
            )

        available = [str(item[0].Name) for item in index]
        raise ArgumentRejected(
            f"Geometrical set '{name}' not found. Available: {available or 'none'}"
        )

    def _list_elements(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()

        result: dict[str, Any] = {
            "active_geoset": self._active_geoset_name,
            "geometrical_sets": [],
            "body_sketches": [],
        }

        for position, (hb, parent, depth) in enumerate(self._geoset_index(part), 1):
            shapes = []
            try:
                hs = hb.HybridShapes
                for i in range(1, hs.Count + 1):
                    shapes.append(hs.Item(i).Name)
            except Exception:
                pass
            sketches = []
            try:
                sk = hb.HybridSketches
                for i in range(1, sk.Count + 1):
                    sketches.append(sk.Item(i).Name)
            except Exception:
                pass
            # parent/depth: without them a set created inside another came back
            # flat beside it, so the ONE thing catia_gsd_create_geoset(parent=)
            # promises could not be verified by the caller - and two sets with
            # the same name could not be told apart at all (reported 2026-11-08,
            # M2).
            result["geometrical_sets"].append(
                {"index": position, "name": str(hb.Name), "parent": parent,
                 "depth": depth, "elements": shapes, "sketches": sketches}
            )

        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            try:
                for j in range(1, body.Sketches.Count + 1):
                    result["body_sketches"].append(
                        {"body": body.Name, "sketch": body.Sketches.Item(j).Name}
                    )
            except Exception:
                pass

        return json.dumps(result, indent=2, ensure_ascii=False)

    # ────────────────────────────────────────────────────────────
    # Wireframe
    # ────────────────────────────────────────────────────────────

    def _point(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        x, y, z = args["x"], args["y"], args["z"]
        point = self._factory().AddNewPointCoord(x, y, z)
        return self._finish(point, args.get("name"), f"3D point created at ({x}, {y}, {z}) mm.")

    def _line(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        # One context lookup for both points, same as catia_gsd_spline: the
        # per-point ActiveDocument round trip was 90 % of a spline's build time
        # (measured on B30 2026-11-03).
        ref1, ref2 = self._point_refs([args["point1"], args["point2"]])
        line = self._factory().AddNewLinePtPt(ref1, ref2)
        return self._finish(line, args.get("name"), "3D line created between two points.")

    def _plane_offset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        base_ref = self._ref(args["base_plane"])
        offset = args["offset"]
        reverse = args.get("reverse", False)
        plane = self._factory().AddNewPlaneOffset(base_ref, offset, reverse)
        return self._finish(
            plane, args.get("name"),
            f"Offset plane created: {offset} mm from '{args['base_plane']}'"
            f"{' (reversed)' if reverse else ''}.",
        )

    def _plane_3points(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1, ref2, ref3 = self._point_refs(
            [args["point1"], args["point2"], args["point3"]])
        plane = self._factory().AddNewPlane3Points(ref1, ref2, ref3)
        return self._finish(plane, args.get("name"), "Plane created through 3 points.")

    _MAIN_PLANES = {"xy": "PlaneXY", "yx": "PlaneXY",
                    "yz": "PlaneYZ", "zy": "PlaneYZ",
                    "zx": "PlaneZX", "xz": "PlaneZX"}

    def _plane_ref(self, spec: str) -> tuple[Any, str]:
        """``(reference, label)`` for a reference plane or a named plane element.

        A string is either one of the three main planes or the name of a planar
        element in the tree — the same two forms ``catia_create_sketch`` takes,
        so a plane built by this tool can be fed straight back in.
        """
        key = str(spec).strip().lower()
        part = self.conn.get_active_part()
        attribute = self._MAIN_PLANES.get(key)
        if attribute is not None:
            return (part.CreateReferenceFromObject(
                getattr(part.OriginElements, attribute)), f"the {key} main plane")
        return self._ref(str(spec)), f"'{spec}'"

    def _plane_angle(self, args: dict[str, Any]) -> str:
        """A datum plane rotated about an axis — ``AddNewPlaneAngle``.

        The tutorial step this exists for ("新建两个基准面，角度取 36.00°") is the
        general way to take one 1/N sector of a revolved part, and before 0.3.84
        the only substitute was a hand-computed frame: three vectors to recompute
        whenever the angle changed, and a hidden temporary element instead of a
        reusable tree node.

        Measured on B30 2026-11-09 (scripts/b30_v0384_planeangles.py,
        _final.py), because the call has one trap that costs a whole session if
        it is not known:

          * THE AXIS HAS TO LIE IN THE REFERENCE PLANE. Rotating the XY plane
            about Z is a rotation of a plane about its own normal: the plane does
            not move, and CATIA does not say "degenerate" - ``UpdateObject``
            fails with a generic E_FAIL, which reads like a bad argument. Eight
            call shapes were refused that way before the geometry was blamed
            instead of the arguments.
          * The angle is in DEGREES. 72 landed 0.0000 mm from a point at 72
            degrees on the rotated plane; 1.2566 (the same angle in radians) put
            the plane 0.1355 mm away, i.e. it was read as 1.2566 degrees.
          * ``orientation`` made no difference on that geometry (0 and 1 and -1
            all produced the same plane), so it is passed through rather than
            interpreted.
        """
        self.conn.ensure_connected()
        angle = float(args["angle"])
        if abs(angle) < 1e-9:
            raise ArgumentOutOfRange(
                f"angle must be non-zero; got {angle}. A plane rotated by 0 "
                "degrees is the reference plane itself.")
        plane_ref, plane_label = self._plane_ref(str(args["plane"]))
        axis_ref, axis_note = self._axis_ref(args["axis"], "PlaneAngle")
        orientation = int(args.get("orientation", 0))

        plane = self._factory().AddNewPlaneAngle(plane_ref, axis_ref,
                                                angle, orientation)
        try:
            reply = self._finish(
                plane, args.get("name"),
                f"Datum plane created {angle:g} degrees from {plane_label} about "
                f"the axis given{axis_note}. This is a TREE ELEMENT, so it can be "
                "referenced by later sketches and features - unlike a frame "
                "sketch, which carries no name and cannot be picked.",
            )
        except RuntimeError as error:
            raise PreconditionRejected(
                f"CATIA rejected the {angle:g}-degree plane from {plane_label} "
                f"({str(error).splitlines()[0][:120]}). The plane was removed "
                "from the tree again. The one cause measured on B30 is "
                "GEOMETRY, not the arguments: the rotation axis has to LIE IN "
                "the reference plane. Rotating a plane about its own normal "
                "does not move it, and this build answers with a generic "
                "failure rather than 'degenerate'. For the usual case - a "
                "sector of a revolved part - pass a plane and an axis that "
                "share a direction, e.g. plane='yz' with axis='z', or "
                "plane='zx' with axis='x'.",
                code="PLANE_ANGLE_REJECTED", stage="execute",
            ) from error
        remembered = self._remember_plane_angle(plane, args, angle)
        reply["message"] += remembered
        return reply

    def _remember_plane_angle(self, shape: Any, args: dict[str, Any],
                              angle: float) -> str:
        """Remember the rotation this plane was built from, so a sketch on it can
        be placed in 3D later.

        The plane's own frame cannot be read back on this build: a typeinfo dump
        of ``HybridShapePlaneAngle`` (44 members, 2026-11-09) shows
        ``GetFirstAxis`` / ``GetSecondAxis`` / ``GetPosition`` / ``GetOrigin``,
        and every one of them answers 「方法 … 失败」 because they take by-ref
        out-parameters - the same wall as ``Sketch.GetAbsoluteAxisData``. What IS
        readable is what it was built from, so that is recorded: the reference
        plane's frame rotated about this axis by this angle. Callers that publish
        coordinates check that claim against a measurement before trusting it
        (``_verify_frame``), because a reconstruction is not a reading.
        """
        base = str(args.get("plane", "")).strip().lower()
        axis = str(args.get("axis", "")).strip().lower()
        if base not in ("xy", "yz", "zx") or axis not in ORIGIN_AXIS:
            return (" The sketch-frame record for this plane is NOT available: "
                    "its reference has to be one of xy/yz/zx and its axis one of "
                    "'x'/'y'/'z' for the frame to be reconstructible, so a sketch "
                    "drawn on it will refuse to give global coordinates.")
        try:
            name = str(shape.Name)
        except Exception:  # noqa: BLE001 - no name, nothing to key on
            return ""
        store = getattr(self.conn, "datum_plane_angles", None)
        if store is None:
            store = {}
            self.conn.datum_plane_angles = store
        store[name] = {"base": base, "axis": list(ORIGIN_AXIS[axis]),
                       "angle": float(angle), "axis_name": axis}
        return (f" Its frame is recorded as the {base} plane rotated {angle:g} "
                f"degrees about {axis}, so a sketch drawn on it can be turned "
                "back into global XYZ (checked against a measurement when it is "
                "used).")

    _CLOSE_EPS = 1e-6

    @staticmethod
    def _as_xyz(spec: Any) -> list[float] | None:
        """``[x, y, z]`` as floats, or None when the point is named, not given."""
        if not isinstance(spec, (list, tuple)) or len(spec) != 3:
            return None
        try:
            return [float(value) for value in spec]
        except (TypeError, ValueError):
            return None

    #: A section file is read whole into memory, so it has a ceiling. 8 MB is
    #: roughly 400 000 points - far past any loft chain - and small enough that a
    #: wrong path pointing at a video fails in a second instead of hanging.
    _SPLINE_FILE_MAX_BYTES = 8 * 1024 * 1024
    _SPLINE_FILE_SUFFIXES = (".json", ".csv", ".txt")

    @classmethod
    def _entries_from_file(cls, path: Any) -> tuple[list[Any], str]:
        """Read ``catia_gsd_splines`` entries from a JSON or CSV file.

        Asked for by the 2026-11-13 report (P1-4): 17 sections and 380 coordinates
        had to be pasted into one tool call, and a 15-section flare body was
        1 440 more. The coordinates are the caller's own data, so the file has to
        be readable, and the FORMAT has to be stated rather than guessed - an
        ambiguous section file is exactly the kind of thing that produces a
        plausible solid with the wrong profile.

        Two formats, both reduced to the same entries list and then put through
        the same validation as inline ``entries`` (unknown keys, repeated names,
        a repeated closing point) - so nothing here can accept what the inline
        form rejects.

        JSON, either shape::

            {"entries": [{"name": "S01", "points": [[0, 0, 0], ...], "closed": true}]}
            [{"name": "S01", "points": [[0, 0, 0], ...]}]
            [[[0, 0, 0], [10, 0, 0]], ...]     # bare point lists are wrapped

        CSV, one point per row, blank line between sections, ``#`` starts a
        comment. Three columns are ``x,y,z``; four are ``name,x,y,z`` and a run of
        rows sharing a name is one section::

            # handle dome, 3 stations
            S01, 0, 0, 0
            S01, 10, 0, 0
            <blank>
            S02, 0, 0, 30
            S02, 12, 0, 30

        A section is CLOSED when its last point repeats its first, or when the
        file carries a ``# closed`` line (``# closed: false`` turns it off again).
        CSV has no boolean column, and a ring read as an open spline lofts to
        nothing - that is how this rule came to exist.
        """
        text_path = os.path.abspath(os.fspath(path))
        if not os.path.isfile(text_path):
            raise ArgumentRejected(
                f"source_file '{text_path}' does not exist. Nothing was created.",
                code="FILE_NOT_FOUND", stage="validate")
        suffix = os.path.splitext(text_path)[1].lower()
        if suffix not in cls._SPLINE_FILE_SUFFIXES:
            raise ArgumentRejected(
                f"source_file must be one of "
                f"{', '.join(cls._SPLINE_FILE_SUFFIXES)}; got '{suffix or 'no suffix'}'. "
                "Nothing was created.", code="UNSUPPORTED_FILE", stage="validate")
        size = os.path.getsize(text_path)
        if size > cls._SPLINE_FILE_MAX_BYTES:
            raise ArgumentOutOfRange(
                f"source_file is {size} bytes; the limit is "
                f"{cls._SPLINE_FILE_MAX_BYTES}. That is far more points than any "
                "section chain needs. Nothing was created.",
                code="FILE_TOO_LARGE", stage="validate")
        try:
            with open(text_path, "r", encoding="utf-8-sig") as handle:
                text = handle.read()
        except OSError as error:
            raise PreconditionRejected(
                f"source_file '{text_path}' could not be read: "
                f"{str(error).splitlines()[0][:120]}. Nothing was created.",
                code="FILE_UNREADABLE", stage="validate") from error

        if suffix == ".json":
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as error:
                raise ArgumentRejected(
                    f"source_file '{text_path}' is not valid JSON: {error.msg} at "
                    f"line {error.lineno} column {error.colno}. Nothing was created.",
                    code="BAD_FILE", stage="validate") from error
            raw = payload.get("entries") if isinstance(payload, dict) else payload
            if not isinstance(raw, list) or not raw:
                raise ArgumentRejected(
                    f"source_file '{text_path}' holds no entries: a JSON object "
                    "needs an 'entries' list, or the file must be the list itself. "
                    "Nothing was created.", code="BAD_FILE", stage="validate")

            def is_point(value: Any) -> bool:
                return (isinstance(value, (list, tuple)) and len(value) == 3
                        and all(isinstance(item, (int, float))
                                and not isinstance(item, bool) for item in value))

            # [[0,0,0],[5,0,0]] is ambiguous on its face: one section of two
            # points, or two sections of one point each. The SHAPE decides - a
            # list whose elements are all points is ONE section - so the
            # unambiguous way to write two sections is one more level of nesting.
            # Guessing the other way would turn a 12-point ring into 12 splines
            # and still answer ok.
            if all(is_point(item) for item in raw):
                return ([{"points": list(raw)}],
                        f"read 1 section from '{text_path}' (JSON, one bare point list)")
            entries: list[Any] = []
            for index, item in enumerate(raw, start=1):
                if isinstance(item, list):
                    entries.append({"points": item})
                elif isinstance(item, dict):
                    entries.append(item)
                else:
                    raise ArgumentRejected(
                        f"source_file entry {index} is {type(item).__name__}; "
                        "each entry must be an object or a bare list of points. "
                        "Nothing was created.", code="BAD_FILE", stage="validate")
            return entries, f"read {len(entries)} entries from '{text_path}' (JSON)"

        # CSV: a run of rows with the same name is one section, and a blank line
        # closes one whatever its name - so both named groups and unnamed blocks
        # work without a header deciding which mode you are in.
        #
        # CLOSED, because a section usually is and CSV has no boolean column: a
        # section whose LAST point repeats its FIRST is marked closed (catia_
        # gsd_splines then drops the repeat and says so), and a '# closed' line
        # marks every section closed without the repeat. Without one of these a
        # CSV ring builds as an OPEN spline, which lofts to nothing - measured on
        # B30 2026-11-14: three 18-point rings read as "18 point(s), open", and
        # catia_solid_loft refused the chain.
        entries = []
        file_closed = False
        current: dict[str, Any] = {"name": None, "points": []}

        def close_current() -> None:
            points = current["points"]
            if not points:
                return
            repeats = (len(points) >= 3
                       and all(abs(a - b) <= 1e-9
                               for a, b in zip(points[0], points[-1])))
            entry: dict[str, Any] = {"points": points}
            if current["name"]:
                entry["name"] = current["name"]
            if file_closed or repeats:
                entry["closed"] = True
            entries.append(entry)

        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                close_current()
                current = {"name": None, "points": []}
                continue
            if stripped.startswith("#"):
                lowered = stripped.lstrip("#").strip().lower()
                if lowered.startswith("closed"):
                    value = (lowered.split(":", 1)[1].strip()
                             if ":" in lowered else "")
                    file_closed = value not in ("false", "0", "no", "off")
                close_current()
                current = {"name": None, "points": []}
                continue
            parts = [part.strip() for part in stripped.split(",")]
            if len(parts) == 3:
                name, coords = None, parts
            elif len(parts) == 4:
                name, coords = (parts[0] or None), parts[1:]
            else:
                raise ArgumentRejected(
                    f"source_file line {lineno} has {len(parts)} column(s); a CSV "
                    "row is 'x,y,z' or 'name,x,y,z'. Nothing was created.",
                    code="BAD_FILE", stage="validate")
            try:
                point = [float(value) for value in coords]
            except ValueError as error:
                raise ArgumentRejected(
                    f"source_file line {lineno} is not numeric: {coords!r}. "
                    "Nothing was created.", code="BAD_FILE", stage="validate") from error
            if current["points"] and name and current["name"] != name:
                close_current()
                current = {"name": None, "points": []}
            if name and not current["name"]:
                current["name"] = name
            current["points"].append(point)
        close_current()
        if not entries:
            raise ArgumentRejected(
                f"source_file '{text_path}' holds no coordinate rows. Nothing was "
                "created.", code="BAD_FILE", stage="validate")
        closed_count = sum(1 for entry in entries if entry.get("closed"))
        return entries, (f"read {len(entries)} sections from '{text_path}' (CSV"
                         + (f", {closed_count} closed" if closed_count else "")
                         + ")")

    #: The keys one entry of catia_gsd_splines may carry - exactly the arguments
    #: catia_gsd_spline takes, so the batch cannot grow a private vocabulary.
    _SPLINE_ENTRY_KEYS = ("name", "points", "element", "closed", "create_points")

    def _splines(self, args: dict[str, Any]) -> str:
        """N independent splines, one per entry - the loop, with the checks.

        Asked for by the 0.3.120 acceptance report (P2-3): its 17-section handle
        dome was 17 calls and 380 hand-fed coordinates. This is not a new CATIA
        capability and does not pretend to be one: every entry goes through
        ``_spline`` itself, so a section this call accepts is a section that call
        accepts.

        Two things are deliberately NOT batched into silence:

        * a closed ring whose last point repeats the first loses that repeat (a
          closed spline already joins back), and the count is reported - a
          21-point ring silently built from 20 points is the kind of difference
          that only shows up in a volume;
        * a mid-chain refusal does not roll back. Deleting a coordinate spline
          leaves its points behind (measured on B30 2026-11-03: six points stayed
          after the spline went), so a rollback trades a named partial chain for
          unnamed clutter. The error carries what exists and what failed instead.
        """
        source = args.get("source_file")
        file_note = ""
        if source and args.get("entries"):
            raise ArgumentRejected(
                "Pass 'entries' or 'source_file', not both - which one wins would "
                "be a coin toss, and the losing one would look like it was used. "
                "Nothing was created.", code="ENTRIES_OR_FILE",
                stage="validate")
        if source:
            entries, file_note = self._entries_from_file(source)
        else:
            entries = args.get("entries")
        if not isinstance(entries, (list, tuple)) or not entries:
            raise ArgumentRejected(
                "'entries' must be a non-empty list, one object per spline: "
                "{name?, points?|element?, closed?, create_points?} - or pass "
                "'source_file' (JSON or CSV) instead. Nothing was created.",
                code="ENTRIES_REQUIRED", stage="validate")

        # EVERY ENTRY IS CHECKED BEFORE ANY CURVE IS BUILT. A typo in entry 12
        # would otherwise cost eleven splines and a partial-failure report, when
        # what the caller needs to read is which entry is wrong.
        cleaned: list[dict[str, Any]] = []
        names: set[str] = set()
        for index, entry in enumerate(entries, start=1):
            where = f"entry {index}"
            if not isinstance(entry, dict):
                raise ArgumentRejected(
                    f"{where} must be an object like "
                    '{"name": "S01", "points": [[0,0,0], ...], "closed": true}; '
                    f"got {entry!r}. Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            unknown = sorted(set(entry) - set(self._SPLINE_ENTRY_KEYS))
            if unknown:
                raise ArgumentRejected(
                    f"{where} carries key(s) {', '.join(unknown)} that "
                    "catia_gsd_splines does not take. Allowed: "
                    + ", ".join(self._SPLINE_ENTRY_KEYS)
                    + ". Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            points = entry.get("points")
            element = entry.get("element")
            if bool(points) == bool(element):
                raise ArgumentRejected(
                    f"{where} needs exactly one of 'points' or 'element'; got "
                    + ("neither" if not points and not element else "both")
                    + ". Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            closed = bool(entry.get("closed", False))
            name = entry.get("name")
            if name is not None:
                name = str(name)
                if name in names:
                    raise ArgumentRejected(
                        f"{where} reuses the name '{name}' - two elements with one "
                        "name make every later call by name ambiguous, and the "
                        "build would silently rename the second. Nothing was "
                        "created.", code="NAME_REPEATED", stage="validate")
                names.add(name)
            effective = list(points or [])
            dropped = 0
            if points and closed:
                effective, _note = self._drop_closing_point(list(points))
                dropped = len(points) - len(effective)
            if points and len(effective) < 2:
                raise ArgumentRejected(
                    f"{where} has {len(effective)} usable point(s) left; a spline "
                    "needs at least two. Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            cleaned.append({
                "index": index, "name": name, "element": element,
                "points": effective, "closed": closed,
                "create_points": bool(entry.get("create_points", False)),
                "dropped": dropped, "sent": len(points or []),
            })

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        made: list[dict[str, Any]] = []
        failed: tuple[dict[str, Any], Exception] | None = None
        for item in cleaned:
            call: dict[str, Any] = {"closed": item["closed"],
                                    "create_points": item["create_points"]}
            if item["element"]:
                call["element"] = item["element"]
            else:
                call["points"] = item["points"]
            if item["name"]:
                call["name"] = item["name"]
            try:
                self._spline(call)
            except Exception as error:  # noqa: BLE001 - reported with the partial
                failed = (item, error)
                break
            made.append(item)

        def exists(name: str | None) -> bool | None:
            if not name:
                return None
            try:
                return part.FindObjectByName(name) is not None
            except Exception:  # noqa: BLE001 - unreadable is not "gone"
                return None

        for item in made:
            item["in_tree"] = exists(item["name"])

        def describe(item: dict[str, Any]) -> str:
            shape = "closed" if item["closed"] else "open"
            if item["points"]:
                body = f"{len(item['points'])} point(s), {shape}"
            else:
                body = f"from '{item['element']}', {shape}"
            label = f"'{item['name']}'" if item["name"] else f"entry {item['index']}"
            return f"{label} ({body})"

        listing = ", ".join(describe(item) for item in made)
        verified = [item for item in made if item.get("in_tree")]
        missing = [item for item in made if item.get("in_tree") is False]
        checks = (
            f" All {len(verified)} are in the tree by name after the update."
            if made and len(verified) == len(made) else
            f" {len(verified)} of {len(made)} could be found in the tree by name"
            + (f"; MISSING: {', '.join(describe(item) for item in missing)}"
               if missing else
               "; the rest have no name to look up, so their presence was not "
               "verified"))
        dropped = sum(item["dropped"] for item in made)
        drop_note = (
            f" {dropped} closing point(s) that repeated their first point were "
            "dropped - a closed spline already joins back to its start, and the "
            "repeat makes CATIA refuse the whole curve." if dropped else "")
        points_note = ""
        if any(item["points"] for item in made) and not any(
                item["create_points"] for item in made):
            points_note = (" Coordinates did not become tree elements: each spline "
                           "references its points and the part saves them, but the "
                           "set lists one element per curve (create_points=true "
                           "changes that per entry). Because they are NOT tree "
                           "features, deleting the spline later leaves nothing "
                           "behind - measured on B30 2026-11-16, six coordinates, "
                           "one element, and 0 after the curve was deleted - so "
                           "cascade=true has nothing to remove in this case.")

        if failed is not None:
            item, error = failed
            code = getattr(error, "code", "") or "SPLINE_FAILED"
            raise CodedError(
                f"Built {len(made)} of {len(cleaned)} spline(s): {listing or 'none'}"
                f".{checks} Entry {item['index']}"
                + (f" ('{item['name']}')" if item["name"] else "")
                + f" was refused: {str(error).splitlines()[0][:220]} "
                "NOTHING WAS ROLLED BACK, on purpose: deleting a coordinate spline "
                "leaves its points behind (measured on B30 2026-11-03, six points "
                "after the spline went), so the curves that exist are kept and "
                "named. Fix that entry and call again for it, or remove the built "
                "ones with catia_delete_feature.",
                code="SPLINES_PARTIAL", stage="execute", modified=bool(made),
                data={"created": [item["name"] or item["index"] for item in made],
                      "failed_entry": item["index"],
                      "failed_name": item["name"],
                      "failed_code": code},
                next_actions=[
                    "Fix the named entry and pass it alone (one entry is a legal "
                    "list), then continue with the rest",
                    "Or delete the built curves by name with catia_delete_feature "
                    "before rebuilding the chain from scratch",
                ]) from error

        return (
            (file_note + ". " if file_note else "")
            + f"Built {len(made)} spline(s) in one call: {listing}.{checks}"
            f"{drop_note}{points_note} NEXT: catia_solid_loft(sections=[...]) takes "
            "them as the section chain.")

    def _drop_closing_point(self, points: list[Any]) -> tuple[list[Any], str]:
        """Remove a trailing repeat of the first point from a CLOSED spline.

        Closing a ring is the intuitive thing to do and it is wrong here: the
        spline's own ``SetClosing(1)`` already joins the last point to the
        first, so repeating the start makes the curve pass through one point
        twice and CATIA refuses the WHOLE spline. It does not say "duplicate
        point" either - it raises a generic invalid-parameter error, which
        reads like "your coordinates are bad" and sends you counting decimals
        (reported 2026-11-04: a hand-built ten-point section, written the
        obvious way, was rejected until the repeat came out).
        """
        if len(points) < 4:
            return points, ""
        first = self._as_xyz(points[0])
        last = self._as_xyz(points[-1])
        if first is None or last is None:
            return points, ""
        if max(abs(a - b) for a, b in zip(first, last)) > self._CLOSE_EPS:
            return points, ""
        kept = list(points[:-1])
        return kept, (
            f" The last point you gave repeats the first to within "
            f"{self._CLOSE_EPS:g} mm and was dropped: a closed spline already "
            f"joins back to its start, and keeping the repeat makes CATIA refuse "
            f"the whole spline. {len(points)} points in, {len(kept)} on the curve."
        )

    def _spline(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        element = args.get("element")
        closed = bool(args.get("closed", False))
        # Coordinates become Point FEATURES by default when the caller asks for
        # it, and tree-less otherwise. See _point_refs for the save/reopen
        # measurement that makes the default safe.
        in_tree = bool(args.get("create_points", False))
        self._coordinate_points = 0

        if element and args.get("points"):
            raise ArgumentRejected(
                "Pass either 'points' or 'element', not both: 'element' takes the "
                "corners of a sketch this server drew, 'points' takes them from you."
            )
        if element:
            coords, note = self._outline_points(str(element), closed)
            refs = self._point_refs(coords, in_tree)
            count = len(coords)
        else:
            points = args.get("points")
            if not points:
                raise ArgumentRejected(
                    "catia_gsd_spline needs 'points' (element names or [x, y, z]) "
                    "or 'element' (a sketch whose outline this server drew)."
                )
            closing_note = ""
            if closed:
                points, closing_note = self._drop_closing_point(points)
            refs = self._point_refs(points, in_tree)
            count = len(points)
            note = closing_note

        spline = self._factory().AddNewSpline()
        for ref in refs:
            spline.AddPoint(ref)
        if closed:
            spline.SetClosing(1)

        # A spline holds REFERENCES to points. With create_points=false those
        # points are objects the part saves but does not list, which is the
        # difference between "one sweep" and a geometrical set holding 636
        # elements that takes 21+ minutes to delete one by one (reported
        # 2026-11-03 across two rounds, with 636 points for ten sections).
        created = self._coordinate_points
        if created and in_tree:
            points_note = (
                f" {created} of them were coordinate lists, and each one is a separate "
                f"Point feature in the geometrical set (create_points=true): expect "
                f"{created} extra tree elements."
            )
        elif created:
            points_note = (
                f" {created} of them were coordinate lists and did NOT become tree "
                f"elements: the spline references them and the part saves them, but "
                f"the geometrical set lists one element (this spline). Pass "
                f"create_points=true if you want the Point features visible."
            )
        else:
            points_note = ""
        text = self._finish(
            spline, args.get("name"),
            f"3D spline created through {count} points"
            f"{' (closed)' if closed else ''}.{note}{points_note}",
        )
        # 0.3.204 (2026-12-23 report A1): remember whether a CLOSED spline's
        # through-point loop is convex, so an extrusion of it can be flagged at
        # split time. CATIA offers no reverse dependency query, so the creator
        # is the only one that knows which spline an extrusion came from.
        if closed:
            sample = coords if element else points
            self._note_gsd_shape(
                self._result_element_name(text, args.get("name")),
                {"kind": "spline", "closed": True,
                 "convex": self._closed_points_convex(sample),
                 "point_count": count})

        # AFTER the build, because the measurement is taken against the finished
        # curve: midpoints of the ORIGINAL sides, which is where an interpolating
        # spline bulges, plus three corners it must pass through (the calibration
        # reading). Only for 'element' - a caller who typed 'points' already knows
        # what they typed.
        if (element and closed and len(coords) >= 3
                and args.get("deviation", True)):
            midpoints, calibration = fidelity.outline_probes(coords)
            try:
                summary = fidelity.probe_points(self.conn, spline, midpoints,
                                                calibration)
            except Exception as error:  # noqa: BLE001 - reported, not raised
                summary = {"error": str(error).splitlines()[0][:140],
                           "samples": 0}
            text["message"] += fidelity.deviation_sentence(
                summary,
                remedy="pass the corners as 'points' and measure them yourself")
        return text

    # Matching tolerance when chaining a sketch's lines back into a loop.
    # The recorded numbers are the caller's own, so they agree exactly; the
    # slack is for CATIA snapping a typed endpoint onto an existing point.
    _LOOP_TOL = 1e-3

    def _outline_points(self, name: str, closed: bool
                        ) -> tuple[list[list[float]], str]:
        """Global coordinates of a sketch's outline corners, in loop order.

        Exists because a loft section is ONE curve and a polygon outline is
        several: ``catia_sketch_rectangle`` is four curves, so it cannot be
        lofted, and neither can the Extract of it (measured on B30 2026-10-25).
        The way through is a curve through the same corners, which needs their
        coordinates - and a sketch cannot give them back, because a CATIA
        Point2D exposes no readable X/Y through automation. So the corners come
        from what this server drew, and the sketch's placement turns them into
        global XYZ.
        """
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - no document, no record either
            document = "?"
        # A rebuild records the outline under the NEW name and keeps the old
        # record, so both keys can hit; the alias covers the case where only the
        # new one does (reported 2026-10-28: gsd_spline(element='草图.2') said
        # "No outline recorded" while pad and get_geometry both resolved it).
        alias = self._sketch_alias(name)
        recorded = outlines.get(f"{document}::{name}")
        if not recorded and alias and alias != name:
            recorded = outlines.get(f"{document}::{alias}")
        if not recorded:
            raise ArgumentRejected(
                f"No outline recorded for sketch '{name}' in '{document}'. This "
                "server remembers the outlines it drew in THIS session and THIS "
                "document - reopening a file does not restore them, and a sketch "
                "drawn in CATIA's own UI never had one. Pass the corners as "
                "'points' instead, or draw the outline again in this session. "
                "(Falling back to the sketch's own geometry is not possible: a "
                "CATIA Point2D exposes no readable X/Y through automation, which "
                "is why the numbers are remembered at drawing time.)"
                + (f" ('{name}' was re-created as '{alias}' after a rollback; no "
                   "outline was recorded for either name.)" if alias else "")
            )
        if not self._sketch_exists(name):
            raise ArgumentRejected(
                f"Sketch '{name}' is not in '{document}', although this session "
                "drew an outline under that name - the sketch was renamed or "
                "deleted. Run catia_list_features and read its 'sketches' array "
                "(each entry lists the aliases a rebuild gave it), or pass "
                "'points'."
                + (f" '{name}' was re-created as '{alias}', which is not in the "
                   "tree either." if alias and alias != name else "")
            )
        placement = recorded.get("placement")
        if not placement:
            raise ArgumentRejected(
                f"'{name}' has no recorded frame here, so its 2D coordinates "
                "cannot be turned into global XYZ. This covers three cases and "
                "they need different answers: (a) the sketch sits on a FACE - "
                "the frame of a face cannot be read back on this build, so "
                "rebuild on an offset datum plane; (b) the sketch sits on a datum "
                "plane BY NAME (catia_gsd_plane_offset / _plane_angle / "
                "_3points and so on) - the plane exists and is correct, but this "
                "server only carries a frame for the three main planes, and "
                "CATIA's own Sketch.GetAbsoluteAxisData needs an out-array that "
                "pywin32's late binding cannot deliver (the same wall as "
                "Measurable.GetPoint). One exception since 0.3.87: a plane built "
                "by catia_gsd_plane_angle IN THIS SESSION does carry a frame, "
                "reconstructed from its rotation (reference plane xy/yz/zx plus "
                "axis 'x'/'y'/'z') and checked against a measured distance before "
                "any coordinate is handed over; a plane that came from disk, or "
                "one rotated about a NAMED element, still has none. (c) the sketch "
                "was made in an earlier session, when nothing was recorded. "
                "WHAT TO DO INSTEAD for (b): the placement is checkable without "
                "reading it back - catia_measure_distance between the copy and "
                "the original equals the chord between the two support planes, "
                "which is computable (a copy onto a plane rotated by A degrees "
                "moves a point at radius r by 2*r*sin(A/2); measured 2026-11-09: "
                "7.0534 mm against 7.053 for r=6 at 72 degrees). Or pass the "
                "corners as 'points' explicitly, which needs no frame at all."
            )

        try:
            loop = self._chain_outline(recorded.get("elements") or [], name)
        except ArgumentRejected as error:
            # A sketch that already holds a SPLINE is one curve, so wrapping it
            # in a 3D spline is refused - correctly, and that refusal used to be
            # the end of the road: gsd_spline(element=...) was the only readback
            # this server had, and the tutorial's sections are exactly the
            # single-spline sketches. The frame is already reconstructed by this
            # point, so hand the coordinates over WITH the refusal instead of
            # keeping them to ourselves (2026-11-09 report, §4.1).
            world = self._recorded_spline_points(recorded, placement)
            if not world:
                raise
            listed = "; ".join("(%g, %g, %g)" % tuple(round(c, 4) for c in point)
                               for point in world[:8])
            more = (f" and {len(world) - 8} more" if len(world) > 8 else "")
            raise ArgumentRejected(
                f"{error} Its points, in global XYZ, so the placement can be "
                f"checked without building anything: {listed}{more} mm "
                f"(frame{self._placement_note(placement)}). Nothing was created."
                + self._verify_frame(name, max(world, key=lambda p: sum(c * c
                                                                      for c in p)),
                                     placement)
            ) from None
        if len(loop) < 2:
            raise ArgumentRejected(
                f"'{name}' holds {len(loop)} usable corner(s); a spline needs at "
                "least 2."
            )
        coords = [self._to_global(placement, u, v) for u, v in loop]
        label = (f"'{name}'" if not alias or alias == name
                 else f"'{name}' (rebuilt as '{alias}')")
        listed = "; ".join(
            "(%g, %g, %g)" % tuple(round(c, 4) for c in point)
            for point in (coords if len(coords) <= 3 else [coords[0], coords[-1]]))
        return coords, (f" Corners taken from sketch {label}"
                        f"{self._placement_note(placement)}: {listed} mm."
                        + self._verify_frame(name, self._far_corner(coords),
                                             placement))

    @staticmethod
    def _far_corner(coords: list[list[float]]) -> list[float]:
        """The corner FARTHEST from the plane's origin.

        This is the point the frame check probes with, and it has to be that one:
        the first corner of most profiles is the sketch origin, which lies on any
        sketch through it - a probe there would answer 0.0000 mm for a frame that
        is wrong by 90 degrees, which is exactly the failure the check exists to
        catch.
        """
        return max(coords, key=lambda point: sum(c * c for c in point))

    def _recorded_spline_points(self, recorded: dict[str, Any],
                                placement: dict[str, Any]) -> list[list[float]]:
        """Every control point of a recorded spline, in global XYZ."""
        for element in recorded.get("elements") or []:
            if str(element.get("kind")) != "spline":
                continue
            points = []
            for pair in element.get("pts") or []:
                try:
                    points.append(self._to_global(placement, float(pair[0]),
                                                  float(pair[1])))
                except (IndexError, TypeError, ValueError):
                    continue
            if points:
                return points
        return []

    @staticmethod
    def _placement_note(placement: dict[str, Any]) -> str:
        """How the frame was obtained, in the caller's terms."""
        base = str(placement.get("base") or "xy").lower()
        if base == "frame":
            derived = placement.get("derived")
            return (f" in the frame of {derived}" if derived
                    else " in the frame it was drawn in")
        return (f" in {base} plane order, "
                f"z={float(placement.get('distance') or 0.0):g}")

    def _verify_frame(self, name: str, point: list[float],
                      placement: dict[str, Any]) -> str:
        """Check a RECONSTRUCTED sketch frame against CATIA before trusting it.

        A frame taken from the plane's construction arguments is a claim about
        where CATIA put the sketch, and a wrong claim does not error - it puts
        every coordinate in the wrong place. So one corner is turned into a real
        point element at the position the frame predicts, and the distance from
        that point to the sketch itself is measured: on a correct frame it is
        0.0000 mm, because that point IS on the sketch.

        Only reconstructed frames are checked (a datum plane's frame is measured,
        not derived), the answer is cached on the placement, and the probe point
        is deleted again either way.
        """
        if not placement.get("derived"):
            return ""
        cached = placement.get("verified")
        if isinstance(cached, str):
            return cached
        part = self.conn.get_active_part()
        probe = None
        gap: float | None = None
        try:
            sketch = part.FindObjectByName(str(name))
            if sketch is None:
                return ""
            sketch_ref = part.CreateReferenceFromObject(sketch)
            probe = self._factory().AddNewPointCoord(float(point[0]),
                                                     float(point[1]),
                                                     float(point[2]))
            self._get_geoset().AppendHybridShape(probe)
            part.UpdateObject(probe)
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            gap = float(spa.GetMeasurable(
                part.CreateReferenceFromObject(probe)).GetMinimumDistance(sketch_ref))
        except Exception:  # noqa: BLE001 - an unchecked frame says so
            gap = None
        finally:
            if probe is not None:
                self._drop_element(probe)
        if gap is None:
            note = (" The frame was reconstructed from the plane's construction "
                    "(this build cannot read it back) and could not be checked "
                    "here - if the placement matters, measure the result.")
        elif gap > 0.01:
            raise PreconditionRejected(
                f"The frame recorded for '{name}' does not match the sketch: a "
                f"probe point placed where that frame predicts one corner lies "
                f"{gap:.4f} mm from the sketch itself, and on a correct frame it "
                "would be 0.0000 mm (the point would BE on the sketch). Nothing "
                "was changed - the probe point has been deleted again. The frame "
                "is reconstructed from the datum plane's rotation arguments, so "
                "this means this build oriented the sketch differently from the "
                "reconstruction. Pass the corners as 'points' explicitly, or call "
                "catia_measure_distance between the sketch and a known reference.",
                code="SKETCH_FRAME_MISMATCH", stage="validate", modified=False,
            )
        else:
            note = (f" The frame was reconstructed from the plane's construction "
                    f"(this build cannot read it back) and CHECKED: a probe point "
                    f"placed at the predicted position of one corner lies "
                    f"{gap:.4f} mm from the sketch itself.")
        placement["verified"] = note
        return note

    def _sketch_exists(self, name: str) -> bool:
        """Whether the active part still holds a sketch by that name.

        Cheap guard against a record outliving its sketch: the outline is keyed
        by document and name, and CATIA renumbers sketches when one is deleted,
        so a hit in memory is not proof that the sketch is still there.

        A rebuilt sketch is in the tree under a new name with the old one aliased
        to it, so "by that name" has to mean the same thing here as it means in
        `catia_pad` - otherwise this guard turned a live sketch into
        "the sketch was renamed or deleted" (reported 2026-10-28).
        """
        wanted = {name}
        alias = self._sketch_alias(name)
        if alias:
            wanted.add(alias)
        try:
            body = self.conn.get_active_part_body()
            sketches = body.Sketches
            for i in range(1, sketches.Count + 1):
                if str(sketches.Item(i).Name) in wanted:
                    return True
        except Exception:  # noqa: BLE001 - cannot check, do not block the call
            return True
        return False

    def _chain_outline(self, elements: list[dict[str, Any]],
                       name: str) -> list[list[float]]:
        """Order a sketch's drawn elements into one loop of 2D corners."""
        kinds = {str(e.get("kind")) for e in elements}
        if kinds == {"rectangle"} and len(elements) == 1:
            e = elements[0]
            x1, y1, x2, y2 = (float(e["x1"]), float(e["y1"]),
                              float(e["x2"]), float(e["y2"]))
            return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
        if kinds == {"line"}:
            return self._chain_lines(elements, name)

        already = kinds & {"circle", "arc"}
        if already:
            raise ArgumentRejected(
                f"'{name}' holds a {sorted(already)[0]}, which is already ONE "
                "curve - pass the sketch itself as the loft section; it needs no "
                "3D spline."
            )
        if "spline" in kinds:
            raise ArgumentRejected(
                f"'{name}' already holds a spline, which is one curve: pass the "
                "sketch itself as the section instead of wrapping it in a 3D "
                "spline."
            )
        raise ArgumentRejected(
            f"Cannot turn '{name}' into a corner list: it holds "
            f"{sorted(kinds) or 'nothing'}. Only a rectangle or a chain of lines "
            "is supported; pass 'points' for anything else."
        )

    def _chain_lines(self, elements: list[dict[str, Any]], name: str
                     ) -> list[list[float]]:
        """Walk a set of drawn lines into one ordered loop (reversing as needed)."""
        tol = self._LOOP_TOL

        def near(a: list[float], b: list[float]) -> bool:
            return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol

        remaining = []
        for e in elements:
            remaining.append([[float(e["x1"]), float(e["y1"])],
                              [float(e["x2"]), float(e["y2"])]])
        first = remaining.pop(0)
        loop = [first[0], first[1]]
        while remaining:
            tail = loop[-1]
            for index, seg in enumerate(remaining):
                if near(seg[0], tail):
                    loop.append(seg[1])
                elif near(seg[1], tail):
                    loop.append(seg[0])
                else:
                    continue
                remaining.pop(index)
                break
            else:
                raise ArgumentRejected(
                    f"The lines in '{name}' do not form one chain: after "
                    f"{len(loop)} corner(s) nothing continues from "
                    f"({tail[0]:g}, {tail[1]:g}). Draw them end to end, or pass "
                    "'points' in the order you want the spline to run."
                )
        if len(loop) > 2 and near(loop[0], loop[-1]):
            loop.pop()          # a closed polygon: the spline closes it
        return loop

    @staticmethod
    def _to_global(placement: dict[str, Any], u: float, v: float) -> list[float]:
        """Sketch (u, v) to global XYZ, per the plane it was drawn on.

        Measured on B30 2026-10-25: a 20 x 6 rectangle on each datum plane at
        offset 25 padded to the box xy -> (0..20, 0..6, 25), yz -> (25, 0..20,
        0..6), zx -> (0..6, 25, 0..20). So zx maps u to Z and v to X, which is
        the mapping everybody gets wrong once - the table now lives in
        catia_mcp.sketch_frames so this side and the sketcher cannot drift.
        """
        mapped = point_world(placement, u, v)
        if mapped is not None:
            return mapped
        return [float(u), float(v), float(placement.get("distance") or 0.0)]

    def _circle(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        center_ref = self._point_ref(args["center"])
        support_ref = self._ref(args["support_plane"])
        radius = args["radius"]

        # AddNewCircleCtrRad(center, support, geodesic, radius); limitation 1 = whole circle
        circle = self._factory().AddNewCircleCtrRad(center_ref, support_ref, False, radius)
        circle.SetLimitation(1)

        return self._finish(
            circle, args.get("name"),
            f"3D circle created: radius {radius} mm on '{args['support_plane']}'.",
        )

    def _sketch_outline_length_mm(
            self, element_name: str) -> tuple[float, int, int] | None:
        """Length of a SKETCH's outline, measured element by element.

        A sketch has no measurable ``Length`` of its own - ``GetMeasurable`` on a
        sketch raises on B30 (2026-11-10) - and the session record only exists
        for a sketch THIS server drew. So a sketch that came back with a
        reopened file used to answer "I cannot tell you", and the projection's
        completeness check quietly did nothing in exactly the case users hit
        (reopen yesterday's part and keep working) - reported 2026-11-11.

        The curves INSIDE the sketch can be measured one at a time. Measured on
        B30 2026-11-11, all against hand values: a 40x10 rectangle (100.000)
        read 100.0000 from four lines; a circle r=10 read 62.8319
        (2*pi*r=62.8319); a 90-degree arc r=10 read 15.7080; an open 4-point
        spline read 73.7960; a closed spline through a 30x20 rectangle read
        113.760. The absolute axis and the points refused, and a CONSTRUCTION
        line measured 10.000 but is excluded here because it is not part of the
        outline.

        Returns ``(total, curves_read, curves_unread)``, or None when the part
        holds no such sketch. ``curves_unread`` is not cosmetic: an unread curve
        makes the total a LOWER bound, which makes the projected share an UPPER
        bound - the direction that hides a fragment - so the caller must not
        present the ratio as exact when this is non-zero.
        """
        part = self.conn.get_active_part()
        try:
            sketch = part.FindObjectByName(str(element_name))
        except Exception:  # noqa: BLE001 - an unresolvable name is not a sketch
            return None
        if sketch is None or not hasattr(sketch, "GeometricElements"):
            return None
        try:
            count = int(sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001
            return None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001
            return None
        total = 0.0
        read = unread = 0
        for index in range(1, count + 1):
            try:
                element = sketch.GeometricElements.Item(index)
            except Exception:  # noqa: BLE001 - skip what will not be read
                continue
            # A CURVE ANSWERS StartPoint/EndPoint AND A POINT DOES NOT - measured
            # 2026-11-11 on a sketch holding a line, a circle, an arc and a
            # spline: all four curves answered both, the absolute axis and the
            # four spline control points answered neither. A CLOSED spline
            # answers them too, so this is not a test for "open".
            try:
                element.StartPoint
                element.EndPoint
            except Exception:  # noqa: BLE001 - axis or point: not the outline
                continue
            try:
                if element.Construction:
                    continue
            except Exception:  # noqa: BLE001 - unknown reads as "count it"
                pass
            try:
                reference = part.CreateReferenceFromObject(element)
                total += float(spa.GetMeasurable(reference).Length)
                read += 1
            except Exception:  # noqa: BLE001 - told, not hidden
                unread += 1
        return (total, read, unread) if read else None

    def _source_length_mm(
            self, element_name: str) -> tuple[float | None, str, bool]:
        """Length of the element being projected, where it came from, and whether
        it is exact.

        Three sources, in the order that trusts the model most:

        1. the element measures directly (a GSD curve, a line) - exact;
        2. the element is a SKETCH, and its own curves measure one by one -
           exact only when every curve answered (``exact`` False otherwise: the
           sum is then a lower bound and the share an upper bound);
        3. the coordinates this session recorded while drawing it - exact, but
           only for a sketch drawn here, which is the case the 2026-11-11 report
           showed to be the RARE one in real use.

        None (and ``exact`` False) when none of them answers. Never a guess.
        """
        name = str(element_name)
        try:
            reference = self._ref(name)
        except Exception:  # noqa: BLE001 - not resolvable here; the call reports it
            reference = None
        if reference is not None:
            length = self._curve_length_mm(reference)
            if length is not None:
                return length, "measured on the curve itself", True
        measured = self._sketch_outline_length_mm(name)
        if measured is not None:
            total, read, unread = measured
            if total > 0:
                where = ("measured on the sketch's %d curve%s"
                         % (read, "" if read == 1 else "s"))
                return total, where, unread == 0
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            return None, "", False
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        record = outlines.get(f"{document}::{name}") or {}
        total = 0.0
        found = False
        for element in record.get("elements") or []:
            kind = str(element.get("kind"))
            try:
                if kind == "line":
                    total += math.hypot(float(element["x2"]) - float(element["x1"]),
                                        float(element["y2"]) - float(element["y1"]))
                    found = True
                elif kind == "circle":
                    total += 2.0 * math.pi * float(element["radius"])
                    found = True
            except (KeyError, TypeError, ValueError):
                continue
        return ((total, "the outline this session drew", True)
                if found and total > 0 else (None, "", False))

    def _project(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        support_ref = self._ref(args["support"])

        # TWO PASSES, AND THE FIRST ONE IS THROWN AWAY. Measured on B30
        # 2026-11-11, eight projections in a row in one document, same source and
        # same target (probe L):
        #
        #   a sketch, 8 times   2.200 / 32.111 / 32.111 ... 32.111 mm
        #   a copy,   8 times   2.316 / 2.316 ... 2.316 mm
        #   copy after the sketch was projected: 29.951 mm, all eight
        #
        # So the FIRST projection in a document is a fragment and every later one
        # repeats its value - the second pass is not "warming up", it is the
        # answer. Eight repeats is what makes that a rule rather than a lucky
        # sample: three separate runs of the two-call experiment had disagreed,
        # because a probe run of eight is the only shape that shows the plateau.
        #
        # A translated copy is the exception: it stays at its fragment value even
        # after eight tries, and only becomes usable once the SKETCH it came from
        # has been projected. That is why the warning below now tells callers not
        # to reach for catia_gsd_translate - 0.3.100 suggested exactly that, and
        # measured, it makes the curve worse, not better.
        #
        # The probe goes through _completed (InWorkObject, update, refresh) and
        # the source is measured BEFORE the second pass: a hand-rolled
        # UpdateObject with the measurement afterwards produced 2.200 mm twice
        # (probe J, 2026-11-11). Both are kept because they are the version that
        # was measured to work, not because the mechanism is understood.
        probe = None
        probe_name = ""
        probe_length: float | None = None
        part = None
        try:
            factory = self._factory()
            geoset = self._get_geoset()
            part = self.conn.get_active_part()
            probe = factory.AddNewProject(elem_ref, support_ref)
            geoset.AppendHybridShape(probe)
            probe_name = str(getattr(probe, "Name", "") or "")
            try:
                self._completed(probe, None, "", geoset)
                probe_length = self._curve_length_mm(
                    part.CreateReferenceFromObject(probe))
            except Exception:  # noqa: BLE001 - a probe, not the call itself
                pass
            source, origin, exact = self._source_length_mm(str(args["element"]))
            projection = factory.AddNewProject(elem_ref, support_ref)
            reply = self._finish(
                projection, args.get("name"),
                f"Projection of '{args['element']}' onto '{args['support']}' "
                "created.",
            )
            # HOW MUCH OF IT LANDED. A projection that keeps 6 % of the element
            # is not a projection, it is a fragment - and every downstream tool
            # measures THAT fragment: engrave sweeps a tube along it, split cuts
            # with it, fill closes with it. Measured on the 2026-11-10 bottle
            # report: a 63.96 mm glyph outline onto a lofted bottle face gave a
            # 4.000 mm curve, distance-to-face 0.0000 mm (a MINIMUM, so it only
            # says "touches somewhere"), and catia_surface_engrave then found no
            # material - correctly, because the tube was 4 mm long.
            part = self.conn.get_active_part()
            try:
                projected = self._curve_length_mm(
                    part.CreateReferenceFromObject(projection))
            except Exception:  # noqa: BLE001 - an unreadable length is not 0 mm
                projected = None
            probe_gone = self._drop_probe(part, probe, probe_name)
            passes = ""
            if probe_length is not None and projected is not None:
                if probe_length < projected * 0.95:
                    passes = (f" This call projected TWICE and kept the second: "
                              f"the first pass measured {probe_length:.3f} mm, the "
                              f"second {projected:.3f} mm. Measured on B30 "
                              "2026-11-11 over eight projections of one sketch: "
                              "2.200 mm, then 32.111 mm eight times - the first "
                              "projection in a document is a fragment and every "
                              "later one repeats the real value.")
                else:
                    passes = (" Both passes of this projection measured the same, "
                              f"{probe_length:.3f} mm.")
            if not probe_gone:
                passes += (" NOTE: the first pass could not be removed again and "
                           "may still be in the tree - delete the shorter of the "
                           "two if you see it.")
            warning = ""
            if projected is None:
                warning = (" WARNING: COMPLETENESS UNKNOWN - the projection's own "
                           "length could not be measured. ")
                note = (" This call cannot say how much of the element landed, and "
                        "everything downstream uses THIS curve: catia_surface_engrave "
                        "sweeps a tube along it and finds no material when it is only "
                        "a fragment. Measure it against the support before relying "
                        "on it.")
            else:
                note = f" MEASURED: the projected curve is {projected:.3f} mm long"
                if source and exact:
                    share = projected / source * 100.0
                    note += (f", {share:.1f} % of the {source:.3f} mm it was "
                             f"projected from ({origin}).")
                    if share < _PROJECT_FRAGMENT_SHARE:
                        # BEFORE the success sentence, because a caller that
                        # reads the first line and stops would otherwise take
                        # "created" for "usable" - which is what happened in the
                        # 2026-11-10 report.
                        warning = (" WARNING: ONLY PART OF THE ELEMENT LANDED - "
                                   f"{share:.1f} % of it. ")
                        note += (" A projection lands only where the support "
                                 "faces the element, and on a curved support most "
                                 "of an outline can miss it entirely. Downstream "
                                 "tools use THIS curve, not the one you drew: "
                                 "catia_surface_engrave sweeps a tube along it and "
                                 "will then find no material, and the 0.0000 mm "
                                 "distance is a MINIMUM, so it only says the "
                                 "fragment touches. Do NOT reach for "
                                 "catia_gsd_translate here: measured on B30 "
                                 "2026-11-11, projecting a translated COPY of a "
                                 "sketch landed 3.5 % of it while the sketch itself "
                                 "landed 48.2 % on the same face, and the copy "
                                 "stayed a fragment through eight tries. 0.3.100 "
                                 "suggested moving the element closer, and that was "
                                 "measured to make the curve worse. Project the "
                                 "SKETCH onto the face, or onto a surface that "
                                 "wraps the target more fully.")
                elif source:
                    # SOME of the element's curves answered and some did not, so
                    # the total is a LOWER bound - which makes this share an
                    # UPPER bound. The direction matters: a share that is too
                    # high HIDES a fragment, so it cannot be reported as a
                    # measurement, only as a ceiling.
                    share = projected / source * 100.0
                    warning = (" WARNING: COMPLETENESS UNKNOWN - at most "
                               f"{share:.1f} % of the element landed. ")
                    note += (f", at most {share:.1f} % of the {source:.3f} mm in "
                             f"the parts of it that could be measured ({origin}); "
                             "a curve that would not answer makes that source a "
                             "LOWER bound, so the real share can be smaller and the "
                             "fragment bigger. Everything downstream uses THIS "
                             "curve, not the one you drew - catia_surface_engrave "
                             "sweeps a tube along it and finds no material when it "
                             "is a fragment. Measure the projected curve against "
                             "the support, or reproject from an element whose "
                             "length this server can read (a GSD curve), before "
                             "relying on the groove.")
                else:
                    warning = (" WARNING: COMPLETENESS UNKNOWN - the element's own "
                               "length could not be read at all. ")
                    note += (" This call therefore cannot say how much of the "
                             "element landed: a sketch has no measurable Length of "
                             "its own, none of the curves inside it answered, and "
                             "this session did not draw it. Everything downstream "
                             "uses THIS curve - catia_surface_engrave sweeps a tube "
                             "along it and finds no material when it is a "
                             "fragment - so check the groove's depth and length in "
                             "its reply rather than assuming the whole element "
                             "landed.")
            reply["message"] = warning + reply["message"] + note + passes
            return reply

        except Exception as error:  # noqa: BLE001 - the diagnostic is the point
            # Whatever went wrong the probe must not survive it, including a
            # failure before the second pass was even attempted.
            if probe is not None and part is not None:
                self._drop_probe(part, probe, probe_name)
            # A PROJECTION RUNS ALONG THE SUPPORT'S NORMAL, AND A PLANAR ELEMENT
            # NEEDS A SUPPORT THAT CROSSES IT AT AN ANGLE (0.3.97). The first
            # draft of this message blamed the PARALLEL case only - which the
            # audit then disproved in one run: the same rectangle failed onto
            # 'yz' and 'zx' too. Measured on B30 2026-11-10, 40x40 rectangle on
            # an XY plane offset 40 mm: xy FAIL, yz FAIL, zx FAIL, the block's
            # own top face FAIL, a plane tilted 45 deg about X OK. Parallel
            # collapses the curve to a point, perpendicular collapses it to a
            # line, and CATIA reports both as 方法 UpdateObject 失败.
            gap = self._cutter_gap(support_ref, elem_ref)
            measured = (
                f"Measured after the refusal: '{args['element']}' is {gap:.4f} mm "
                f"from '{args['support']}' at its closest point."
                if gap is not None else
                "The distance could not be measured after the refusal (once an "
                "update fails, new elements in that document refuse to update too "
                "- measured 2026-11-09)."
            )
            raise PreconditionRejected(
                f"CATIA created the projection of '{args['element']}' onto "
                f"'{args['support']}' and then refused it at update. A projection "
                "runs along ONE normal of the support, so the support has to be a "
                "surface or a plane. Measured on B30 2026-11-12, one document, one "
                "40x40 sketch, four supports: the face the sketch LIES ON (0.0000 mm "
                "away) took it at 100 %, that same face EXTRACTED as a SURFACE at "
                "100 %, a plane PARALLEL to the sketch at 100 %, and one of that "
                "face's edges EXTRACTED as a CURVE was refused - the only refusal "
                "of the four. So COPLANAR and PARALLEL are not what fails: an "
                "earlier note (2026-11-10) said they were, and these four cells "
                "could not reproduce it. If the support is a curve, project onto "
                "the surface it belongs to, or put the points on that face directly "
                "with catia_curve_on_surface. " + measured +
                " Nothing this call created was left behind.",
                code="PROJECT_FAILED", stage="execute", modified=False,
                next_actions=[
                    "CHECK THE SUPPORT'S KIND BEFORE ANYTHING ELSE. A surface or a "
                    "plane is accepted even when it is COPLANAR with the element: "
                    "measured 2026-11-12, the face the sketch lies on (0.0000 mm "
                    "away) took it at 100 %, the same face extracted as a surface "
                    "at 100 %, and a parallel plane at 100 %. An EDGE extracted as a "
                    "curve was refused in the same run. The likely reason is that a "
                    "curve has no single normal to project along, but that is NOT measured "
                    "- what IS measured is that the same geometry extracted "
                    "as a surface works. So use the surface the curve belongs to, or "
                    "put the points on that face directly with "
                    "catia_curve_on_surface.",
                    "A non-planar support works, but READ THE SHARE BEFORE USING "
                    "IT. The same 26.164 mm glyph kept 13.6 % on a padded "
                    "cylinder's side face, 15.1 % from a frame sketch and 16.0 % "
                    "from zx, against one loft (measured 2026-11-11). A projection "
                    "lands only where the surface FACES the element, so most of a "
                    "planar outline can miss a curved face entirely - and a "
                    "fragment under 25 % engraves as nothing (0.3.100)",
                    "If the share is small and you need a groove, the only route "
                    "measured to work on a non-analytic lofted face is to compute "
                    "the curve ON that surface: catia_gsd_spline(points=..., "
                    "closed=false) from the section geometry you know, OPEN "
                    "because a closed spline's projection refuses a parameter, "
                    "then catia_surface_engrave it. That removed 2.054 mm3 where "
                    "projecting made none (2026-11-11). Moving the element closer "
                    "with catia_gsd_translate does NOT help - the same report "
                    "measured a translated copy at 3.5 % where the sketch itself "
                    "kept 48.2 % (0.3.102)",
                    "If the target is a PLANE parallel to the element, the "
                    "projection is a plain translation and it works - measured "
                    "2026-11-12 at 100 %. Read the share and move on; do not "
                    "extrude just to reach a parallel plane.",
                ],
            ) from error

    def _extract(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        extract = self._factory().AddNewExtract(self._ref(args["element"]))
        propagation = int(args.get("propagation", 1))
        try:
            # CatPropagationType: 1 none, 2 point, 3 tangent, 4 curvature.
            extract.PropagationType = propagation
        except Exception:
            pass
        return self._finish(
            extract, args.get("name"),
            f"Extract of '{args['element']}' (propagation {propagation}) created.",
        )

    def _heal(self, args: dict[str, Any]) -> str:
        """Stitch surfaces: AddNewHealing + AddBodyToHeal per element + merge distance.

        Measured on B30 2026-11-04, every state isolated in its own STL export:

            two lofts 0.05 mm apart, no heal          48 open seam edges, 0 interior
            heal C1, merging 0.5                      0 open, 24 interior, 112 tris
            heal C1, merging 0.001                    48 open (nothing merged)
            two lofts sharing a section, 0.52 deg     C1 and C2 identical to the join
            two walls at 90 deg                       C1 and C2 identical, 90.0 stays

        So this closes gaps and changes nothing about continuity. The reason the
        0.3.51 note said "healing does nothing" is that the feature had NO body
        registered: HybridShapeHealing with an empty body list is a pass-through
        that reports success, which is why the numbers never moved. Registering
        every element is therefore the whole job of this wrapper.
        """
        self.conn.ensure_connected()
        elements = args.get("elements") or args.get("surfaces")
        if not elements:
            raise ArgumentRejected(
                "catia_gsd_heal needs 'elements': the list of surfaces to stitch, "
                "e.g. {\"elements\": [\"A\", \"B\"]}.")
        if isinstance(elements, str):
            elements = [elements]
        continuity = int(args.get("continuity", 1))
        if continuity not in (0, 1, 2):
            raise ArgumentOutOfRange(
                f"continuity must be 0 (threshold), 1 (tangent) or 2 (curvature); "
                f"got {continuity}.")
        distance = float(args.get("merging_distance", 0.1))
        if distance <= 0:
            raise ArgumentOutOfRange(
                f"merging_distance must be positive; got {distance}. A gap of "
                f"0.05 mm needed more than 0.001 to close (measured).")

        part = self.conn.get_active_part()
        refs = [self._ref(name) for name in elements]
        healed = self._factory().AddNewHealing(refs[0])
        healed.Continuity = continuity
        for ref in refs:
            # THE load-bearing call: without it the feature heals nothing and
            # still updates cleanly.
            healed.AddBodyToHeal(ref)
        try:
            healed.SetMergingDistance(distance)
        except Exception as error:  # noqa: BLE001 - the default may still work
            raise RuntimeError(
                f"CATIA refused merging_distance {distance}: "
                f"{str(error).splitlines()[0]}") from error

        registered = None
        try:
            registered = int(healed.NoOfBodiesToHeal)
        except Exception:  # noqa: BLE001 - advisory only
            pass
        reply = self._finish(
            healed, args.get("name"),
            f"Heal of {len(elements)} element(s) at Continuity {continuity}, "
            f"merging distance {distance} mm"
            + (f" ({registered} body/bodies registered with CATIA)" if registered
               else "")
            + ". This closes gaps up to that distance. It does NOT change "
              "continuity: measured on B30 2026-11-03, a 0.52 deg seam stayed "
              "0.52 deg at Continuity 1 and 2, and a 90 deg fold stayed 90.0. "
              "Check the result with catia_check_surface.",
        )
        return reply

    # One pair out of four is what CATIA accepts on a straight corner, and
    # which pair it is does not depend on how the supports were built: a 90/60/
    # 120 deg wedge and a floor-and-wall corner built in a different direction
    # all took (-1, +1) (measured on B30 2026-11-03). So the wrapper searches
    # instead of exposing a pair the caller cannot predict.
    _FILLET_ORIENTATIONS = ((1, 1), (-1, 1), (1, -1), (-1, -1))

    def _drop(self, shape: Any) -> None:
        """Delete one element by selection, immediately.

        A fillet whose ``UpdateObject`` failed stays in the tree in ERROR, and
        every later ``part.Update()`` on that document then fails too - measured
        on B30 2026-11-03, and it is what made the first probe write its
        orientation matrix and its geometry check into two different documents.
        A search therefore has to remove each losing attempt before the next,
        or it hands the caller a part that cannot be updated at all.
        """
        selection = self.conn.hso
        try:
            selection.Clear()
            selection.Add(shape)
            selection.Delete()
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - the delete already happened
                pass

    def _fillet_surface(self, args: dict[str, Any]) -> str:
        """Rolling-ball fillet between two surfaces, by searching the orientations.

        Measured on B30 2026-11-03 (scripts/b30_v0356_fillet_geom.py and
        _fillet_scope.py), with the walls hidden so the STL carried the fillet
        alone:

        90 deg wedge, r=5, 40 mm edge   every vertex exactly 5.0000 mm from the
                                        rolling-ball axis (min = max), area
                                        314.159 mm2 = (pi/2)*5*40, and 0 mm from
                                        both walls
        60 deg / 120 deg, same radius   radius min = max = 5.0000, areas 418.879
                                        and 209.440 mm2 = (pi - theta)*r*L
        floor z=0 + wall x=0, r=5       same: 5.0000 mm, 465.874 mesh / 471.239
                                        exact, 0 deg from both walls

        So the surviving call is a real fillet, not merely a surface that
        happened to update. What it is NOT: a guaranteed unique answer. The disc
        with a cylinder standing on it built TWO different surfaces, which is
        why more than one survivor is a refusal here instead of a pick.
        """
        self.conn.ensure_connected()
        radius = float(args["radius"])
        if radius <= 0:
            raise ArgumentOutOfRange(
                f"radius must be positive; got {radius} mm")
        first = str(args["surface1"])
        second = str(args["surface2"])
        part = self.conn.get_active_part()
        ref1 = self._ref(first)
        ref2 = self._ref(second)
        factory = self._factory()
        geoset = self._get_geoset()

        failed: list[str] = []
        kept: list[tuple[int, int, Any]] = []
        for o1, o2 in self._FILLET_ORIENTATIONS:
            shape = None
            try:
                shape = factory.AddNewFilletBiTangent(ref1, ref2, radius,
                                                      o1, o2, 0, 0)
                geoset.AppendHybridShape(shape)
                # Named before the update so a failure can be reported by name.
                shape.Name = f"FilletTry_{o1:+d}{o2:+d}"
                part.UpdateObject(shape)
            except Exception as error:  # noqa: BLE001 - the search is the point
                failed.append(f"(o1={o1:+d}, o2={o2:+d}): "
                              f"{str(error).splitlines()[0][:90]}")
                if shape is not None:
                    try:
                        self._drop(shape)
                    except Exception:  # noqa: BLE001 - report the search, not this
                        pass
                continue
            kept.append((o1, o2, shape))

        if not kept:
            raise CodedError(
                f"CATIA refused a {radius} mm fillet between '{first}' and "
                f"'{second}' in all four orientations, so nothing was created:\n  "
                + "\n  ".join(failed)
                + "\nA rolling ball needs the two surfaces to form a CORNER - "
                  "sharing an edge, with the ball fitting between them. Two "
                  "surfaces that merely exist fail every orientation (measured: "
                  "two disjoint parallel cylinders, 0 of 9 combinations). Check "
                  "that they meet with catia_measure_distance; if the wall is "
                  "thick enough, catia_fillet rounds a solid edge."
            , code="FEATURE_REJECTED", stage="execute")

        if len(kept) > 1:
            # Different survivors are different surfaces, not variants of one:
            # measured on a disc with a cylinder standing on it, (+1,+1) gave
            # 573.4 mm2 and (+1,-1) gave 391.3 mm2. Picking one would be a guess
            # dressed as a result, so all of them go.
            built = ", ".join(f"(o1={o1:+d}, o2={o2:+d})" for o1, o2, _s in kept)
            for _o1, _o2, shape in kept:
                try:
                    self._drop(shape)
                except Exception:  # noqa: BLE001 - the refusal is the message
                    pass
            raise ArgumentRejected(
                f"{len(kept)} orientations built a fillet between '{first}' and "
                f"'{second}': {built}. When more than one survives they are "
                "DIFFERENT surfaces, not one surface found twice - measured on a "
                "disc with a cylinder standing on it, (+1,+1) produced 573.4 mm2 "
                "and (+1,-1) 391.3 mm2. This tool will not choose for you, and "
                "has removed all of them, so the part is unchanged. Build the "
                "fillet into the geometry instead (an arc in the profile), or "
                "round a solid edge with catia_fillet."
            )

        o1, o2, shape = kept[0]
        return self._completed(
            shape, args.get("name"),
            f"Fillet of radius {radius} mm between '{first}' and '{second}', "
            f"built with orientation (o1={o1:+d}, o2={o2:+d}) - the only pair "
            f"CATIA accepted out of four. Supports are NOT trimmed (trimMode 0), "
            f"so '{first}' and '{second}' are unchanged; check the result with "
            f"catia_check_surface or catia_get_bounding_box.",
            geoset,
        )

    def _spine(self, args: dict[str, Any]) -> str:
        """The curve normal to a set of section curves: ``AddSection`` per section.

        0.3.53 wrote that the typelib names no way to add sections. It does:
        HybridShapeSpine declares 40 members including AddSection(iSection),
        AddGuide(iGuide), GetNumberOfSections() and ModifySectionCurve. The old
        probe looked at ``dir(spine)`` filtered for "Add"/"ection", which for a
        late-bound COM object returns almost nothing - declared was read as
        absent.

        Measured on B30 2026-11-03 (scripts/b30_v0356_spine.py, _spine2.py,
        _spine3.py): AddSection moves GetNumberOfSections, UpdateObject succeeds
        with two or more sections and fails with one, and the result really is a
        spine - three parallel rings 40 mm apart gave 40.0000 mm along their
        common axis and did NOT bend when one centre was offset 30 mm sideways
        (a spine follows the normals), while a second ring tilted 45 deg turned
        it into a 37.9224 mm curve that leaves that axis by 7.05 mm at z=10.
        """
        self.conn.ensure_connected()
        sections = args.get("sections") or []
        if isinstance(sections, str):
            sections = [sections]
        if len(sections) < 2:
            raise ArgumentRejected(
                f"catia_gsd_spine needs at least TWO sections; got {len(sections)}. "
                "Measured on B30 2026-11-03: a spine carrying one section fails at "
                "UpdateObject, so passing one would only leave an element in error "
                "in the tree."
            )
        guides = args.get("guides") or []
        if isinstance(guides, str):
            guides = [guides]

        part = self.conn.get_active_part()
        geoset = self._get_geoset()
        spine = self._factory().AddNewSpine()
        geoset.AppendHybridShape(spine)
        spine.Name = "Spine"
        try:
            for name in sections:
                spine.AddSection(self._ref(name))
            registered = int(spine.GetNumberOfSections())
            # The healing lesson: a call that returns without raising can still
            # be a no-op. Count, do not assume.
            if registered != len(sections):
                raise CodedError(
                    f"CATIA kept {registered} of the {len(sections)} sections "
                    f"({', '.join(sections)}). Sections have to be curves the "
                    "spine can run normal to; a point or a surface is accepted by "
                    "AddSection and then silently dropped.", code="FEATURE_INCOMPLETE", stage="execute")
            for name in guides:
                spine.AddGuide(self._ref(name))
            guide_count = int(spine.GetNumberOfGuides())
            if guides and guide_count != len(guides):
                raise CodedError(
                    f"CATIA kept {guide_count} of the {len(guides)} guides "
                    f"({', '.join(guides)}).", code="FEATURE_INCOMPLETE", stage="execute")
        except Exception:
            # Same rule as the fillet search: never leave an element in error.
            try:
                self._drop(spine)
            except Exception:  # noqa: BLE001 - the original error matters more
                pass
            raise

        message = f"Spine across {registered} sections"
        if guides:
            message += f" with {guide_count} guide(s)"
        message += (". The curve runs NORMAL to the sections, not through their "
                    "centres - parallel sections give a straight spine, tilted "
                    "ones bend it.")
        reply = self._completed(spine, args.get("name") or "Spine", message, geoset)
        try:
            measurable = (self.conn.active_document.GetWorkbench("SPAWorkbench")
                          .GetMeasurable(
                              part.CreateReferenceFromObject(spine)))
            reply["message"] += f" Length {float(measurable.Length):.4f} mm."
        except Exception:  # noqa: BLE001 - the spine exists either way
            pass
        return reply

    def _boundary(self, args: dict[str, Any]) -> str:
        """The boundary curve of a surface: ``AddNewBoundaryOfSurface(Surface)``.

        Measured on B30 2026-11-03: the typelib declares it with ONE parameter,
        and it updates - on a 30 mm extrusion of a r=10 circle the boundary
        measured 125.664 mm, i.e. exactly the two circles (2 x 2*pi*10). That
        makes it the cheap way to rebuild a patch from its border, which is what
        "delete this face, keep its outline" needs.

        No propagation argument: unlike Extract, the boundary of a surface is one
        curve and there is nothing to propagate along. The two-argument overload
        some documentation mentions is not reachable here (measured: passing two
        arguments raises "takes from 1 to 2 positional arguments but 3 were
        given" from the wrapper).
        """
        self.conn.ensure_connected()
        element = args["surface"]
        if args.get("edge") is not None:
            return self._boundary_loop(args)
        boundary = self._factory().AddNewBoundaryOfSurface(self._ref(element))
        return self._finish(
            boundary, args.get("name"),
            f"Boundary of '{element}' created. ONE curve carries EVERY loop of "
            "the surface: on a surface with a hole that is the outer border and "
            "the hole's border in a single element. That matters before the next "
            "step - handing this curve to catia_gsd_fill rebuilds the WHOLE face "
            "over the original, and the duplicate surfaces then break a "
            "thickening (measured on a caller's five-lobe base, 2026-11-09: 1714 "
            "edges shared by more than two triangles). There is no loop selector "
            "to ask for one of them: AddNewBoundaryOfSurface takes exactly one "
            "argument on this build. TO CAP A HOLE, cut instead of filling the "
            "border - catia_gsd_split(element=surface, cutter=<a circle or curve "
            "on the hole>) keeps the outer piece with that curve as its inner "
            "border, then catia_gsd_fill(boundaries=[that curve]) and "
            "catia_gsd_join share the edge by construction. Measured end to end "
            "on B30 2026-11-09: 1600.000 -> split 1486.903 -> fill 113.097 -> "
            "join 1600.000 mm2, then thickness 0.5 gave 800.0 mm3.",
        )

    def _boundary_loop(self, args: dict[str, Any]) -> str:
        """One loop of a surface's border, chosen by index.

        ``AddNewBoundaryOfSurface(surface)`` takes one argument and returns ONE
        curve carrying every loop, which is why the 2026-11-09 report could not
        cap a hole: filling that curve rebuilds every loop as a separate flat
        face stacked on the original. ``AddNewBoundary(edge, support,
        propagation)`` takes three, and the third one is the loop selector the
        report asked for - measured on B30 2026-11-09 on a cone whose two border
        circles have different lengths:

            propagation 0 -> 188.496 mm   both loops
            propagation 1 -> 62.832 mm    the r=10 loop only
            propagation 1 -> 125.664 mm   the r=20 loop only
            propagation 2 -> the same as 1 on a smooth border

        (0 is "the whole border", so passing 0 is the same as omitting 'edge'.)

        WHERE IT DOES NOT WORK, and this is the part worth knowing before trying
        it on an array: on a JOIN of five patches all 30 border edges refused at
        ``UpdateObject`` (same day, scripts/b30_v0385_cap.py), while the
        one-argument version on the same joined surface was fine (border 205.725
        mm). So the selector is a single-feature tool. On an array result, pick
        the loop BEFORE the join, or cap with the source edge rotated (what
        catia_gsd_circ_pattern's cap_center does).

        Which index belongs to the surface is decided by CATIA rather than by us:
        the factory REJECTS an edge that is not on the given support (measured),
        so the edges are offered to it one by one and the ones it refuses are not
        this surface's. The rows are only OFFERED, never updated, so a wrong
        guess costs nothing but a COM object.

        A fill built on the loop covers only that loop: the same measurements gave
        1256.637 mm2 for the r=20 loop and 314.159 for the r=10 one, against
        1570.796 - the two discs ADDED - for a fill of both.
        """
        self.conn.ensure_connected()
        element = str(args["surface"])
        index = int(args["edge"])
        if index < 1:
            raise ArgumentOutOfRange(
                f"edge={index} - the index counts loops from 1 (measured: a cone "
                "exposes 2 surface-border edges).", code="EDGE_OUT_OF_RANGE",
                stage="validate")
        propagation = int(args.get("propagation", 1))
        if propagation not in (0, 1, 2):
            raise ArgumentOutOfRange(
                f"propagation={propagation} is not a CATIA mode: 0 returns the "
                "whole border (all loops), 1 the loop of the chosen edge, 2 the "
                "tangent chain from it.", code="PROPAGATION_OUT_OF_RANGE",
                stage="validate")
        surface_ref = self._ref(element)
        factory = self._factory()
        part = self.conn.get_active_part()
        geoset = self._get_geoset()
        sel, rows = self._geoset_border_edges()
        offered: list[tuple[Any, float | None]] = []
        try:
            if not rows:
                raise PreconditionRejected(
                    "The active geometrical set exposes no surface-border edges, "
                    "so there is no loop to choose. Build the surface first, or "
                    "pass no 'edge' to get the whole border as one curve.",
                    code="NO_BORDER_EDGES", stage="validate")
            for _cell, reference, length in rows:
                try:
                    feature = factory.AddNewBoundary(reference, surface_ref,
                                                     propagation)
                except Exception:  # noqa: BLE001 - not this surface's edge
                    continue
                offered.append((feature, length))
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        if not offered:
            raise ArgumentOutOfRange(
                f"None of the {len(rows)} surface-border edge(s) in "
                f"'{geoset.Name}' belongs to '{element}', so there is no loop to "
                "cut out of it. Name the surface whose border you mean, or pass "
                "no 'edge' to take its whole border as one curve.",
                code="BOUNDARY_EDGE_NOT_ON_SURFACE", stage="validate")
        if index > len(offered):
            listed = ", ".join(
                f"{n}" + (f" ({length:.4f} mm)" if length is not None else "")
                for n, (_f, length) in enumerate(offered, start=1))
            raise ArgumentOutOfRange(
                f"edge={index} is out of range: '{element}' exposes "
                f"{len(offered)} surface-border edge(s) - {listed}. Which loop is "
                "the inner one is a question of length and distance to the axis, "
                "not of index order.", code="EDGE_OUT_OF_RANGE", stage="validate")
        chosen, length = offered[index - 1]
        geoset.AppendHybridShape(chosen)
        # What came back is described by a MEASUREMENT, not by a word. "One loop"
        # was wrong on a four-sided flat sector: the reply called a 25.0000 mm
        # radial straight edge "Loop #1 ... THIS loop only" while the border is
        # 91.1450 mm in all four sides (reported 2026-11-09).
        #
        # The total is summed over the edges the FACTORY accepted for THIS
        # surface, not over every border edge in the set: a datum plane's border
        # carries the same Selection_BorderREdge label as a surface's, and its
        # length is 8e7 mm (CATIA's idea of an infinite plane), which turned
        # "91.1450" into "80000091.1450" the first time this was written.
        lengths = [length for _feature, length in offered if length is not None]
        total = sum(lengths) if lengths else None
        if length is not None and total:
            share = (f"{length:.4f} mm of this surface's {total:.4f} mm of border "
                     f"edges")
            if abs(length - total) < 1e-4:
                shape = ("that is the WHOLE border in one curve - a closed "
                         "surface's single loop")
            else:
                shape = ("so it is PART of the border, not necessarily a closed "
                         "loop: a straight side of a flat sector is an open "
                         "segment, and a fill on one of those does not fail - it "
                         "builds a degenerate face that only shows up at a "
                         "thickening or an export. Check the endpoints before "
                         "filling it")
        elif length is not None:
            share = f"{length:.4f} mm of border"
            shape = "whether it closes was not measured (no per-edge lengths)"
        else:
            share = "length not readable"
            shape = "whether it closes was not measured (the measurable refused)"
        try:
            message = self._completed(
                chosen, args.get("name"),
                f"Border curve #{index} of '{element}' created"
                f" ({share}), propagation={propagation}. {shape}.",
                geoset)
        except Exception as error:  # noqa: BLE001 - keep the measurement
            raise PreconditionRejected(
                "CATIA accepted the edge and refused the feature at update "
                f"({str(error).splitlines()[0][:140]}). Two DIFFERENT situations "
                "produce this, and this message will not pretend to know which "
                "one you hit: (a) the surface is a JOIN result - measured on B30 "
                "2026-11-09, all 30 border edges of a five-patch array refused at "
                "UpdateObject while the whole-border call on that same surface "
                "worked; (b) the surface is a single feature and the build still "
                "refuses the selector - the 2026-11-09 report hit this on a "
                "single multi-section surface (a loft), which is NOT a join. What "
                "is measured to work: the one-argument whole-border boundary "
                "(omit 'edge'), and catia_gsd_circ_pattern(cap_center=true, "
                "cap_curve=...) for closing a ring's centre. Take the loop from "
                "the piece before the join where there is one.",
                code="BOUNDARY_LOOP_FAILED", stage="execute") from error
        return message

    def _intersection(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._ref(args["element1"])
        ref2 = self._ref(args["element2"])
        inter = self._factory().AddNewIntersection(ref1, ref2)
        return self._finish(
            inter, args.get("name"),
            f"Intersection of '{args['element1']}' and '{args['element2']}' created.",
        )

    # ────────────────────────────────────────────────────────────
    # Surfaces
    # ────────────────────────────────────────────────────────────

    # What an element is, as far as a loft section is concerned, judged by its
    # automation type name rather than by measuring it: a circle answers Length
    # 62.83, a surface answers its boundary length, and a point answers nothing -
    # but every GetMeasurable round trip is expensive next to the type name, and
    # the type name is exact ('HybridShapePointCoord' against
    # 'HybridShapeCircleCtrRad', measured on B30 2026-11-03).
    _SECTION_POINT = "point"
    _SECTION_VERTEX = "vertex"

    def _section_kind(self, name: str, element: Any | None = None) -> str:
        """'vertex' / 'point' / 'curve' / 'unknown' - never raises.

        ``element`` is the tree node when the caller has it already, which is how
        the loft avoids looking every section up twice (the lookup is the cost:
        23 ms per name against 0.3 ms for the type name).

        'unknown' means nothing could be decided, and a caller must treat it as
        "carry on": refusing a valid section would be worse than the failure this
        tries to prevent.
        """
        text = str(name).strip()
        if self._TOPO_NAME.fullmatch(text) and text.lower().startswith("vertex"):
            return self._SECTION_VERTEX
        if element is None:
            try:
                element = self._find_element(text)
            except Exception:  # noqa: BLE001 - a missing element is _ref's problem
                return "unknown"
        type_name = self._com_type_name(element)
        if type_name:
            if "Point" in type_name and "Circle" not in type_name:
                return self._SECTION_POINT
            return "curve"
        # No type information on this build: fall back to the measurement.
        try:
            part = self.conn.get_active_part()
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(element))
            length = float(measurable.Length)
        except Exception:  # noqa: BLE001 - cannot judge, so do not judge
            return "unknown"
        return self._SECTION_POINT if length <= 1e-6 else "curve"

    @staticmethod
    def _com_type_name(element: Any) -> str | None:
        """The automation type behind a tree node, or None if it will not say.

        ``dir()`` on these objects raises inside GetTypeInfoCount on B30, but
        asking the type information for its name works, and it is the only cheap
        way to tell a datum point from a curve.
        """
        try:
            info = element._oleobj_.GetTypeInfo()
            return str(info.GetDocumentation(-1)[0])
        except Exception:  # noqa: BLE001 - not every node exposes type information
            return None

    def _resolve_sections(self, names: list[str]) -> list[tuple[Any, Any]]:
        """One tree lookup per section: ``(element or None, reference)``.

        The loft needs the reference and the point guard needs the element's
        automation type. Resolving each name once for both is the difference
        between 23 ms and 46 ms per section (measured on B30 2026-11-03: a
        ten-section loft spent 230 ms on the guard alone when it looked the tree
        up a second time).

        A ``Vertex.N`` / ``Edge.N`` spec resolves to a topology reference and no
        tree node, so its element is None - the guard handles that by name.
        """
        part = self.conn.get_active_part()
        resolved: list[tuple[Any, Any]] = []
        for name in names:
            topology = self._topology_reference(name)
            if topology is not None:
                resolved.append((None, topology))
                continue
            element = self._find_element(name)
            resolved.append((element, part.CreateReferenceFromObject(element)))
        return resolved

    def _refuse_point_sections(self, sections: list[str],
                               resolved: list[tuple[Any, Any]] | None = None) -> None:
        """Reject a point/vertex section BEFORE the loft is built.

        Both forms fail, one stage apart, and neither failure says why (measured
        on B30 2026-11-03):

            datum point   AddSectionToLoft ACCEPTS it, then UpdateObject fails
                          with the generic "CATIA rejected the feature" text
            Vertex.N      AddSectionToLoft fails at once with "invalid number
                          of arguments", which reads like a wrong argument count

        The CATIA UI does offer a vertex as an end section; this automation
        object does not. Refusing here keeps the tree clean and, more to the
        point, stops the caller from rewriting a section that was never
        consumable (reported 2026-11-03, P1-2).
        """
        if resolved is None:
            kinds = [self._section_kind(name) for name in sections]
        else:
            kinds = [self._section_kind(name, element)
                     for name, (element, _ref) in zip(sections, resolved)]
        bad = [(name, kind) for name, kind in zip(sections, kinds)
               if kind in (self._SECTION_POINT, self._SECTION_VERTEX)]
        if not bad:
            return
        listing = ", ".join(f"'{name}' ({kind})" for name, kind in bad)
        raise ArgumentRejected(
            f"a loft section must be a CURVE, and {listing} is not one. "
            "A datum point is accepted by AddSectionToLoft and then fails the "
            "update; a solid Vertex.N is refused by the same call with 'invalid "
            "number of arguments'. The CATIA UI lets you pick a vertex as an end "
            "section - the automation object behind catia_gsd_multi_section_surface "
            "does not (measured on B30 2026-11-03, both orders, both kinds). "
            "Workaround that does build: end the loft on a small closed section "
            "(a circle or closed spline of r = 0.05-0.5 mm) where the point would "
            "have been, then close that end with catia_gsd_fill, or run the "
            "neighbouring cross-section out to the apex and let a ruled loft "
            "carry it there."
        )

    def _answer_tutorial_parameters(self, args: dict[str, Any]) -> None:
        """Turn the tutorial's three loft parameters into the answer they need.

        The 2026-11-10 report called exactly this call:

            {"sections": [...], "normal_to_profile": true, "tangent_factor": 1.5,
             "guide_influence": "To Next Guide", "guides": []}

        and got ``root: must NOT have additional properties`` three times - before
        a single CATIA call, and with nothing said about what the API can do. The
        refusal is correct, so it stays; what changes is that it now names the
        measurement and the route that works. Every claim below was read off
        HybridShapeLoft's OWN type information on B30 2026-11-10, not off the
        factory method's parameter list - which is how the AddNewSpline/SetClosing
        mistake was made in 0.3.97.
        """
        factor = args.get("tangent_factor")
        if factor is not None:
            try:
                value = float(factor)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    f"tangent_factor must be a number, not {factor!r}.",
                    code="BAD_ARGUMENT", stage="validate") from None
            if abs(value - 1.0) > 1e-9:
                raise ArgumentRejected(
                    f"tangent_factor={value:g} cannot be applied: there is no "
                    "tension member to apply it to. HybridShapeLoft exposes 78 "
                    "members on B30 and not one of them takes a factor, a weight or "
                    "a strength (read from its type information 2026-11-10) - the "
                    "same answer for curvature. 1.0 is accepted because it is the "
                    "only value this API has. What DOES change the shape at a "
                    "section, both measured on B30 the same day: (1) an end tangency "
                    "support - start_tangent/end_tangent take a surface or a DATUM "
                    "PLANE the section lies on, and two circles r=10 and r=14 give "
                    "3030.971 mm2 open, 2869.025 with start_tangent='xy', 3202.807 "
                    "with end_tangent='xy'; (2) an extra SECTION where the bulge "
                    "belongs, which the tutorial itself does by sampling. Nothing "
                    "was created.",
                    code="NO_TANGENT_FACTOR", stage="validate",
                    next_actions=[
                        "Drop tangent_factor and add the section where the bulge "
                        "should be - a section is a control the loft must pass "
                        "through, and it is what 'strength' was standing in for",
                        "Or set the end condition the API does have: "
                        "start_tangent='<surface or datum plane the section lies "
                        "on>'",
                    ])
        if args.get("normal_to_profile") and not (args.get("start_tangent")
                                                  or args.get("end_tangent")):
            raise ArgumentRejected(
                "normal_to_profile was asked for, and there is no member with that "
                "name. The nearest one is an end tangency support: "
                "start_tangent / end_tangent take a surface - or a DATUM PLANE - "
                "that the section lies on, and a plane does work and does change "
                "the shape (measured on B30 2026-11-10: two circles r=10 at z=0 and "
                "r=14 at z=40 give 3030.971 mm2 with no condition, 2869.025 with "
                "start_tangent='xy', 3202.807 with end_tangent='xy'). Read that "
                "literally: the surface leaves TANGENT TO THE PLANE, i.e. flat along "
                "it. 'Normal to profile' in the tutorial means the opposite "
                "direction - perpendicular to the section's own plane - and no "
                "member here says that. Nothing was created.",
                code="NO_NORMAL_TO_PROFILE", stage="validate",
                next_actions=[
                    "Pass start_tangent='xy' (or the plane the section actually "
                    "lies on) if a FLAT departure is what the shape needs",
                    "If the surface has to leave perpendicular to the section, add "
                    "a section right next to it - one short segment leaving at 90 "
                    "degrees is what the loft then interpolates",
                ])
        influence = args.get("guide_influence")
        if influence:
            raise ArgumentRejected(
                f"guide_influence='{influence}' cannot be applied: there is no "
                "per-guide influence member. HybridShapeLoft has AddGuide, "
                "AddGuideWithTangent, GetGuide, GetNbOfGuides and RemoveGuide - and "
                "no influence, coupling or reach setting on any of them (78 members "
                "read from its type information on B30 2026-11-10). 'To Next Guide' "
                "decides how far a guide acts between two sections; the API here "
                "lets a guide act along the whole loft or not at all. Nothing was "
                "created.",
                code="NO_GUIDE_INFLUENCE", stage="validate",
                next_actions=[
                    "Put the effect where it belongs by adding a SECTION: with a "
                    "section at the place the guide should stop acting, the loft "
                    "run to that section is the same shape the influence would have "
                    "produced",
                    "Or move the guide's own control points - the guide pulls the "
                    "surface wherever it passes close to a section",
                ])

    def _multi_section_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        self._answer_tutorial_parameters(args)
        sections = args["sections"]
        guides = args.get("guides", [])
        orientations = args.get("orientations") or [1] * len(sections)
        if len(orientations) != len(sections):
            raise ArgumentRejected(
                f"'orientations' has {len(orientations)} entries but there are "
                f"{len(sections)} sections — lengths must match."
            )
        resolved = self._resolve_sections(sections)
        self._refuse_point_sections(sections, resolved)

        if args.get("ruled"):
            if args.get("start_tangent") or args.get("end_tangent"):
                raise ArgumentRejected(
                    "'ruled' and an end tangency condition cannot be combined: the "
                    "ruled path is built from one blend per section pair, so there is "
                    "no single loft feature to carry the condition. Drop 'ruled' if "
                    "you need tangency; drop the tangency if you need straight sides."
                )
            return self._ruled_loft(sections, args.get("name"),
                                    [reference for _element, reference in resolved])

        loft = self._factory().AddNewLoft()
        for (_element, ref), orientation in zip(resolved, orientations):
            # (section, orientation, closing point). Nothing/None = automatic.
            try:
                loft.AddSectionToLoft(ref, orientation, None)
            except Exception:
                loft.AddSectionToLoft(ref, orientation)
        for guide_name in guides:
            loft.AddGuide(self._ref(guide_name))

        tangency: list[str] = []
        tangency_error = ""
        for attribute, spec, end in (("SetStartSectionTangent", args.get("start_tangent"), "first"),
                                     ("SetEndSectionTangent", args.get("end_tangent"), "last")):
            if not spec:
                continue
            try:
                getattr(self.conn._dynamic(loft), attribute)(self._ref(spec))
            except Exception as exc:  # noqa: BLE001 - reported with the rule that matters
                raise RuntimeError(
                    f"CATIA rejected '{spec}' as the {end} section's tangency support "
                    f"({str(exc).splitlines()[0][:120]}). {attribute} takes ONE "
                    "geometry: a surface or face that the section actually lies on. "
                    "Measured on B30: a cylindrical surface through the first "
                    "section works; a sketch circle and a surface that does not reach "
                    "the section do not."
                ) from exc
            tangency.append(f"{end} section tangent to '{spec}'")
            tangency_error = (
                " A tangency support was set, and CATIA accepts the setter before it "
                "checks the geometry: the support has to TOUCH that section, or the "
                "update fails exactly like this (measured: a cylinder spanning the "
                "start section updates, the same surface attached to the far end "
                "does not).")

        guides_msg = f" with {len(guides)} guide(s)" if guides else ""
        tangent_msg = ("; " + ", ".join(tangency)) if tangency else ""
        try:
            return self._finish(
                loft, args.get("name"),
                f"Multi-sections surface created through {len(sections)} sections"
                f"{guides_msg}{tangent_msg}.",
            )
        except RuntimeError as e:
            # Which call failed, in its own numbers: the report of 2026-11-03
            # pointed out that the same six-line speech came back for every
            # failure and never said what had been attempted.
            kinds: dict[str, int] = {}
            for name, (element, _ref) in zip(sections, resolved):
                kind = self._section_kind(name, element)
                kinds[kind] = kinds.get(kind, 0) + 1
            context = (f"sections: {len(sections)} ("
                       + ", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items()))
                       + f"), guides: {len(guides)}, ruled: false"
                       + (", end tangency set" if tangency else ""))
            # A guide has to INTERSECT EVERY section, and that is measurable, so
            # it is measured instead of being one bullet in a list of guesses.
            # The 2026-11-09 report made five attempts and had to invent a
            # subtraction (2 guides fail, 1 builds) to find that the guides, not
            # the sections, were the problem - while this list led with "fold",
            # which was wrong every time.
            guide_note = ""
            if guides:
                rows: list[tuple[str, float | None]] = []
                for guide_name in guides:
                    try:
                        guide_ref = self._ref(str(guide_name))
                    except Exception:  # noqa: BLE001 - already resolved once
                        continue
                    worst: float | None = None
                    for _name, (_element, section_ref) in zip(sections, resolved):
                        gap = self._cutter_gap(section_ref, guide_ref)
                        if gap is None:
                            continue
                        if worst is None or gap > worst:
                            worst = gap
                    rows.append((str(guide_name), worst))
                measured = ", ".join(
                    f"'{name}' {('unknown' if gap is None else f'{gap:.4f} mm')}"
                    for name, gap in rows)
                missing = [name for name, gap in rows
                           if gap is not None and gap > 0.01]
                if missing:
                    guide_note = (
                        f"MEASURED BEFORE THIS MESSAGE - the farthest any section is "
                        f"from each guide: {measured}. "
                        f"'{missing[0]}' does not reach every section, and a guide "
                        "has to INTERSECT ALL OF THEM: a guide that misses one "
                        "leaves the loft with no correspondence to follow and the "
                        "update fails exactly like this. That is the first thing to "
                        "fix, before anything below. ")
                else:
                    guide_note = (
                        f"MEASURED BEFORE THIS MESSAGE - the farthest any section is "
                        f"from each guide: {measured}. Every guide REACHES every "
                        "section, so 'a guide that misses a section' is NOT what "
                        "this is - read the list below with that excluded. Touching "
                        "is necessary, not sufficient: a guide anchored to a "
                        "SPLINE's control point touches the hull of the section "
                        "while missing the interpolated curve the loft actually "
                        "follows (measured 2026-11-09: three guides anchored to "
                        "control points failed three times, while ONE guide through "
                        "the sections' shared start points built). So if the "
                        "sections alone build, the guide anchors are the problem - "
                        "put them on points the section curve really passes "
                        "through. ")
            raise RuntimeError(
                f"{e}{tangency_error} THIS CALL: {context}. " + guide_note + 
                f"FIRST, and the cause of nearly every failure on a real part: AN "
                f"ARRANGEMENT THAT MAKES THE INTERPOLATED SURFACE FOLD. This loft "
                f"passes THROUGH the sections and stays inside their hull; if one "
                f"section sits past the turn of its two neighbours - the radius "
                f"goes out, back in, then out again, or a section's plane crosses "
                f"another - the surface has to self-intersect and CATIA refuses to "
                f"update. Measured on B30 2026-11-03, three sections r 2.9 / 3.0 / 8 "
                f"with the middle one at z -17.58 and its neighbours at -19 and -25: "
                f"fails as circles, as 12-point CLOSED SPLINES and as 90-point closed "
                f"splines alike, while the SAME three radii in a monotone stack "
                f"build, and so does the outer pair alone. So swapping the curve "
                f"type is not a fix for this - the fix is to keep the sections "
                f"monotone along the lofting direction, to split the loft at the "
                f"turn and join the pieces, or to use ruled=true (which covers all "
                f"sections in one call: 10 sections measured at 1.39 s in the same "
                f"report). A section with NO feature beside one that carries a DEEP "
                f"one is the same fold in different clothes: measured on B32 SP6 "
                f"2026-11-04 on a five-petal base, r=8 was a plain circle (valley and "
                f"foot coincided there) and r=14 already carried an 8.6 mm valley, so "
                f"the loft had to create the whole feature inside one span and "
                f"self-intersected - while the same three sections split into two "
                f"lofts built. Move the first wavy section closer to the circle, or "
                f"split the loft there. Second: a section that is not ONE curve - a polygon "
                f"outline is four curves however you draw it (four catia_sketch_line "
                f"calls, and catia_sketch_rectangle too), and an Extract of it is "
                f"still four, so a polygon section has to become a closed catia_gsd_spline "
                f"through its corners (measured on B30 2026-10-25). "
                f"Third: a guide that does not intersect every section (check with "
                f"measurements). Fourth: a section whose curve direction opposes the "
                f"others - flip it with orientations=-1. A point or vertex section "
                f"is no longer in this list: it is refused before the loft is built "
                f"and says so. If none of the above applies, retry once in a fresh "
                f"session - one B32 SP6 session reported every loft failing while "
                f"catia_gsd_blend accepted the same curve pair (2026-10-23), and two "
                f"other B32 SP6 sessions then built both the smooth and the ruled "
                f"loft and matched B30 to 0.02 mm3 (2026-10-24) - and if it still "
                f"fails, build the transition with two blends."
            ) from e

    def _ruled_loft(self, sections: list[str], name: str | None,
                    refs: list[Any] | None = None) -> str:
        """Straight-sided loft: one blend per section pair, then joined.

        Measured on V5-6R2020 B30, 2026-10-24, three circles r=10/20/10 at
        z=0/50/100 closed into a solid:

            GSM loft (NURBS through the sections)   90059.0 mm3  (+22.86 %)
            two blends joined (this method)         73304.7 mm3  (ratio 1.0000)
            analytic, two frusta                    73303.8 mm3

        which is why the GSM loft cannot reproduce a "loft with no end tangency":
        it interpolates smoothly through the sections and bulges. The blend API
        is the ruled one, and joining the pieces gives exactly the straight-sided
        solid. ``SectionCoupling`` was tried first and has NO effect on volume
        (0/1/2/3 all measured 90059.0) - it changes the correspondence between
        sections, not the interpolation.
        """
        part = self.conn.get_active_part()
        factory = self._factory()
        if refs is None:
            refs = [self._ref(section) for section in sections]
        blends = []
        for i in range(len(refs) - 1):
            blend = factory.AddNewBlend()
            blend.SetCurve(1, refs[i])
            blend.SetCurve(2, refs[i + 1])
            self._get_geoset().AppendHybridShape(blend)
            part.UpdateObject(blend)
            blends.append(blend)
        if len(blends) == 1:
            # TWO sections: the single blend was appended inside the loop, so it
            # must NOT go through _finish - a second AppendHybridShape on an
            # element already in the body fails with "方法 AppendHybridShape 失败",
            # which is what `ruled=true` answered for every two-section loft
            # (reported 2026-10-29, §3: a fan blade from y=40 to y=540). Three or
            # more sections never hit it, because the Join is a new element -
            # that is why the 2026-10-24 smoke test (three circles) passed.
            return self._completed(
                blends[0], name,
                f"Ruled surface created between {len(sections)} sections "
                "(straight sides, not an interpolated loft).",
                self._get_geoset(),
            )
        joined = factory.AddNewJoin(part.CreateReferenceFromObject(blends[0]),
                                   part.CreateReferenceFromObject(blends[1]))
        for blend in blends[2:]:
            joined.AddElement(part.CreateReferenceFromObject(blend))
        return self._finish(
            joined, name,
            f"Ruled surface created through {len(sections)} sections as "
            f"{len(blends)} straight-sided pieces, joined. Measured on B30: "
            "73304.7 mm3 for r=10/20/10 at z=0/50/100 (analytic 73303.8), "
            "against 90059.0 for the smooth loft - +22.86 %.",
        )

    def _sweep(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        profile_ref = self._ref(args["profile"])
        guide_ref = self._ref(args["guide"])
        sweep = self._factory().AddNewSweepExplicit(profile_ref, guide_ref)
        try:
            return self._finish(
                sweep, args.get("name"),
                f"Swept surface created: profile '{args['profile']}' along guide '{args['guide']}'.",
            )
        except RuntimeError as error:
            raise PreconditionRejected(
                f"CATIA rejected the explicit sweep of '{args['profile']}' along "
                f"'{args['guide']}' at update and the feature was removed again. "
                "Measured on B30 2026-12-23 (Sport_Glasses_v0161): AddNewSweepExplicit "
                "sweeps fine along a SINGLE curve and fails with this same bare "
                "'update failed' when the guide is a sketch holding SEVERAL curves - "
                "a sketch with two tangent arcs + one line failed, while (a) the same "
                "profile along its first arc alone and (b) the three curves placed in "
                "three single-curve sketches, extracted with catia_gsd_extract and "
                "joined with catia_gsd_join into ONE curve, both swept (area 5351.16 "
                "mm2 against the source's 5350.96). So check the guide first: it has "
                "to be one curve. Nothing this call created was left behind. "
                f"Original error: {error}",
                code="SWEEP_GUIDE_NOT_SINGLE_CURVE", stage="execute", modified=False,
                next_actions=[
                    "Make the guide ONE curve: draw each piece in its own single-curve "
                    "sketch, extract them with catia_gsd_extract and join them with "
                    "catia_gsd_join, then pass that joined curve as 'guide'",
                    "Or build a GSD spline through the guide's sampled points "
                    "(catia_gsd_spline) and sweep along that single curve",
                ]) from error

    #: start_angle (deg) -> unit offset around a helix axis (see catia_helix).
    _HELIX_START_DIRECTION = {
        "z": lambda a: (math.cos(a), math.sin(a), 0.0),
        "x": lambda a: (0.0, math.cos(a), math.sin(a)),
        "y": lambda a: (math.sin(a), 0.0, math.cos(a)),
    }

    @staticmethod
    def _cone_helix_length(radius: float, height: float, pitch: float,
                           taper_degree: float, outward: bool) -> float | None:
        """Length of a helix winding up a cone (measured on B30 2026-12-23).

        AddNewHelix takes iTaperAngle in DEGREES: with iTaperOutward=true a
        taper of 5 deg on R3/pitch0.75/height4.5 gave 120.6031 mm (the radius
        grows by height*tan 5 deg), with false 105.7729 mm (it shrinks by the
        same); iTaperOutward=false with a negative angle grows again. With
        r(z) = R + k z the curve long side is
        ds = sqrt(1 + k^2 + (2*pi*r/pitch)^2) dz, integrated in r:
        F(r) = r/2*sqrt(a + b r^2) + a/(2*sqrt(b)) * ln(sqrt(b) r + sqrt(a+b r^2)).
        Returns None when the shrinking cone would reach radius 0.
        """
        k = abs(math.tan(math.radians(taper_degree)))
        if k < 1e-15:
            return (height / pitch) * math.hypot(2 * math.pi * radius, pitch)
        r_end = (radius + height * math.tan(math.radians(taper_degree))
                 * (1.0 if outward else -1.0))
        if r_end <= 0:
            return None
        a = 1.0 + k * k
        b = (2.0 * math.pi / pitch) ** 2
        sb = math.sqrt(b)

        def F(r: float) -> float:
            root = math.sqrt(a + b * r * r)
            return 0.5 * r * root + (a / (2.0 * sb)) * math.log(sb * r + root)

        return abs(F(r_end) - F(radius)) / k

    def _helix(self, args: dict[str, Any]) -> dict[str, Any]:

        """A GSD helix - the path a thread is swept along (2026-12-16, P0-1).

        Signature read from CATGSMIDLItfTypeLib.tlb on B30, HybridShapeFactory:
        AddNewHelix(iAxis, iInvertAxis, iStartingPoint, iPitch, iHeight,
        iClockwiseRevolution, iStartingAngle, iTaperAngle, iTaperOutward).
        Measured on B30 2026-12-16: axis Z through the origin, start (3, 0, 0),
        pitch 0.75, height 4.5 (6 turns) -> length 113.1868 mm, which is
        sqrt((2*pi*3)^2 + 0.75^2) * 6.

        A GSD curve is a curve, not a solid. Part Design Rib/Slot do NOT take a
        GSD curve as their centre curve on this build (measured the same day:
        AddNewSlot/AddNewRib with a GSD line or helix -> 'type mismatch';
        AddNewSlotFromRef/AddNewRibFromRef -> 'method failed'), so cutting along
        this helix is catia_sweep_cut's job (GSD sweep -> CloseSurface -> boolean).
        """
        def _number(key: str, default: float | None = None) -> float | None:
            raw = args.get(key, default)
            if raw is None:
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    f"{key}={raw!r} is not a number. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate") from None

        radius = _number("radius")
        height = _number("height")
        if radius is None or radius <= 0:
            raise ArgumentRejected(
                "catia_helix needs 'radius' > 0 (the base circle's radius, mm). "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        if height is None or height <= 0:
            raise ArgumentRejected(
                "catia_helix needs 'height' > 0 (total height along the axis, mm). "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        pitch = _number("pitch")
        turns = _number("turns")
        if pitch is not None and turns is not None:
            raise ArgumentRejected(
                "Give 'pitch' (mm per turn) OR 'turns' - pitch would then be "
                "height/turns, and two answers to one question can disagree. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        if pitch is None and turns is None:
            raise ArgumentRejected(
                "Give 'pitch' (mm per turn) or 'turns': the height alone does not "
                "say how tightly the helix winds. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        if turns is not None:
            if turns <= 0:
                raise ArgumentRejected(
                    "turns must be > 0. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
            pitch = height / turns
        if pitch <= 0:
            raise ArgumentRejected(
                "pitch must be > 0 (mm per turn). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")

        axis = str(args.get("axis") or "z").lower()
        if axis not in ("x", "y", "z"):
            raise ArgumentRejected(
                "axis must be 'x', 'y' or 'z'. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        center_raw = args.get("center") or [0.0, 0.0, 0.0]
        try:
            center = [float(v) for v in center_raw]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "center must be [x, y, z] in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from None
        if len(center) != 3:
            raise ArgumentRejected(
                "center must be [x, y, z] in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        cx, cy, cz = center
        angle = math.radians(_number("start_angle", 0.0) or 0.0)
        ux, uy, uz = self._HELIX_START_DIRECTION[axis](angle)
        # iTaperAngle is in DEGREES, like every other angle on this factory
        # (measured on B30 2026-12-23: 5.0 with iTaperOutward=true on
        # R3/pitch0.75/height4.5 gives the growing cone, 120.6031 mm,
        # while 5 radians-as-angle - what 0.3.195 passed - built a 0.0873
        # degree taper, 113.0577 mm, and the reply blamed the measurement).
        taper_degree = _number("taper_angle", 0.0) or 0.0
        clockwise = bool(args.get("clockwise", False))
        invert_axis = bool(args.get("invert_axis", False))
        taper_outward = bool(args.get("taper_outward", False))

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        hsf = self._factory()
        geoset = self._get_geoset()

        # The axis line and the start point are real tree elements, not
        # throwaway objects: the helix references them, so they are appended
        # first (same rule as _pattern_axis_reference in part_design).
        d = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}[axis]
        p1 = hsf.AddNewPointCoord(cx, cy, cz)
        p2 = hsf.AddNewPointCoord(cx + d[0], cy + d[1], cz + d[2])
        geoset.AppendHybridShape(p1)
        geoset.AppendHybridShape(p2)
        axis_line = hsf.AddNewLinePtPt(
            part.CreateReferenceFromObject(p1), part.CreateReferenceFromObject(p2))
        geoset.AppendHybridShape(axis_line)
        start_point = hsf.AddNewPointCoord(
            cx + radius * ux, cy + radius * uy, cz + radius * uz)
        geoset.AppendHybridShape(start_point)
        part.Update()

        helix = hsf.AddNewHelix(
            part.CreateReferenceFromObject(axis_line),
            invert_axis,
            part.CreateReferenceFromObject(start_point),
            pitch, height,
            clockwise,
            0.0,          # iStartingAngle: the starting point above already fixes it
            taper_degree,
            taper_outward,
        )
        geoset.AppendHybridShape(helix)
        self._safe_update(helix)
        if args.get("name"):
            try:
                helix.Name = str(args["name"])
            except Exception:                     # noqa: BLE001 - name is a courtesy
                pass
        self._safe_update(part)
        self.conn.refresh_display()

        helix_name = str(getattr(helix, "Name", "") or "helix")
        length = self._curve_length_mm(part.CreateReferenceFromObject(helix))
        expected_turns = height / pitch
        expected_length = self._cone_helix_length(
            radius, height, pitch, taper_degree, taper_outward)
        data: dict[str, Any] = {
            "name": helix_name,
            "radius_mm": round(radius, 6),
            "height_mm": round(height, 6),
            "pitch_mm": round(pitch, 6),
            "turns": round(expected_turns, 6),
            "axis": axis,
            "center": [round(v, 6) for v in center],
            "start_point": [round(cx + radius * ux, 6), round(cy + radius * uy, 6),
                            round(cz + radius * uz, 6)],
            "clockwise": clockwise,
            "invert_axis": invert_axis,
            "length_mm": round(length, 4) if length is not None else None,
            "expected_length_mm": (round(expected_length, 4)
                                     if expected_length is not None else None),
        }
        message = (
            f"Helix '{helix_name}' created: R{radius:g}, pitch {pitch:g} mm, height "
            f"{height:g} mm ({expected_turns:g} turns) around the {axis.upper()} "
            f"axis through ({cx:g}, {cy:g}, {cz:g})."
        )
        if length is not None:
            if expected_length is not None:
                message += f" Length {length:.4f} mm (analytic {expected_length:.4f})."
                if abs(length - expected_length) > 0.01 * expected_length:
                    message += (
                        " NOTE: the measured length disagrees with the analytic"
                        " one by more than 1 % - check pitch/turns/handedness.")
            else:
                message += (f" Length {length:.4f} mm (no analytic value: the "
                            "taper shrinks the radius to or below zero).")
        message += (" A curve, not a solid: cut along it with "
                    "catia_sweep_cut(profile=..., guide='" + helix_name + "').")
        return {
            "ok": True,
            "code": "OK",
            "tool": "catia_helix",
            "message": message,
            "modified": True,
            "data": data,
        }

    def _sweep_cut(self, args: dict[str, Any]) -> dict[str, Any]:
        """Sweep a closed profile along a guide and subtract the solid it makes.

        The route the 2026-12-16 report (P0-1, M6x0.25 thread) could not find:
        Part Design Rib/Slot refuse a GSD centre curve on this build, so the cut
        is GSD sweep -> CloseSurface -> boolean remove. Measured on B30
        2026-12-16: 20x20x8 block at 3200.0 mm3, R3 helix (pitch 0.75, height 6),
        a 3-line triangle profile as 3D lines joined into one curve ->
        3150.49 mm3 (-49.51).

        The profile must be ONE closed curve. A sketch made of SEVERAL separate
        lines is not one curve: the same triangle drawn as a 3-line sketch failed
        at UpdateObject, while the joined 3D lines swept. Hence
        'profile_points': the tool builds that polygon and joins it itself.
        """
        guide = args.get("guide")
        if not guide or not str(guide).strip():
            raise ArgumentRejected(
                "catia_sweep_cut needs 'guide' (the center curve to sweep "
                "along - normally the helix from catia_helix). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        guide = str(guide).strip()
        profile = args.get("profile")
        points = args.get("profile_points")
        if bool(profile) == bool(points):
            raise ArgumentRejected(
                "Give exactly ONE of 'profile' (name of an existing single "
                "closed curve) or 'profile_points' ([[x, y, z], ...] world mm "
                "corners of a closed polygon). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        # SHAPE-VALIDATED BEFORE THE CONNECTION IS TOUCHED: a malformed
        # profile_points must refuse the same way on a machine with no CATIA.
        corners: list[list[float]] = []
        if points is not None:
            if not isinstance(points, (list, tuple)) or len(points) < 3:
                raise ArgumentRejected(
                    "'profile_points' must list at least 3 [x, y, z] corners. "
                    "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
            for item in points:
                if not isinstance(item, (list, tuple)) or len(item) != 3:
                    raise ArgumentRejected(
                        f"every profile_points entry must be [x, y, z] in mm; "
                        f"got {item!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate")
                try:
                    corners.append([float(v) for v in item])
                except (TypeError, ValueError):
                    raise ArgumentRejected(
                        f"every profile_points entry must be [x, y, z] in mm; "
                        f"got {item!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate") from None

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        from catia_mcp.tools.part_design import PartDesignTools  # noqa: PLC0415
        pd = PartDesignTools(self.conn)
        if target_name:
            target = self._body_by_name(part, str(target_name))
        else:
            target = self.conn.get_active_part_body()
        target_name = str(target.Name)

        base = str(args.get("name") or "SweepCut")
        hb = self._get_geoset()
        created: list[Any] = []
        cutter_created = False
        try:
            if points is not None:
                hsf = self._factory()
                pt_objs = []
                for corner in corners:
                    pt = hsf.AddNewPointCoord(corner[0], corner[1], corner[2])
                    hb.AppendHybridShape(pt)
                    created.append(pt)
                    pt_objs.append(pt)
                line_objs = []
                for index in range(len(pt_objs)):
                    a = pt_objs[index]
                    b = pt_objs[(index + 1) % len(pt_objs)]
                    line = hsf.AddNewLinePtPt(
                        part.CreateReferenceFromObject(a),
                        part.CreateReferenceFromObject(b))
                    hb.AppendHybridShape(line)
                    created.append(line)
                    line_objs.append(line)
                part.Update()
                join = hsf.AddNewJoin(
                    part.CreateReferenceFromObject(line_objs[0]),
                    part.CreateReferenceFromObject(line_objs[1]))
                for line in line_objs[2:]:
                    join.AddElement(part.CreateReferenceFromObject(line))
                hb.AppendHybridShape(join)
                created.append(join)
                self._safe_update(part)
                profile_ref = part.CreateReferenceFromObject(join)
                profile_label = f"{len(corners)}-point closed polygon (joined)"
            else:
                profile_ref = self._ref(str(profile))
                profile_label = str(profile)

            guide_ref = self._ref(guide)
            sweep = self._factory().AddNewSweepExplicit(profile_ref, guide_ref)
            hb.AppendHybridShape(sweep)
            created.append(sweep)
            self._safe_update(sweep)
            if args.get("name"):
                try:
                    sweep.Name = base
                except Exception:                 # noqa: BLE001 - name is a courtesy
                    pass
            self._safe_update(part)
            surface_name = str(getattr(sweep, "Name", "") or base)

            # The cutter is a separate body; CloseSurface creates its solid in
            # the ACTIVE body, so make one first and close into it.
            cutter_name = f"{base}_Cutter"
            taken = {str(part.Bodies.Item(i).Name)
                     for i in range(1, int(part.Bodies.Count) + 1)}
            suffix = 2
            while cutter_name in taken:
                cutter_name = f"{base}_Cutter.{suffix}"
                suffix += 1
            pd.execute("catia_new_body", {"name": cutter_name})
            cutter_created = True
            self._close_surface({"surface": surface_name})

            before = pd._body_volume_mm3(part, target)
            boolean_reply = pd.execute("catia_boolean", {
                "operation": "remove", "tool_body": cutter_name,
                "target_body": target_name})
            after = pd._body_volume_mm3(part, target)
            self.conn.refresh_display()
            delta = None
            if before is not None and after is not None:
                delta = after - before
            data = {
                "surface": surface_name,
                "profile": profile_label,
                "guide": guide,
                "target_body": target_name,
                "cutter_body": cutter_name,
                "volume_before_mm3": round(before, 4) if before is not None else None,
                "volume_after_mm3": round(after, 4) if after is not None else None,
                "removed_mm3": round(-delta, 4) if delta is not None else None,
            }
            message = (
                f"Swept cut along '{guide}': profile {profile_label} -> surface "
                f"'{surface_name}' -> body '{cutter_name}' -> removed from "
                f"'{target_name}'. Volume "
                + (f"{before:.4f} -> {after:.4f} mm3 (delta {delta:+.4f})."
                   if delta is not None else "(volume not read).")
            )
            if delta is not None and abs(delta) < 1e-9:
                message += (
                    " WARNING: the cut removed NOTHING - the swept solid does not "
                    "intersect the target body. Check that the guide runs through "
                    "the material and that the profile is positioned on it.")
            return {
                "ok": True,
                "code": "OK",
                "tool": "catia_sweep_cut",
                "message": message,
                "modified": True,
                "data": data,
            }
        except Exception as error:             # noqa: BLE001 - clean up, then re-raise
            for item in reversed(created):
                try:
                    self._drop_element(item)
                except Exception:              # noqa: BLE001 - best effort
                    pass
            if cutter_created:
                try:
                    body = self._body_by_name(part, f"{base}_Cutter")
                    self._drop_element(body)
                except Exception:              # noqa: BLE001 - best effort
                    pass
            raise

    def _curve_length_mm(self, reference: Any) -> float | None:
        """Length of a curve in mm, or None.

        ``Measurable.Length`` gives a curve's perimeter in mm (unlike Area and
        Volume, which are MKS) - the same reading ``_on_curve_note`` uses for a
        normal plane's position. None, never a zero.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(reference).Length)
        except Exception:  # noqa: BLE001 - an unreadable length is not 0 mm
            return None

    def _body_by_name(self, part: Any, name: str) -> Any:
        for index in range(1, int(part.Bodies.Count) + 1):
            body = part.Bodies.Item(index)
            if str(body.Name) == str(name):
                return body
        names = ", ".join(str(part.Bodies.Item(i).Name)
                          for i in range(1, int(part.Bodies.Count) + 1))
        raise ArgumentRejected(
            f"No body named '{name}'. Top-level bodies: {names or 'none'}.")

    def _engrave_cleanup(self, created: list[str], body_name: str | None,
                         body_was_created: bool = True) -> str:
        """Take back everything an engrave attempt made; say what is ACTUALLY left.

        Two defects of the 2026-11-10 bottle report are fixed here, and both were
        the reply talking about the model without looking at it:

        * it said "Cleanup could not remove body 'CurveEngrave_A' - the tree may
          still hold them" while `catia_list_bodies` showed ONE body: the boolean
          had already consumed the cutter (``tool_body_consumed: true``), so
          deleting it BY NAME failed and the failure was read as "still there".
          A body that is gone cannot be deleted - this now checks before it
          speaks, and reports the bodies that remain.
        * the deletion order took the point out before the plane that references
          it, which is what raises CATIA's modal 警告 (『已移除授权输入
          "参考点"』). `created` is ordered by dependency, so reversing it deletes
          dependents first: tube, profile, plane, point.

        The 2026-11-11 report found the other half of the same defect, and it is
        why this now checks three things instead of one: an engrave refused at
        ``ENGRAVE_CURVE_UNPARAMETRISABLE`` replied "Nothing this call created was
        left behind ... Bodies now: 零件几何体" while the point-on-curve element it
        had added ('OvalOnSkin3D_at0.5') was still in the tree, and
        ``catia_update_part`` named that element as what stops every later update
        - 2/2 reproducible. Only BODIES were checked. So: every name is looked up
        AGAIN after its delete, the body is looked up again too, and the part is
        asked to update - a tree that will not update cannot be called clean even
        when every name is gone.
        """
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        part = self.conn.get_active_part()
        consumed = False

        def exists(name: str) -> bool | None:
            """Is it in the tree? None when the part cannot answer."""
            try:
                return part.FindObjectByName(name) is not None
            except Exception:  # noqa: BLE001 - a part that will not be asked
                return None

        if body_name and body_was_created:
            if not self._body_exists(part, body_name):
                # Already consumed by the boolean - nothing to delete, and
                # nothing to report as a failure either. Only a body this call
                # actually made can be described this way: when the refusal
                # happens BEFORE catia_new_body there is no cutter at all, and
                # saying "consumed by the boolean" would explain away an
                # element that is simply absent.
                consumed = True
            else:
                try:
                    pd.execute("catia_delete_body",
                               {"name": body_name, "force": True})
                except Exception:  # noqa: BLE001 - the check below is the answer
                    pass
        for name in reversed(created):
            if exists(name) is False:
                continue                      # it went with the body
            try:
                pd.execute("catia_delete_feature", {"feature_name": name})
            except Exception:  # noqa: BLE001 - the check below is the answer
                pass

        # "I CALLED DELETE" IS NOT "IT IS GONE". Ask again, in the same
        # dependents-first order, before this speaks about the tree at all.
        still: list[str] = []
        unchecked: list[str] = []
        for name in reversed(created):
            present = exists(name)
            if present is None:
                unchecked.append(f"'{name}'")
            elif present:
                still.append(f"'{name}'")
        body_still = bool(body_name) and self._body_exists(part, body_name)

        # AND THE TREE HAS TO STILL UPDATE. A leftover element that cannot update
        # is worse than one that can: CATIA stops every later update at it. The
        # 2026-11-11 report is exactly this pair - "Nothing this call created was
        # left behind" in the same reply that left 'OvalOnSkin3D_at0.5' in the
        # tree, and catia_update_part naming it as the blocker 2/2.
        culprits = self._tree_update_culprits(part)

        bodies = [str(part.Bodies.Item(i).Name)
                  for i in range(1, int(getattr(part.Bodies, "Count", 0)) + 1)]
        body_text = (" Bodies now: " + (", ".join(bodies) if bodies else "none")
                     + ".")

        if (not body_still and not still and not unchecked
                and culprits is None):
            return (" Nothing this call created was left behind"
                    + (" (the cutter body had already been consumed by the "
                       "boolean, so there was nothing to delete)" if consumed else "")
                    + ", and the part still updates." + body_text)

        parts: list[str] = []
        if body_still:
            parts.append(f"The cutter body '{body_name}' is still in the tree")
        if still:
            parts.append("The delete ran but these are STILL in the tree: "
                         + ", ".join(still))
        if unchecked:
            parts.append("These could not be checked - their delete failed and this "
                         "part cannot answer for a name: " + ", ".join(unchecked))
        if culprits:
            from catia_mcp.update_errors import describe

            parts.append("And the part no longer updates: " + describe(culprits)
                         + " - every later update stops there, so delete "
                         + ("it" if len(culprits) == 1 else "them")
                         + " with catia_delete_feature and update again")
        elif culprits == []:
            parts.append("And the part no longer updates, though no single element "
                         "reproduces it on its own, so the tree is not clean either "
                         "way")
        return " " + " ".join(part + "." for part in parts) + body_text

    def _tree_update_culprits(self, part: Any) -> list[str] | None:
        """None when the part updates, else the names that fail on their own.

        ``part.Update()`` is the only thing that can vouch for the tree, and the
        walk behind ``failing_elements`` costs one COM call per element (measured
        2026-11-03: 49.9 s over 91 elements), so it only runs when the update has
        already failed. An empty list means "it fails but no element does on its
        own" - a relation between features, which this cannot name.
        """
        try:
            part.Update()
            return None
        except Exception:  # noqa: BLE001 - the walk below is the answer
            pass
        from catia_mcp.update_errors import failing_elements

        try:
            return failing_elements(part)
        except Exception:  # noqa: BLE001 - unnameable is still "not clean"
            return []

    def _body_exists(self, part: Any, name: str) -> bool:
        try:
            for i in range(1, int(part.Bodies.Count) + 1):
                if str(part.Bodies.Item(i).Name) == str(name):
                    return True
        except Exception:  # noqa: BLE001 - unreadable is not "gone"
            return True
        return False

    def _surface_engrave(self, args: dict[str, Any]) -> str:
        """A constant-depth groove along a curve that lies ON a surface.

        THE ROUTE THREE 2026-11-10 REPORTS COULD NOT FIND. They needed "cut the
        letter into the curved face" and every path via the surface was refused
        (split of a projected curve, fill of it, Sew/Wrap never update), so 0.3.95
        declined to wrap an engrave tool at all. That was right about the SURFACE
        route and wrong about the capability: measured on B30 2026-11-10, this
        chain runs end to end with tools that already existed -

            plane normal to the curve -> circle of radius = depth on it
            -> sweep that circle along the curve (a tube) -> CloseSurface
            -> catia_boolean(remove)

        and the numbers say why it works: the tube is CENTRED on a curve that lies
        ON the surface, so exactly half of it is inside the material. A r=4 trace
        on a r=40 cylinder produced a 5.9657 mm3 tube (2*pi^2*R*r^2 = 5.97) and
        removed 2.974 mm3 - the half. The depth is therefore the RADIUS, measured
        along the surface normal everywhere, which is the thing a planar pocket
        cannot do (its depth follows an axis).
        """

        # ── batch: many curves, one cutter body, one boolean ────────────────
        # An explicit but EMPTY list is a different mistake from passing no
        # curve at all, and it gets its own refusal (CURVES_REQUIRED) instead of
        # falling through to "needs 'curve'".
        if args.get("curves") is not None:
            return self._surface_engrave_many(args)
        # Arguments are settled BEFORE CATIA is touched: an argument error must
        # not depend on a document being open, and 'helpers' has three legal
        # values, one of which is the default.
        curve = args.get("curve")
        if not curve:
            raise ArgumentRejected(
                "catia_surface_engrave needs 'curve' (or 'curves' for several): "
                "the element that lies ON the surface - normally the one "
                "catia_gsd_project produced. Nothing was created.",
                code="CURVE_REQUIRED", stage="validate")
        curve = str(curve)
        depth, position, helpers = self._engrave_common(args)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        target = (self._body_by_name(part, str(target_name)) if target_name
                  else self.conn.get_active_part_body())
        curve_ref = self._ref(curve)
        length = self._curve_length_mm(curve_ref)

        base = str(args.get("name") or f"Engrave_{curve}")
        taken = {str(part.Bodies.Item(i).Name)
                 for i in range(1, int(part.Bodies.Count) + 1)}
        body_name = base
        suffix = 2
        while body_name in taken:
            body_name = f"{base}.{suffix}"
            suffix += 1

        created: list[str] = []
        # Whether a cutter body was ever made. The refusal can happen earlier (a
        # curve that cannot carry a point), and then there is nothing for the
        # boolean to have consumed - the cleanup must not say there was.
        body_created = False
        # The boolean's own reply names the feature CATIA actually created, and
        # this is the only chance to keep it: the caller needs it to undo a groove
        # that turned out to be a cavity (2026-11-11, §2.5).
        boolean_reply: str | None = None
        tube_facts = ""
        try:
            tube_name = self._engrave_cutter(curve, base, depth, position, created)

            from catia_mcp.tools.part_design import PartDesignTools

            pd = PartDesignTools(self.conn)
            pd.execute("catia_new_body", {"name": body_name})
            body_created = True
            self._close_tube(curve, tube_name)

            # MEASURE THE CUTTER BEFORE THE BOOLEAN EATS IT. catia_boolean
            # consumes the tool body, so once it reports NO_MATERIAL the tube is
            # gone and its numbers are unrecoverable - which is why the report got
            # "shares no VOLUME" and nothing else. Three numbers make the failure
            # actionable: how big the tube is, how far it is from the material,
            # and over what length it was swept.
            # The measurement must never become the failure: if any of it cannot
            # be read, the boolean's own code is what the caller needs to see.
            try:
                tube_body = self._body_by_name(part, body_name)
                tube_volume = pd._body_volume_mm3(part, tube_body)
                tube_gap = self._cutter_gap(
                    part.CreateReferenceFromObject(tube_body),
                    part.CreateReferenceFromObject(target))
            except Exception:  # noqa: BLE001 - diagnostics, not the operation
                tube_volume, tube_gap = None, None
            tube_facts = (
                " The cutter was measured before it was consumed:"
                + (f" a {tube_volume:.4f} mm3 tube" if tube_volume is not None
                   else " a tube whose volume could not be read")
                + (f" swept over {length:.3f} mm of curve" if length else "")
                + (f", its body {tube_gap:.4f} mm from '{target.Name}' at the "
                   "closest point" if tube_gap is not None else
                   ", and its distance to '" + str(target.Name) + "' could not be "
                   "measured")
                + (". A tube that touches at 0.0000 mm and still removes nothing is "
                   "GRAZING the body, not buried in it: the curve it swept along "
                   "meets the body at a point or two instead of running through "
                   "it. Compare the swept length above with the length of the "
                   "element you projected - a curve that is a small fraction of it "
                   "is a fragment that merely touches, which is what a projection "
                   "onto a curved face can produce (measured on a lofted bottle "
                   "face 2026-11-10: 4.000 mm of a 63.947 mm outline)"
                   if tube_gap is not None and tube_gap < 0.05 else "."))
            pd.execute("catia_set_active_body", {"name": str(target.Name)})
            before = pd._body_volume_mm3(part, target)
            boolean_reply = pd.execute(
                "catia_boolean", {"operation": "remove",
                                  "tool_body": body_name,
                                  "target_body": str(target.Name)})
            after = pd._body_volume_mm3(part, target)
        except Exception as error:
            note = self._engrave_cleanup(created, body_name, body_created)
            # Keep the specific code the boolean or a GSD step already chose -
            # TOOL_DOES_NOT_TOUCH ("'FarEngrave' is 200.0579 mm away") is a much
            # better answer than a wrapper's ENGRAVE_FAILED. FeatureRejected is
            # NOT a CodedError subclass (it carries .code without inheriting it),
            # so the test is on the attribute, not the class.
            if getattr(error, "code", None):
                error.args = (str(error) + tube_facts + note,)
                raise
            raise PreconditionRejected(
                f"Engraving along '{curve}' failed: "
                f"{str(error).splitlines()[0][:160]}.{tube_facts}{note}",
                code="ENGRAVE_FAILED", stage="execute", modified=False,
                next_actions=[
                    "Check that the curve really lies ON the target body - a "
                    "curve that floats above it removes nothing, and one that "
                    "misses it entirely cannot be swept into a cutter",
                    "Build the curve with catia_gsd_project onto the surface "
                    "first; it is what makes the depth follow the normal",
                ],
            ) from error

        removed = (before - after) if (before is not None and after is not None) else None
        # THE PREDICTION COMES FROM THE CUTTER, NOT FROM THE LENGTH. The cutter
        # body was measured before the boolean ate it, so its volume is what was
        # actually swept; length * pi * r^2 is only that estimate, and it is not
        # even available when the curve is a sketch whose length cannot be read
        # (measured 2026-11-11: a 60 mm sketch line left `length` None, the ratio
        # check silently skipped, and the reply still claimed "HALF of it is
        # inside the material" for a cut that removed the whole tube).
        if tube_volume is not None and tube_volume > 0:
            expected = tube_volume / 2.0
        elif length:
            expected = length * math.pi * depth * depth / 2.0
        else:
            expected = None

        # THE BOOLEAN'S OWN NAME FOR WHAT IT MADE. Until 0.3.104 the reply called
        # the groove "a 0.4 mm deep groove" and never said which feature held it,
        # so taking one back out meant guessing or running list_features: the
        # 2026-11-11 report asked to delete 'GlyphA_Engrave0' (the name it passed
        # as `name`), got "Deleted 0 element(s)", and found the real nodes were
        # 移除.2 .. 移除.7.
        boolean_feature = None
        found = re.search(r"\(feature '([^']+)'\)", str(boolean_reply or ""))
        if found:
            boolean_feature = found.group(1)
        undo = (f" The feature this call created is '{boolean_feature}': "
                f"catia_delete_feature('{boolean_feature}') takes it back out."
                if boolean_feature else
                " catia_list_features shows the feature this call created.")

        body_line = (f"Removed {removed:.3f} mm3" if removed is not None
                     else "Removed an amount that could not be measured")
        if removed is not None and expected:
            body_line += (f" against the {expected:.3f} mm3 a {depth:g} mm tube "
                          "lying half in the material predicts")

        # No "removed nothing" branch here: catia_boolean(remove) already measures
        # the body either side of itself and refuses with NO_MATERIAL, so anything
        # reaching this line took material off. A second check would be dead code
        # (0.3.96 removed one of those rather than keeping it as decoration).
        kind, verdict, tail = _engrave_outcome(removed, expected, depth)
        if kind in ("buried", "floating"):
            verdict += undo
        length_text = (f"{length:.3f} mm of it" if length is not None
                       else "it")
        return (
            f"Engraved along '{curve}' into '{target.Name}': a {depth:g} mm deep "
            f"groove over {length_text}. {body_line}.{verdict}{tail} This is a "
            "groove ALONG the curve, not a filled glyph: for a letter, pass its "
            "OUTLINE (catia_sketch_strokes draws one in a call) - not its middle."
            + self._engrave_helpers(created, helpers)
        )

    def _engrave_common(self, args: dict[str, Any]) -> tuple[float, float, str]:
        """depth, position and helpers - the arguments both engrave paths share.

        One copy for the single-curve call and the batch one, so a depth of 0 is
        refused with the same code whichever way the caller arrived. ``depth`` is
        read with .get on purpose: a missing key used to escape as a KeyError,
        which is neither a CodedError nor anything a caller can act on.
        """
        try:
            depth = float(args.get("depth"))
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "catia_surface_engrave needs 'depth': the groove depth in mm, "
                "which is also the sweep radius. Got "
                f"{args.get('depth')!r}")
        if depth <= 0:
            raise ArgumentOutOfRange(
                f"depth must be positive; got {depth}. A groove of depth 0 would "
                "remove nothing.", code="DEPTH_OUT_OF_RANGE", stage="validate")
        position = float(args.get("position", 0.5))
        if not 0.0 < position < 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the curve's length (0.5 = its middle) "
                f"and must lie strictly between 0 and 1; got {position}. It only "
                "places the plane that orients the profile.",
                code="POSITION_OUT_OF_RANGE", stage="validate")
        helpers = str(args.get("helpers") or "hide")
        if helpers not in ("hide", "show", "keep"):
            raise ArgumentRejected(
                f"helpers must be 'hide', 'show' or 'keep'; got {helpers!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        return depth, position, helpers

    def _engrave_cutter(self, curve: str, prefix: str, depth: float,
                        position: float, created: list[str]) -> str:
        """plane -> point-on-curve -> circle -> tube, for ONE curve.

        Returns the tube's name and appends every element it made to ``created``
        in DEPENDENCY order (point, plane, profile, tube), because
        ``_engrave_cleanup`` deletes that list backwards: taking the point out
        before the plane that references it raises CATIA's modal 警告
        ('已移除授权输入 "参考点"'), which is what the 2026-11-10 bottle
        report photographed.

        One function for both engrave paths on purpose: the POINT_ON_CURVE matrix
        below is a claim about which curves work, and a second copy of it is a
        second thing to forget to update.
        """
        plane_name = f"{prefix}_N"
        profile_name = f"{prefix}_P"
        tube_name = f"{prefix}_T"
        try:
            plane_reply = self._plane_normal_to_curve(
                {"curve": curve, "position": position, "name": plane_name})
        except CodedError as error:
            # WHICH CURVES CAN CARRY A POINT-ON-CURVE PARAMETER, measured on
            # B30 2026-11-11 one fresh document per case (a failed update is
            # document-wide, so eleven cases in one part measured the first
            # failure eleven times). WORK: gsd_line, extract of a gsd_line,
            # an OPEN gsd_spline, and a SKETCH outline projected onto a face.
            # REFUSE: gsd_circle, its extract, a CLOSED gsd_spline, and the
            # projection of any of those - including a closed spline's, so
            # "it came from catia_gsd_project" is NOT the test. The 0.3.100
            # message said the projection was what mattered; the 2026-11-11
            # report followed that advice and got refused, so it is written
            # as the matrix now.
            if getattr(error, "code", "") != "POINT_ON_CURVE_FAILED":
                raise
            modified = bool(getattr(error, "modified", False))
            stranded = re.search(r"already added \('([^']+)'\)", str(error))
            raise PreconditionRejected(
                f"'{curve}' cannot carry a point-on-curve parameter, which this "
                "route needs: the profile plane is built normal to the curve at "
                "that point. Which curves do, measured on B30 2026-11-11 one "
                "fresh document per case: a catia_gsd_line yes, the extract of "
                "one yes, an OPEN 3D spline yes, and a SKETCH outline projected "
                "onto the face yes. A catia_gsd_circle no, its extract no, a "
                "CLOSED spline no, and the projection of any of those onto a "
                "face no - including a closed spline's projection, so 'it came "
                "from catia_gsd_project' is not what decides. What the working "
                "ones share is an OPEN curve, or a sketch outline projected "
                "onto the surface."
                + (f" The point this call added ('{stranded.group(1)}') could "
                   "not be removed - delete it with catia_delete_feature "
                   "before updating the part." if modified and stranded else
                   "" if not modified else
                   " A point this call added may still be in the tree - check "
                   "before the next update."),
                code="ENGRAVE_CURVE_UNPARAMETRISABLE", stage="execute",
                modified=modified,
                next_actions=[
                    "Draw the outline in a SKETCH and project THAT onto the "
                    "face: a projected sketch outline carries the parameter "
                    "(measured 2026-11-11) and is the route this tool is built "
                    "for",
                    "Or engrave along a catia_gsd_line / an OPEN catia_gsd_spline: "
                    "both carry it. A CLOSED curve does not - that includes "
                    "catia_gsd_circle and catia_gsd_spline(closed=true), and "
                    "their projections",
                ]) from error
        # The point the plane tool made is named after the curve and the
        # position, and it is the only thing the profile can be centred on
        # that is guaranteed to lie ON the curve.
        origin = re.search(r"origin '([^']+)'", plane_reply or "")
        centre = origin.group(1) if origin else f"{curve}_at{position:g}"
        created.append(centre)
        created.append(plane_name)
        self._circle({"center": centre, "support_plane": plane_name,
                      "radius": depth, "name": profile_name})
        created.append(profile_name)
        self._sweep({"profile": profile_name, "guide": curve,
                     "name": tube_name})
        created.append(tube_name)
        return tube_name

    def _close_tube(self, curve: str, tube_name: str) -> None:
        """Turn one swept tube into a solid, or say why it would not close.

        Shared by both engrave paths for the same reason ``_engrave_cutter`` is:
        the sentence below is a measured claim (open guides are FINE - an earlier
        version of it blamed them and was wrong), and two copies of a correction
        are two chances to keep the wrong one.
        """
        try:
            self._close_surface({"surface": tube_name})
        except Exception as error:  # noqa: BLE001 - this is the usual break
            raise PreconditionRejected(
                f"The sweep along '{curve}' produced a surface that CloseSurface "
                f"will not close ({str(error).splitlines()[0][:120]}). OPEN "
                "guides are normally FINE - CloseSurface closes the two ends of "
                "the pipe by itself, measured on B30 2026-11-11 with a 50 mm "
                "segment (19.5829 mm3 removed) and a 65.682 mm open spline "
                "(25.6436 mm3) - so this is about the surface the sweep "
                "actually made, not about the curve being open. An earlier "
                "version of this message blamed open guides and was wrong. "
                "Check that the sweep produced a real pipe (its area, or its "
                "distance to the body) before retrying.",
                code="ENGRAVE_TUBE_NOT_CLOSED", stage="execute",
                modified=False) from error

    #: How many stations a variable sweep will build. Each station is a point, a
    #: plane and a circle, and the whole thing is ONE loft; 200 is far past any
    #: real transition and stops a typo from turning into a ten-minute build.
    _SWEEP_MAX_STATIONS = 200

    #: Points per elliptic station. 64 puts them 5.6 degrees apart, and a closed
    #: spline through points that sit ON the curve is that curve: measured on B30
    #: 2026-11-14, a 10 x 6 ellipse came back 51.0540 mm long against the exact
    #: 51.0543, and a two-section loft through two such splines held 1099.56 mm3
    #: against the analytic 1099.56 -0.000 %. This is the ONE shape where an
    #: interpolating spline is the right primitive. The caution in
    #: catia_gsd_spline's description is about POLYGONS, where the corners are a
    #: specification and the interpolation bulges across them (a 20 x 12 closed
    #: spline measured 24.04 x 21.46); an ellipse has nothing to bulge across.
    _ELLIPSE_POINTS = 64

    @classmethod
    def _sweep_stations(cls, raw: Any) -> list[tuple[float, float, float]]:
        """``[(t, rx, ry), ...]`` from ``[r, ...]``, ``[[t, r], ...]`` or
        ``[[t, rx, ry], ...]``.

        Kept pure so the accept/refuse line can be tested without CATIA: a station
        table is the one part of a variable sweep that cannot be inspected
        afterwards, and getting it wrong produces a solid that looks plausible.

        A CIRCLE IS AN ELLIPSE with equal semi-axes, so there is one shape here and
        not two. That is not tidiness: two shapes would mean two volume formulas
        and two sets of message numbers, and 0.3.124 already had to correct a
        volume comparison once. ``rx == ry`` still BUILDS a circle (a GSD circle
        is exact and one element), it is only the TABLE that is unified.
        """
        if not isinstance(raw, (list, tuple)):
            raise ArgumentRejected(
                "'sections' must be a list: [[t, radius], ...] with t a fraction of "
                "the spine's length in 0..1, [[t, rx, ry], ...] for elliptic "
                "stations, or [r0, r1, ...] spread evenly. "
                "Nothing was created.", code="BAD_SECTIONS", stage="validate")
        if len(raw) < 2:
            raise ArgumentRejected(
                f"'sections' has {len(raw)} station(s); a sweep needs at least two, "
                "because one station is a disc and not a solid. Nothing was "
                "created.", code="BAD_SECTIONS", stage="validate")
        if len(raw) > cls._SWEEP_MAX_STATIONS:
            raise ArgumentOutOfRange(
                f"'sections' has {len(raw)} stations; the limit is "
                f"{cls._SWEEP_MAX_STATIONS}. Nothing was created.",
                code="TOO_MANY_STATIONS", stage="validate")

        def is_number(value: Any) -> bool:
            return isinstance(value, (int, float)) and not isinstance(value, bool)

        uniform = all(is_number(item) for item in raw)
        partial = any(is_number(item) for item in raw)
        if not uniform and partial:
            raise ArgumentRejected(
                "'sections' mixes bare radii with [t, radius] pairs. Use one form: "
                "either [[t, radius], ...] throughout, or [r0, r1, ...] throughout "
                "- a mixed list has no single reading. Nothing was created.",
                code="BAD_SECTIONS", stage="validate")

        stations: list[tuple[float, float, float]] = []
        for index, item in enumerate(raw):
            if uniform:
                t, rx, ry = index / (len(raw) - 1), item, item
            else:
                if not isinstance(item, (list, tuple)) or len(item) not in (2, 3):
                    raise ArgumentRejected(
                        f"sections[{index}] is {item!r}; a station is "
                        "[t, radius], [t, rx, ry] or a bare radius. Nothing was "
                        "created.",
                        code="BAD_SECTIONS", stage="validate")
                if len(item) == 2:
                    t, rx = item
                    ry = rx
                else:
                    t, rx, ry = item
            try:
                t, rx, ry = float(t), float(rx), float(ry)
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"sections[{index}] is not numeric: {item!r}. Nothing was "
                    "created.", code="BAD_SECTIONS", stage="validate") from error
            if not 0.0 <= t <= 1.0:
                raise ArgumentOutOfRange(
                    f"sections[{index}] has t={t:g}; t is a FRACTION of the spine's "
                    "length, so it runs from 0 (start) to 1 (end). Nothing was "
                    "created.", code="T_OUT_OF_RANGE", stage="validate")
            for label, value in (("rx", rx), ("ry", ry)):
                if value <= 0:
                    raise ArgumentOutOfRange(
                        f"sections[{index}] has {label} {value:g}; a station needs "
                        "a positive semi-axis - zero would collapse the solid to a "
                        f"line. {'rx and ry are SEMI-axes, not full widths' if rx != ry else ''}"
                        " Nothing was created.".lstrip(),
                        code="RADIUS_OUT_OF_RANGE", stage="validate")
            if stations and t <= stations[-1][0]:
                raise ArgumentRejected(
                    f"sections[{index}] has t={t:g} after t={stations[-1][0]:g}; "
                    "stations must run strictly forward along the spine, or the "
                    "loft doubles back on itself. Nothing was created.",
                    code="T_NOT_INCREASING", stage="validate")
            stations.append((t, rx, ry))
        return stations

    @classmethod
    def _swept_volume(cls, stations: list[tuple[float, float, float]],
                      length: float) -> float:
        """Volume of the loft, as pi*h/6*(f0 + 4*fmid + f1) per segment, f = rx*ry.

        Simpson is EXACT here and not an approximation: rx and ry are linear along
        a segment, so their product is a quadratic, which Simpson integrates with
        no error. With rx == ry this collapses algebraically to the truncated-cone
        sum pi*h/3*(r0^2 + r0*r1 + r1^2) that 0.3.124 compared against - measured
        identity on B30 2026-11-14 for the documented case (r 8 -> 16 over 40 mm:
        18765.7 from both, CATIA 18765.8). So the circle case is not a branch
        here; it is the same formula with one fewer term.
        """
        total = 0.0
        for (t0, x0, y0), (t1, x1, y1) in zip(stations, stations[1:]):
            height = (t1 - t0) * length
            f0, f1 = x0 * y0, x1 * y1
            fmid = ((x0 + x1) / 2.0) * ((y0 + y1) / 2.0)
            total += math.pi * height / 6.0 * (f0 + 4.0 * fmid + f1)
        return total

    @classmethod
    def _carry_frame(cls, previous: list[float],
                     normal: list[float]) -> list[float] | None:
        """Rotate ``previous`` onto the plane with ``normal`` the short way.

        Stations do not share a plane on a curved spine, and the axes a station
        uses have to follow the spine or the loft twists between two sections that
        look right on their own. Measured on B30 2026-11-14: a datum plane normal
        to a TILTED straight line reports the same two unit axes at every station
        (u = (0.8086, -0.1427, -0.5708), dot products with the tangent 0.0000), so
        on a straight spine this is an identity operation - it only starts doing
        work where the spine bends.

        Returns None when the two directions are parallel within 1e-9, which is a
        90-degree bend: there the caller has to pick a new axis, because "the
        smallest rotation" has no unique answer.
        """
        dot = sum(a * b for a, b in zip(previous, normal))
        carried = [a - dot * b for a, b in zip(previous, normal)]
        size = math.sqrt(sum(value * value for value in carried))
        if size < 1e-9:
            return None
        return [value / size for value in carried]

    @classmethod
    def _ellipse_ring(cls, centre: list[float], u: list[float], v: list[float],
                      rx: float, ry: float,
                      count: int | None = None) -> list[list[float]]:
        """``count`` points on the ellipse ``centre + rx cos u + ry sin v``.

        The points sit ON the curve, which is what makes the spline through them an
        ellipse rather than an approximation of one.
        """
        n = cls._ELLIPSE_POINTS if count is None else count
        ring: list[list[float]] = []
        for index in range(n):
            angle = 2.0 * math.pi * index / n
            a, b = rx * math.cos(angle), ry * math.sin(angle)
            ring.append([centre[0] + a * u[0] + b * v[0],
                         centre[1] + a * u[1] + b * v[1],
                         centre[2] + a * u[2] + b * v[2]])
        return ring

    def _station_frame(self, spa: Any, part: Any, point: Any, plane: Any,
                       carry: list[float] | None,
                       requested_axis: list[float] | None, index: int, t: float
                       ) -> tuple[list[float], list[float], list[float]]:
        """``(centre, u, v)`` for an elliptic station - measured, never assumed.

        Two reads CATIA has to supply, and neither is a property:

          centre   GetMeasurable(point-on-curve).GetPoint()        -> 3 values
          u, v     GetMeasurable(normal plane).GetPlane()          -> 9 values
                   (origin[0:3], first axis[3:6], second axis[6:9])

        Measured on B30 2026-11-14 against a spine tilted 0,0,0 -> 30,10,40:
        GetPoint answered exactly (t=0.5 gave (15, 5, 20)); GetPlane answered the
        station's origin plus two ORTHONORMAL axes (|u| = |v| = 1, u.v = u.T =
        v.T = 0.0000) and the SAME two axes at all four stations of that straight
        line. Both work ONLY through SystemService.Evaluate: calling them directly
        raises 方法 GetPoint 失败 / 方法 GetPlane 失败, which is what the first
        version of this probe did.

        ``carry`` is the previous station's u. On a curved spine the stations do
        not share a plane, and re-using a fixed axis would rotate the section
        between them - so the previous axis is projected onto the new plane. None
        means "first station": CATIA's own axis is used unless the caller named
        one with ``major_axis``.
        """
        from catia_mcp.tools.measurement import read_measurable_array

        if spa is None:
            raise PreconditionRejected(
                f"station {index} (t={t:g}) is an ELLIPSE, so its two semi-axes "
                "have to be placed on the plane normal to the spine - and this "
                "document's SPAWorkbench could not be opened, which is the only "
                "way to read where that plane is. No station was built. Use "
                "circular sections (rx == ry) here, or build the sections with "
                "catia_sketch_ellipse and loft them with catia_solid_loft.",
                code="STATION_FRAME_UNAVAILABLE", stage="execute", modified=False)

        try:
            centre = read_measurable_array(
                self.conn.app, spa.GetMeasurable(
                    part.CreateReferenceFromObject(point)), "GetPoint", 3)
        except Exception as error:  # noqa: BLE001 - say which read failed
            raise PreconditionRejected(
                f"the centre of station {index} (t={t:g}) could not be read "
                f"({str(error).splitlines()[0][:100]}), so an elliptic section "
                "there would be placed on a guess. No station was built. The "
                "point itself exists in the tree; this is about reading it back.",
                code="STATION_CENTRE_UNREADABLE", stage="execute",
                modified=False) from error

        try:
            measured = read_measurable_array(
                self.conn.app, spa.GetMeasurable(
                    part.CreateReferenceFromObject(plane)), "GetPlane", 9)
        except Exception as error:  # noqa: BLE001 - say which read failed
            raise PreconditionRejected(
                f"the plane normal to the spine at station {index} (t={t:g}) "
                f"could not be measured ({str(error).splitlines()[0][:100]}), so "
                "there is no frame for the semi-axes. No station was built. Pass "
                "circular sections (rx == ry) if this spine is the problem.",
                code="STATION_PLANE_UNMEASURABLE", stage="execute",
                modified=False) from error

        u_raw = measured[3:6]
        v_raw = measured[6:9]
        normal = [u_raw[1] * v_raw[2] - u_raw[2] * v_raw[1],
                  u_raw[2] * v_raw[0] - u_raw[0] * v_raw[2],
                  u_raw[0] * v_raw[1] - u_raw[1] * v_raw[0]]
        size = math.sqrt(sum(value * value for value in normal))
        if size < 1e-9:
            raise PreconditionRejected(
                f"the plane at station {index} (t={t:g}) came back with a "
                "degenerate frame - its two axes are parallel, so there is no "
                "normal to place an ellipse on. No station was built.",
                code="STATION_PLANE_DEGENERATE", stage="execute", modified=False)
        normal = [value / size for value in normal]

        if carry is None:
            if requested_axis is None:
                axis = [value / math.sqrt(sum(v * v for v in u_raw))
                        for value in u_raw]
            else:
                dot = sum(a * b for a, b in zip(requested_axis, normal))
                projected = [a - dot * b for a, b in zip(requested_axis, normal)]
                length = math.sqrt(sum(value * value for value in projected))
                if length < 1e-9:
                    raise ArgumentRejected(
                        "'major_axis' is PARALLEL to the spine at the first "
                        "station, so it cannot point along a semi-axis in that "
                        "station's plane. Pass a direction across the spine. "
                        "Nothing was created.",
                        code="MAJOR_AXIS_ALONG_SPINE", stage="validate")
                axis = [value / length for value in projected]
        else:
            carried = self._carry_frame(carry, normal)
            if carried is None:
                raise PreconditionRejected(
                    f"station {index} (t={t:g}) is turned about 90 degrees from "
                    "station 1, so the section's own axes have no continuous "
                    "carry-over and the loft would twist there. No station was "
                    "built. Split the sweep into two calls at the bend, or use "
                    "circular sections (rx == ry), which have no orientation.",
                    code="STATION_FRAME_BROKEN", stage="execute", modified=False)
            axis = carried

        second = [normal[1] * axis[2] - normal[2] * axis[1],
                  normal[2] * axis[0] - normal[0] * axis[2],
                  normal[0] * axis[1] - normal[1] * axis[0]]
        size = math.sqrt(sum(value * value for value in second))
        second = [value / size for value in second]
        return centre, axis, second

    def _solid_sweep_variable(self, args: dict[str, Any]) -> str:
        """N stations along a spine, one loft through them.

        Not a new CATIA capability - it is the chain the 2026-11-13 report did by
        hand (17 sections, 380 coordinates, then 15 sections and 1 440 more for a
        flare body), with the stations generated instead of typed. The volume is
        compared with the ruled-cone sum, because that sum is what a loft through
        circles IS when it works, and a number that misses it is a station that
        did not take.

        A station may be an ELLIPSE since 0.3.126 (the 2026-11-14 report's P0-4:
        an earbud stem is 5.4 x 4.8 mm, and every station used to be a circle).
        GSD has no ellipse primitive, so an elliptic station is a CLOSED SPLINE
        through 64 points that lie on the ellipse - and points that lie on a curve
        make the spline that curve, measured at -0.001 % of the exact perimeter.
        A conic would have been the other candidate and cannot be used: a conic is
        an open curve, so a loft through it does not close into a solid.
        """
        self.conn.ensure_connected()
        spine = args.get("spine")
        if not isinstance(spine, str) or not spine.strip():
            raise ArgumentRejected(
                "'spine' must be the tree name of a curve - an open catia_gsd_line "
                "or an open catia_gsd_spline. Nothing was created.",
                code="SPINE_REQUIRED", stage="validate")
        spine = spine.strip()
        stations = self._sweep_stations(args.get("sections"))

        part = self.conn.get_active_part()
        base = str(args.get("name") or "Sweep")

        # WHICH BODY, RESOLVED BEFORE ANYTHING IS BUILT: a name that does not
        # exist has to cost nothing, and it is checked here rather than after
        # twenty helpers are in the tree.
        body = None
        wanted_body = args.get("body")
        if wanted_body:
            for index in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(index)
                if str(candidate.Name) == str(wanted_body):
                    body = candidate
                    break
            if body is None:
                raise ArgumentRejected(
                    f"no body named '{wanted_body}' in this part - use "
                    "catia_list_bodies for the names. Nothing was created.",
                    code="BODY_NOT_FOUND", stage="validate")
        else:
            body = part.Bodies.Add()
            try:
                body.Name = f"{base}.Body"
            except Exception:  # noqa: BLE001 - the auto name is good enough
                pass

        factory = self._factory()
        geoset = self._get_geoset()
        spine_ref = self._ref(spine)
        length = None
        spa = None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            length = float(spa.GetMeasurable(spine_ref).Length)
        except Exception:  # noqa: BLE001 - the build still works without it
            length = None

        # The axis the FIRST elliptic station's rx runs along, projected onto that
        # station's plane. Absent, CATIA's own first axis is used - which is stable
        # on a straight spine but is CATIA's choice, not the caller's.
        requested_axis = args.get("major_axis")
        if requested_axis is not None:
            if (not isinstance(requested_axis, (list, tuple))
                    or len(requested_axis) != 3):
                raise ArgumentRejected(
                    "'major_axis' must be [x, y, z] - a direction in mm, not a "
                    "point. It is projected onto the first station's plane to "
                    "become that station's rx. Nothing was created.",
                    code="BAD_MAJOR_AXIS", stage="validate")
            try:
                requested_axis = [float(value) for value in requested_axis]
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'major_axis' is not numeric: {requested_axis!r}. Nothing was "
                    "created.", code="BAD_MAJOR_AXIS", stage="validate") from error
            if math.sqrt(sum(value * value for value in requested_axis)) < 1e-9:
                raise ArgumentRejected(
                    "'major_axis' is the zero vector, which has no direction. "
                    "Nothing was created.", code="BAD_MAJOR_AXIS", stage="validate")

        helpers: list[str] = []
        section_names: list[str] = []
        rows: list[str] = []
        carry: list[float] | None = None
        for index, (t, rx, ry) in enumerate(stations, start=1):
            tag = f"{base}_{index:02d}"
            try:
                point = factory.AddNewPointOnCurveFromPercent(spine_ref, t, 0)
            except Exception as error:  # noqa: BLE001 - the spine is the blocker
                raise PreconditionRejected(
                    f"CATIA refused a point at t={t:g} along '{spine}' "
                    f"({str(error).splitlines()[0][:100]}), so no station was "
                    "built. A variable sweep places its profile plane NORMAL TO "
                    "THE SPINE at that point, so the spine has to carry a "
                    "point-on-curve parameter: an open catia_gsd_line or an open "
                    "catia_gsd_spline does, a circle and a CLOSED spline do not "
                    "(measured on B30 2026-11-11, one fresh document per case). "
                    + (f"{len(helpers)} helper element(s) were already built and are "
                       "still in the tree." if helpers else
                       "Nothing had been created yet."),
                    code="POINT_ON_CURVE_FAILED", stage="execute",
                    modified=bool(helpers)) from error
            point_name, _ = self._free_name(part, f"{tag}_P")
            point.Name = point_name
            geoset.AppendHybridShape(point)
            try:
                part.UpdateObject(point)
            except Exception as error:  # noqa: BLE001 - a closed spine lands here
                # THE POINT IS ALREADY IN THE TREE WHEN THIS RAISES. Measured on
                # B30 2026-11-14: a gsd circle as the spine left 'Bad_01_P' behind
                # and the caller got a raw COM error instead of a sentence. Take
                # it out, then say what a spine has to be.
                self._drop_element(point)
                gone = self._name_gone(part, point_name)
                raise PreconditionRejected(
                    f"CATIA could not place a point at t={t:g} along '{spine}' "
                    f"({str(error).splitlines()[0][:100]}), so the sweep stopped "
                    "before any station was complete. A variable sweep places its "
                    "profile plane NORMAL TO THE SPINE there, so the spine has to "
                    "carry a point-on-curve parameter: an open catia_gsd_line or an "
                    "open catia_gsd_spline does, a circle and a CLOSED spline do "
                    "not (measured on B30 2026-11-11, one fresh document per case). "
                    + (f"The point this call had already added ('{point_name}') was "
                       "removed again, so the tree is as it was." if gone else
                       f"THE POINT THIS CALL ADDED ('{point_name}') COULD NOT BE "
                       "REMOVED - if it is still in the tree it will stop every "
                       "later update; delete it with catia_delete_feature.")
                    + (f" {len(helpers)} earlier helper element(s) are still in the "
                       "tree." if helpers else ""),
                    code="POINT_ON_CURVE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(point_name)

            plane = factory.AddNewPlaneNormal(
                spine_ref, part.CreateReferenceFromObject(point))
            plane_name, _ = self._free_name(part, f"{tag}_N")
            plane.Name = plane_name
            geoset.AppendHybridShape(plane)
            try:
                part.UpdateObject(plane)
            except Exception as error:  # noqa: BLE001 - reported, not a stack trace
                self._drop_element(plane)
                gone = self._name_gone(part, plane_name)
                raise PreconditionRejected(
                    f"the plane normal to '{spine}' at t={t:g} could not be built "
                    f"({str(error).splitlines()[0][:100]}), so the sweep stopped at "
                    f"station {index}. "
                    + (f"That plane ('{plane_name}') was removed again; "
                       if gone else
                       f"THAT PLANE ('{plane_name}') MAY STILL BE IN THE TREE - "
                       "delete it with catia_delete_feature if it is. ")
                    + f"{len(helpers)} helper element(s) from this call remain.",
                    code="STATION_PLANE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(plane_name)

            if rx == ry:
                # THE EXACT PATH, UNCHANGED: a GSD circle is one element and
                # exactly a circle, so equal semi-axes still build one.
                profile = factory.AddNewCircleCtrRad(
                    part.CreateReferenceFromObject(point),
                    part.CreateReferenceFromObject(plane), False, rx)
                profile.SetLimitation(1)
                kind, shape_word = "circle", f"circle of radius {rx:g}"
            else:
                # AN ELLIPSE IS A CLOSED SPLINE THROUGH POINTS THAT LIE ON IT.
                # GSD has no ellipse primitive: measured on B30 2026-11-14, the
                # factory answers "no" to AddNewEllipse while AddNewConic and
                # AddNewSpline answer yes - and a conic is an OPEN curve, so it
                # cannot be a loft section that closes into a solid.
                centre, u_axis, v_axis = self._station_frame(
                    spa, part, point, plane, carry, requested_axis, index, t)
                carry = u_axis
                ring = self._ellipse_ring(centre, u_axis, v_axis, rx, ry)
                profile = factory.AddNewSpline()
                for ref in self._point_refs(ring, False):
                    profile.AddPoint(ref)
                profile.SetClosing(1)
                kind = "ellipse"
                shape_word = (f"ellipse rx={rx:g} ry={ry:g} through "
                              f"{len(ring)} points on it")

            profile_name, _ = self._free_name(part, f"{tag}_S")
            profile_name = str(profile_name)
            profile.Name = profile_name
            geoset.AppendHybridShape(profile)
            try:
                part.UpdateObject(profile)
            except Exception as error:  # noqa: BLE001 - reported, not a stack trace
                self._drop_element(profile)
                gone = self._name_gone(part, profile_name)
                raise PreconditionRejected(
                    f"the {shape_word} at station {index} could not be built "
                    f"({str(error).splitlines()[0][:100]}). The plane it sits on "
                    "and the point it is centred on are both valid, so the size or "
                    "the spine's local geometry is the suspect. "
                    + (f"That {kind} ('{profile_name}') was removed again; "
                       if gone else
                       f"THAT {kind.upper()} ('{profile_name}') MAY STILL BE IN "
                       "THE TREE - delete it with catia_delete_feature if it is. ")
                    + f"{len(helpers)} helper element(s) from this call remain.",
                    code="STATION_PROFILE_FAILED", stage="execute",
                    modified=bool(helpers) or not gone) from error
            helpers.append(profile_name)
            section_names.append(profile_name)
            rows.append(f"t={t:g} "
                        + (f"({t * length:.3f} mm) " if length else "")
                        + (f"r={rx:g}" if kind == "circle"
                           else f"rx={rx:g} ry={ry:g}"))

        # THE LOFT GOES INTO THE BODY CHOSEN ABOVE. _prepare_body reads
        # connection.active_body, so it has to be told, not just InWorkObject.
        self.conn.active_body = body
        try:
            part.InWorkObject = body
        except Exception:  # noqa: BLE001 - _prepare_body retries it
            pass
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        # BEFORE the loft, or the "increment" is measured against itself.
        before_volume = pd._body_volume_mm3(part, body)
        before_volume = 0.0 if before_volume is None else before_volume
        loft_reply = pd.execute("catia_solid_loft",
                                {"sections": section_names,
                                 "name": args.get("name")})

        # THE VOLUME IS JUDGED AS AN INCREMENT, not as the body's total: a body
        # that already held material unions with the new solid, and comparing the
        # SUM with the stations' own volume answers "+454 %" for a perfect sweep
        # (measured on B30 2026-11-14, 16000 + 3518.4 against a ruled 3518.6).
        volume = pd._body_volume_mm3(part, body)
        gained = None if volume is None else volume - before_volume
        expected = None
        if length is not None:
            expected = self._swept_volume(stations, length)
        # A SWEEP WITH ELLIPTIC STATIONS IS NOT JUDGED THE SAME WAY, and the
        # difference is not decoration: each station there is a spline through
        # 64 points ON the ellipse, and the closed spline interpolates them. The
        # measured agreement is -0.000 % (a 10 x 6 -> 5 x 3 loft: 1099.56 mm3
        # against the analytic 1099.56), so the tolerance stays at 2 %, but the
        # SENTENCE has to say what was compared, or "agreement means the loft IS
        # the chain of truncated cones" would describe a shape that is not round.
        elliptic = any(abs(rx - ry) > 1e-12 for _t, rx, ry in stations)
        shape_words = ("chain of truncated elliptic cones the stations describe"
                       if elliptic else
                       "chain of truncated cones the stations describe")

        verdict = ""
        if gained is None:
            verdict = (" The volume could not be measured, so whether the loft took "
                       "the stations is UNKNOWN - check it with catia_get_inertia.")
        elif expected is not None and expected > 0:
            off = (gained - expected) / expected * 100.0
            if abs(off) <= 2.0:
                verdict = (f" The solid added {gained:.1f} mm3 to "
                           f"'{getattr(body, 'Name', '?')}' (now {volume:.1f}); the "
                           f"ruled sum of these stations is {expected:.1f} mm3, "
                           f"{off:+.2f} % off. Agreement here means every station "
                           f"was TAKEN and the loft IS the {shape_words} - it does "
                           "NOT mean the surface cannot intersect itself: the "
                           "2026-11-15 report's collapsing sweep came out 1.4 % "
                           "from this sum while a whole side of the surface had "
                           "folded back. Volume is a check on the stations, not a "
                           "check on the shape."
                           + (f" Each station is a closed spline through "
                              f"{self._ELLIPSE_POINTS} points on the ellipse, "
                              "measured on B30 2026-11-14 at -0.001 % of the exact "
                              "perimeter, so the section IS an ellipse and not an "
                              "approximation of one that happens to match."
                              if elliptic else ""))
            else:
                # THE SUM ONLY MEANS SOMETHING ON A STRAIGHT SPINE. It is the sum
                # of truncated cones, which is what a loft between PARALLEL
                # sections is; on a curved spine consecutive sections are oblique
                # and the solid is legitimately bigger - measured on B30
                # 2026-11-14, a 55.642 mm bent spline with r 6 -> 9 -> 3 came out
                # +20.60 % above the sum. Saying "that is not a ruled loft" there
                # would be a false accusation, so the sentence carries both cases.
                verdict = (f" The solid added {gained:.1f} mm3 to "
                           f"'{getattr(body, 'Name', '?')}' (now {volume:.1f}); the "
                           f"ruled sum of these stations is {expected:.1f} mm3, "
                           f"{off:+.2f} % off. THAT SUM ONLY APPLIES TO A STRAIGHT "
                           "SPINE: it is the sum of truncated cones, which is what "
                           "this loft is when consecutive section planes are "
                           "parallel. On a curved spine the sections are oblique to "
                           "each other and the solid is legitimately larger "
                           "(measured 2026-11-14: a 55.642 mm bent spline, "
                           "r 6 -> 9 -> 3, came out +20.60 %). So if the spine is "
                           "straight, this gap means a station did not take; if it "
                           "is curved, do not read this as a verdict.")
                # A NEGATIVE gap is not the same evidence as a positive one, and
                # 0.3.136 answered both with "do not read this as a verdict". On a
                # curved spine the sections are oblique and can only ADD material,
                # so falling BELOW the ruled sum has no legitimate explanation -
                # the sections overlap, fold back or collapse. The 2026-11-15
                # report's own collapsing sweep came out at -18 % and the reply
                # said nothing about the shape (report C1).
                if off < -5.0:
                    verdict += (
                        f" A NEGATIVE gap of {off:+.2f} % IS a verdict: oblique "
                        "sections between stations can only make this solid BIGGER "
                        "than the sum, so material is missing where the stations say "
                        "it should be. The sections overlap, fold back, or one of "
                        "them collapsed - the solid can be perfectly valid to CATIA "
                        "and still not be the shape the stations describe. Check it "
                        "with catia_shape_audit (its circumference amplitude and "
                        "narrowest_bins show a collapse) or a screenshot before "
                        "building anything on it.")
        else:
            verdict = (f" Volume {volume:.1f} mm3; the spine's length could not be "
                       "measured, so there is no ruled sum to compare it with.")

        # THE GROWTH RATE, because it is the one shape signal the stations
        # themselves carry: a section that grows faster than it travels is what a
        # sweep folds back on (2026-11-15 report C1 - the collapsing case grew
        # 0.57 mm of radius per mm of spine, and nothing in the reply said so).
        growth = self._station_growth(stations, length)
        growth_note = ""
        if growth is not None:
            rate, at0, at1 = growth
            if rate >= 0.5:
                growth_note = (
                    f" WARNING: STEEP GROWTH between t={at0:.2f} and t={at1:.2f} - "
                    f"{rate:.2f} mm of section radius per mm along the spine. That "
                    "is the shape a sweep folds back on itself, and CATIA accepts "
                    "it without complaint. Look at the solid before building on it: "
                    "catia_shape_audit (the narrowest_bins list shows a folded "
                    "region) or catia_screenshot.")
        helper_note = self._engrave_helpers(
            helpers, str(args.get("helpers") or "hide"), owner="the loft")
        elliptic_count = sum(1 for _t, rx, ry in stations if abs(rx - ry) > 1e-12)
        return (
            f"Swept {len(stations)} stations along '{spine}'"
            + (f" ({length:.3f} mm)" if length else "")
            + (f", {elliptic_count} of them elliptic (rx along the first station's "
               f"axis, closed spline through {self._ELLIPSE_POINTS} points on the "
               "ellipse)" if elliptic_count else "")
            + ": " + ", ".join(rows) + ". "
            + " ".join(str(loft_reply).split())[:260]
            + " " + verdict + growth_note
            + f" Body '{getattr(body, 'Name', '?')}'."
            + helper_note)

    @classmethod
    def _station_growth(cls, stations: list[tuple[float, float, float]],
                        length: float | None) -> tuple[float, float, float] | None:
        """Biggest ``(mm of radius per mm of spine, t0, t1)`` between two stations.

        The stations are the only shape signal this call owns. A section that
        grows faster than it travels is where a swept surface folds back on
        itself, and CATIA builds that without an error - the 2026-11-15 report's
        collapsing sweep reached 0.57 mm/mm while the volume stayed within 1.4 %
        of the ruled sum, so this is the check the volume could not make.
        """
        if not length or len(stations) < 2:
            return None
        worst: tuple[float, float, float] | None = None
        for (t0, x0, y0), (t1, x1, y1) in zip(stations, stations[1:]):
            span = (t1 - t0) * length
            if span <= 1e-9:
                continue
            rate = max(abs(x1 - x0), abs(y1 - y0)) / span
            if worst is None or rate > worst[0]:
                worst = (rate, t0, t1)
        return worst

    def _solid_tube(self, args: dict[str, Any]) -> str:
        """A solid round tube along a curve - the six-step chain, once.

        Both 0.3.120 acceptance reports asked for this by name (one built a
        constant-radius bend by hand in six calls, the other assembled a handle
        dome from 17 lofts and 380 hand-fed coordinates). The chain itself is not
        new: it is the one catia_surface_engrave has used since 0.3.95, with the
        circle's radius no longer tied to a groove depth and the CloseSurface
        kept instead of being eaten by a boolean. Nothing here is a new CATIA
        capability, and the reply says so - it is the same primitives in one
        call, with the frame work done by the tool.

        Constant section only. A varying radius is
        catia_solid_sweep_variable's job (one circle per station, one loft); an
        ellipse section is a SKETCH ellipse - catia_sketch_ellipse wraps
        Factory2D.CreateClosedEllipse, which does exist - lofted with
        catia_solid_loft. What does not exist is a 3D GSD ellipse CURVE.
        """
        curve = str(args.get("curve") or "").strip()
        if not curve:
            raise ArgumentRejected(
                "catia_solid_tube needs 'curve': the spine to sweep along, by "
                "element name. Nothing was created.",
                code="CURVE_REQUIRED", stage="validate")
        try:
            radius = float(args.get("radius"))
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "catia_solid_tube needs 'radius' in mm (the tube's radius, not "
                f"its diameter). Got {args.get('radius')!r}. Nothing was created.",
                code="RADIUS_REQUIRED", stage="validate")
        if radius <= 0:
            raise ArgumentOutOfRange(
                f"radius must be positive; got {radius}. A tube of radius 0 is "
                "a line and creates no solid.",
                code="RADIUS_OUT_OF_RANGE", stage="validate")
        position = float(args.get("position", 0.5))
        if not 0.0 < position < 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the spine's length (0.5 = its middle) "
                f"and must lie strictly between 0 and 1; got {position}. It only "
                "places the plane that orients the profile.",
                code="POSITION_OUT_OF_RANGE", stage="validate")
        helpers = str(args.get("helpers") or "hide")
        if helpers not in ("hide", "show", "keep"):
            raise ArgumentRejected(
                f"helpers must be 'hide', 'show' or 'keep'; got {helpers!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        curve_ref = self._ref(curve)
        length = self._curve_length_mm(curve_ref)

        base = str(args.get("name") or f"Tube_{curve}")
        body_arg = args.get("body")
        created: list[str] = []
        tube_name = self._engrave_cutter(curve, base, radius, position, created)

        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        if body_arg:
            target = self._body_by_name(part, str(body_arg))
            before = pd._body_volume_mm3(part, target)
            body_note = (f"in the existing body '{target.Name}', where Part Design "
                         "unions it with what was already there")
        else:
            taken = {str(part.Bodies.Item(i).Name)
                     for i in range(1, int(part.Bodies.Count) + 1)}
            body_name = f"{base}.Body"
            suffix = 2
            while body_name in taken:
                body_name = f"{base}.Body.{suffix}"
                suffix += 1
            pd.execute("catia_new_body", {"name": body_name})
            target = self._body_by_name(part, body_name)
            before = 0.0
            body_note = (f"in a body of its own ('{body_name}'), so nothing was "
                         "merged into the model")

        # CloseSurface puts its solid in the IN-WORK object, and building the four
        # GSD helpers above moved that to the geometrical set. Left alone, the
        # tube's solid would land in the set instead of the body (the same trap
        # that made AddNewShaftFromRef fail in 0.3.120).
        part.InWorkObject = target
        self.conn.active_body = target
        self._close_tube(curve, tube_name)

        after = pd._body_volume_mm3(part, target)
        gained = (None if before is None or after is None else after - before)
        note = self._engrave_helpers(created, helpers, owner="the CloseSurface")

        expected = (math.pi * radius * radius * length) if length else None
        verdict = ""
        if gained is not None and expected:
            ratio = gained / expected
            verdict = (f" pi*r^2*length along the {length:.3f} mm spine predicts "
                       f"{expected:.4f} mm3, so the measured volume is {ratio:.3f}x")
            if ratio < 0.98:
                verdict += (" - SMALLER than a constant-radius tube, so the sweep "
                            "did not follow the whole spine (a kink, or a profile "
                            "plane the guide could not carry round)")
            elif ratio > 1.02:
                verdict += (" - LARGER than a constant-radius tube, so the profile "
                            "was not square to the spine and the sweep opened out")
            else:
                verdict += " - a constant-radius tube, which is what was asked for"
        elif gained is not None:
            verdict = (" the spine's length could not be read, so there is no "
                       "pi*r^2*length to judge the volume against")

        return (
            f"Solid tube '{tube_name}' made {body_note}. Volume "
            + (f"{gained:.4f} mm3." if gained is not None
               else "could not be measured.")
            + verdict + "."
            + f" Profile radius {radius:g} mm."
            + note
        )

    def _surface_engrave_many(self, args: dict[str, Any]) -> str:
        """N curves, ONE cutter body, ONE boolean.

        The 2026-11-12 report's ten-stroke word cost ten booleans and about
        nineteen elements per stroke, and asked for a batch route. Which route
        works was measured on B30 2026-11-13
        (scripts/b30_v0420_probe_batch_engrave.py), one fresh document per cell,
        three 50 mm traces 0.4 mm deep on a 60x40x10 block:

            catia_gsd_join on the three tubes     REFUSED - 'UpdateObject
                                                  failed', and CATIA removed the
                                                  feature from the tree
            three CloseSurfaces in ONE body        75.3982 mm3 cutter body, one
                                                  boolean removed 37.699 mm3
            three separate engraves (control)      removed 37.698 mm3

        So joining disjoint tubes is not the route; ONE tool body holding every
        tube is. The cut is the same to a hundredth, from one boolean instead of
        three - 24000.0 -> 23962.3 mm3 either way.

        What it saves is the cutter BODY and the BOOLEAN feature per curve, with
        the update each of those costs. It does NOT save the helpers: every curve
        still leaves its point, plane, circle and tube, because the sweep needs
        them. Overlapping strokes cost nothing extra here either - the body
        volume counts an overlap once, so the prediction stays exact where ten
        separate calls would each claim their own half.

        The price of one boolean is that only a TOTAL can be measured, so a
        single curve that cut shallower than its share cannot be pointed at from
        here. The reply says so instead of dividing the total by the count and
        calling that per-curve.
        """
        curves = args.get("curves")
        if not isinstance(curves, (list, tuple)) or not curves:
            raise ArgumentRejected(
                "'curves' must be a non-empty list of element names. Nothing was "
                "created.", code="CURVES_REQUIRED", stage="validate")
        curves = [str(item) for item in curves]
        repeated = sorted({name for name in curves if curves.count(name) > 1})
        if repeated:
            raise ArgumentRejected(
                "'curves' names the same element more than once: "
                + ", ".join(repeated)
                + ". Two identical tubes would sweep the same groove twice and "
                "the second would remove nothing. Nothing was created.",
                code="CURVES_REPEATED", stage="validate")
        depth, position, helpers = self._engrave_common(args)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        target_name = args.get("target_body")
        target = (self._body_by_name(part, str(target_name)) if target_name
                  else self.conn.get_active_part_body())

        # EVERY CURVE IS RESOLVED BEFORE ANYTHING IS BUILT. A typo in the tenth
        # name would otherwise cost nine tubes and a cleanup sentence, when what
        # the caller needs to read is "no such element".
        lengths: list[float | None] = []
        for curve in curves:
            lengths.append(self._curve_length_mm(self._ref(curve)))

        base = str(args.get("name") or "Engrave")
        taken = {str(part.Bodies.Item(i).Name)
                 for i in range(1, int(part.Bodies.Count) + 1)}
        body_name = base
        suffix = 2
        while body_name in taken:
            body_name = f"{base}.{suffix}"
            suffix += 1

        created: list[str] = []
        body_created = False
        boolean_reply: str | None = None
        tube_facts = ""
        grazing = ""
        cutter_volume: float | None = None
        try:
            from catia_mcp.tools.part_design import PartDesignTools

            pd = PartDesignTools(self.conn)
            # Tubes first, body second: a sweep that fails then leaves no empty
            # cutter body behind for the cleanup to explain away.
            tubes: list[str] = []
            for index, curve in enumerate(curves, start=1):
                tubes.append(self._engrave_cutter(
                    curve, f"{base}{index}", depth, position, created))

            pd.execute("catia_new_body", {"name": body_name})
            body_created = True
            for curve, tube_name in zip(curves, tubes):
                self._close_tube(curve, tube_name)

            try:
                tube_body = self._body_by_name(part, body_name)
                cutter_volume = pd._body_volume_mm3(part, tube_body)
                cutter_gap = self._cutter_gap(
                    part.CreateReferenceFromObject(tube_body),
                    part.CreateReferenceFromObject(target))
            except Exception:  # noqa: BLE001 - diagnostics, not the operation
                cutter_volume, cutter_gap = None, None
            swept = (sum(lengths) if all(length is not None for length in lengths)
                     else None)
            cutters = ("1 tube" if len(tubes) == 1 else f"{len(tubes)} tubes")
            tube_facts = (
                " The cutter was measured before it was consumed:"
                + (f" one body holding {cutters}, "
                   f"{cutter_volume:.4f} mm3 in all" if cutter_volume is not None
                   else f" one body holding {cutters} whose volume "
                        "could not be read")
                + (f", swept over {swept:.3f} mm of curve" if swept else "")
                + (f", its body {cutter_gap:.4f} mm from '{target.Name}' at the "
                   "closest point" if cutter_gap is not None else
                   ", and its distance to '" + str(target.Name) + "' could not be "
                   "measured")
                + ".")
            # "TOUCHING AT 0.0000 AND REMOVING NOTHING" IS A CONCLUSION, not a
            # measurement: a curve lying ON the surface measures 0.0000 by
            # definition and cuts perfectly (measured on B30 2026-11-14: three
            # traces on the top face, gap 0.0000, removed 37.699 mm3). So the
            # sentence belongs to the FAILURE handler, which is where the
            # touching body really did remove nothing.
            grazing = (". The body touched the material and removed nothing: the "
                       "curves GRAZE it instead of running through it."
                       if cutter_gap is not None and cutter_gap < 0.05 else "")

            pd.execute("catia_set_active_body", {"name": str(target.Name)})
            before = pd._body_volume_mm3(part, target)
            boolean_reply = pd.execute(
                "catia_boolean", {"operation": "remove",
                                  "tool_body": body_name,
                                  "target_body": str(target.Name)})
            after = pd._body_volume_mm3(part, target)
        except Exception as error:
            note = self._engrave_cleanup(created, body_name, body_created)
            if getattr(error, "code", None):
                error.args = (str(error) + tube_facts + grazing + note,)
                raise
            raise PreconditionRejected(
                f"Engraving along {len(curves)} curves failed: "
                f"{str(error).splitlines()[0][:160]}.{tube_facts}{grazing}{note}",
                code="ENGRAVE_FAILED", stage="execute", modified=False,
                next_actions=[
                    "Check that every curve really lies ON the target body - one "
                    "that floats above it removes nothing, and one that misses it "
                    "cannot be swept into a cutter at all",
                    "Run the batch as single curves (curve=) to find the one that "
                    "misbehaves: one boolean over several reports only a total",
                ],
            ) from error

        removed = (before - after) if (before is not None and after is not None) else None
        if cutter_volume is not None and cutter_volume > 0:
            expected = cutter_volume / 2.0
        elif all(lengths):
            expected = sum(lengths) * math.pi * depth * depth / 2.0
        else:
            expected = None

        boolean_feature = None
        found = re.search(r"\(feature '([^']+)'\)", str(boolean_reply or ""))
        if found:
            boolean_feature = found.group(1)
        undo = (f" The feature this call created is '{boolean_feature}': "
                f"catia_delete_feature('{boolean_feature}') takes it all back out."
                if boolean_feature else
                " catia_list_features shows the feature this call created.")

        body_line = (f"Removed {removed:.3f} mm3" if removed is not None
                     else "Removed an amount that could not be measured")
        if removed is not None and expected:
            body_line += (f" against the {expected:.3f} mm3 the tubes lying half "
                          "in the material predict")

        kind, verdict, tail = _engrave_outcome(removed, expected, depth)
        if kind in ("buried", "floating"):
            verdict += undo
        names = ", ".join(f"'{curve}'" for curve in curves)
        grooves = ("1 groove" if len(curves) == 1 else f"{len(curves)} grooves")
        each = "it" if len(curves) == 1 else "each"
        return (
            f"Engraved {grooves} along {names} into "
            f"'{target.Name}' with ONE boolean, a {depth:g} mm deep groove along "
            f"{each}.{tube_facts} {body_line}.{verdict}{tail}"
            " One boolean for several curves cuts the same material as one call "
            "per curve - measured on B30 2026-11-13, 24000.0 -> 23962.3 mm3 "
            "either way. What it saves is a cutter body and a boolean feature per "
            "curve, not the helpers: every curve still needs its own point, "
            "plane, circle and tube."
            " THE NUMBER ABOVE IS A TOTAL. One boolean cannot say which curve cut "
            "less than its share, so engrave a curve on its own (curve=) when it "
            "has to be judged by itself."
            + self._engrave_helpers(created, helpers)
        )

    def _set_helper_visibility(self, name: str, show: bool) -> None:
        """One helper's display state, through the tool that already does this.

        Split out so the sentence ``_engrave_helpers`` builds can be tested
        without CATIA: every branch of that sentence (set, refused, keep) is a
        claim about what the caller will find in the tree.
        """
        from catia_mcp.tools.part_design import PartDesignTools

        PartDesignTools(self.conn).execute(
            "catia_set_visibility", {"name": name, "show": show})

    def _engrave_helpers(self, created: list[str], mode: str,
                         owner: str = "the boolean") -> str:
        """Show or hide what one stroke left behind - and never delete it.

        The 2026-11-12 report (P1-4) counted ~194 elements after 10 strokes and
        asked for ``cleanup=true`` or a prefix purge, on the reasoning that these
        elements "are only referenced by that boolean, so deleting them cannot
        break anything else". Measured on B30 2026-11-13
        (scripts/b30_v0419_probe_engrave_cleanup.py), that reasoning is exactly
        backwards: in four separate documents, deleting the swept tube, the normal
        plane, the point-on-curve or the profile circle each left a part whose
        update fails for good - ``Feature 'X' deleted, but the part update failed
        afterwards`` - and the volume only LOOKS right because the failed update
        keeps the last good state. They are the boolean's history: being referenced
        by that one feature is what makes them load-bearing.

        Hiding is a different thing, and it was measured before it was shipped:
        after hiding all four, the same part answered "Part updated successfully"
        and its volume was unchanged to the last digit (23987.4336290779 mm3 both
        sides), and the picture still showed the solid.

        So this reports what it did, names the elements, and says why they cannot
        go - a caller who deletes them anyway gets a broken part and no warning
        from CATIA.
        """
        names = [name for name in created if name]
        if mode == "keep" or not names:
            return ""
        done: list[str] = []
        refused: list[str] = []
        for name in names:
            try:
                self._set_helper_visibility(name, mode == "show")
                done.append(name)
            except Exception as error:  # noqa: BLE001 - reported, not raised
                refused.append(f"'{name}' ({str(error).splitlines()[0][:60]})")
        verb = "shown" if mode == "show" else "hidden"
        text = ""
        if done:
            text = (f" The {len(done)} helper element(s) this call created are now "
                    f"{verb} ("
                    + ", ".join(f"'{name}'" for name in done)
                    + ") - a display state, not a delete: hiding was measured on "
                    "B30 2026-11-13 to leave the part updating with the volume "
                    "unchanged. helpers='show' brings them back.")
        if refused:
            text += (" These could not be set: " + "; ".join(refused)
                     + " - they are still in the tree, whatever their visibility.")
        text += (" Do NOT delete them: measured on B30 2026-11-13, in four separate "
                 "documents, deleting any ONE of the four left a part whose update "
                 f"fails for good. They are {owner}'s history, so being "
                 "referenced by that one feature is exactly why they have to stay.")
        return text

    # ── putting an outline ON a curved face ───────────────────────────
    def _stroke_points_3d(self, args: dict[str, Any]
                          ) -> tuple[list[list[list[float]]], str]:
        """The polylines to snap, in world mm, and where they came from.

        Two entry shapes, because a caller has one or the other: coordinates that
        are already in world mm (``points``), or an outline in a sketch plane
        (``strokes`` + ``plane``/``offset``). The second one is the point of the
        whole tool: a glyph is 2D, and mapping it onto a surface by hand is what
        the 2026-11-11 report did with the surface's own equation.
        """
        strokes = args.get("strokes")
        points = args.get("points")
        if strokes and points:
            raise ArgumentRejected(
                "Pass either 'strokes' (2D, in the plane) or 'points' (3D, world "
                "mm), not both - one of the two decides the other's frame. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")

        if points:
            cleaned: list[list[float]] = []
            for entry in points:
                try:
                    xyz = [float(value) for value in entry]
                except (TypeError, ValueError):
                    raise ArgumentRejected(
                        f"'points' entries must be [x, y, z] in mm; got {entry!r}. "
                        "Nothing was created.", code="BAD_ARGUMENT",
                        stage="validate")
                if len(xyz) != 3:
                    raise ArgumentRejected(
                        f"'points' entries must be [x, y, z] in mm; got {entry!r}. "
                        "Nothing was created.", code="BAD_ARGUMENT",
                        stage="validate")
                cleaned.append(xyz)
            if len(cleaned) < 2:
                raise ArgumentRejected(
                    "A spline needs at least 2 points; got "
                    f"{len(cleaned)}. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
            return [cleaned], "coordinates taken as world mm"

        if not strokes:
            raise ArgumentRejected(
                "catia_curve_on_surface needs 'strokes' (2D outlines in a plane) or "
                "'points' (one 3D polyline). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")

        plane = str(args.get("plane") or "").strip().lower()
        try:
            offset = float(args.get("offset") or 0.0)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"'offset' must be a number of mm; got {args.get('offset')!r}. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        placement = {"base": plane, "distance": offset}
        if point_world(placement, 0.0, 0.0) is None:
            raise ArgumentRejected(
                f"'plane' has to be one of xy, yz, zx when 'strokes' is used; got "
                f"{args.get('plane')!r}. That is the frame the 2D numbers are "
                "measured in, so it cannot be guessed. Nothing was created.",
                code="PLANE_REQUIRED", stage="validate")

        polylines: list[list[list[float]]] = []
        for number, stroke in enumerate(strokes, start=1):
            row: list[list[float]] = []
            for entry in stroke or []:
                try:
                    world = point_world(placement, float(entry[0]),
                                        float(entry[1]))
                except (TypeError, ValueError, IndexError, KeyError):
                    raise ArgumentRejected(
                        f"stroke {number} has a point that is not [u, v]: "
                        f"{entry!r}. Nothing was created.",
                        code="BAD_ARGUMENT", stage="validate")
                if world is None:
                    raise ArgumentRejected(
                        f"stroke {number} could not be placed in plane '{plane}'. "
                        "Nothing was created.", code="PLANE_REQUIRED",
                        stage="validate")
                row.append(world)
            if len(row) < 2:
                raise ArgumentRejected(
                    f"stroke {number} has {len(row)} point(s); a spline needs at "
                    "least 2. Nothing was created.", code="BAD_ARGUMENT",
                    stage="validate")
            polylines.append(row)
        return polylines, (f"2D points in plane '{plane}' at offset {offset:g} mm, "
                           "turned into world mm by the plane's own frame")

    def _surface_support_ref(self, part: Any, args: dict[str, Any]
                             ) -> tuple[Any, str]:
        """The reference to land points on, and what it is.

        A BODY REFERENCE IS REFUSED by CATIA here - measured 2026-11-11: every
        point against an active-body reference failed with ``方法 UpdateObject
        失败`` while the same points against any of that body's faces worked. So a
        body name is turned into one of its faces instead of being passed on.
        """
        wanted = args.get("support")
        if wanted:
            name = str(wanted)
            try:
                body_names = {str(part.Bodies.Item(i).Name)
                              for i in range(1, int(part.Bodies.Count) + 1)}
            except Exception:  # noqa: BLE001 - a part that will not be listed
                body_names = set()
            if name in body_names:
                cells = topology_cells(self.conn, part.Bodies.Item(name), "Face")
                if cells:
                    # A cell object is not reference-able (CreateReferenceFromObject
                    # on it raises); Face.1 is the name every other tool resolves.
                    return (self._ref("Face.1"),
                            f"the first face of body '{name}' (a body reference "
                            "itself is refused)")
            try:
                return self._ref(name), f"'{name}'"
            except Exception as error:  # noqa: BLE001 - reported below
                raise ArgumentRejected(
                    f"'{name}' could not be resolved as a support ({error}). "
                    "Nothing was created.", code="SUPPORT_NOT_FOUND",
                    stage="execute") from error

        body = self._body_by_name(part, str(args["body"])) if args.get("body") \
            else self.conn.get_active_part_body()
        cells = topology_cells(self.conn, body, "Face")
        if not cells:
            raise PreconditionRejected(
                f"Body '{body.Name}' has no faces to land on yet - build a solid "
                "first. Nothing was created.", stage="execute")
        return (self._ref("Face.1"),
                f"the first face of the active body '{body.Name}'")

    def _moved_mm(self, before: Any, after: Any) -> float | None:
        """How far a point travelled, or None when it cannot be measured."""
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(before).GetMinimumDistance(after))
        except Exception:  # noqa: BLE001 - an unmeasurable pair is not a zero
            return None

    def _curve_on_surface(self, args: dict[str, Any]) -> str:
        """Snap an outline onto a body's surface, one point at a time, and spline it.

        THE MEASUREMENT THIS RESTS ON (B30, 2026-11-11, re-measured 2026-11-13).
        ``AddNewPointOnSurfaceWithReference(face, point, direction, 0)`` moves the
        point to the NEAREST point of that surface: a point already on it moved
        0.0022 mm. What does NOT matter, measured six ways: the direction (+Y / -Y
        / +Z / +X all moved the same point 26.0052 mm) and which face of the body
        was named (Face.1, Face.2, Face.3 - same 26.0052).

        The 2026-11-13 cells, because a report contradicted the second half of
        that: a point 0.6 mm in front of one wall of a 40x20x10 block moved 0.6000
        mm with NO support and with ``support=`` an END face of the block - the
        same 0.6000, so naming a different wall did not send it there. On a block
        with a 0.6 mm recess, an outline drawn on the recess floor moved 0.0000
        with no support, with the floor named and with a side wall named. So this
        tool takes no direction, and the support selects the BODY; the reporter's
        own case (36 points moving 0.6000 with Face.1 and 0.0000 with Face.24 on a
        56-face lofted body) is NOT reproduced here, and the reply says which
        support it used so the two can be told apart in the field.

        Why the body is enough: a glyph sits on a plane in front of the body, so
        its nearest surface is the front skin, which is where the caller wants it.
        Where it is NOT enough, and the reply says so with the numbers: every
        point moving the same non-zero distance means the outline landed on a
        wall that is offset from the plane it was drawn on - a recess, a thin
        wall, or a body whose front skin is not the plane in front of the glyph.

        END TO END, same day: 18 points of a 'C' placed on a plane at y=-60 in
        front of a closed lofted bottle, snapped, threaded into one open spline,
        then catia_surface_engrave at 0.4 mm removed 3.026 mm3 against a 3.042 mm3
        prediction - ratio 0.99, with no offset tuning.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        polylines, where = self._stroke_points_3d(args)
        support_ref, support_note = self._surface_support_ref(part, args)
        factory = self._factory()
        geoset = self._get_geoset()
        closed = bool(args.get("closed", False))
        measure = bool(args.get("measure_moved", True))
        base = str(args.get("name") or "OnSurface")
        if closed and args.get("measure_moved") is None:
            measure = True

        created: list[Any] = []
        spline_names: list[str] = []
        moved: list[float] = []
        total_points = sum(len(line) for line in polylines)
        try:
            direction = factory.AddNewDirectionByCoord(0.0, 0.0, 1.0)
            geoset.AppendHybridShape(direction)
            part.UpdateObject(direction)
            for number, polyline in enumerate(polylines, start=1):
                refs = []
                for xyz in polyline:
                    point = factory.AddNewPointCoord(*xyz)
                    geoset.AppendHybridShape(point)
                    part.UpdateObject(point)
                    created.append(point)
                    point_ref = part.CreateReferenceFromObject(point)
                    on = factory.AddNewPointOnSurfaceWithReference(
                        support_ref, point_ref, direction, 0)
                    geoset.AppendHybridShape(on)
                    part.UpdateObject(on)
                    created.append(on)
                    on_ref = part.CreateReferenceFromObject(on)
                    refs.append(on_ref)
                    if measure:
                        gap = self._moved_mm(point_ref, on_ref)
                        if gap is not None:
                            moved.append(gap)
                spline = factory.AddNewSpline()
                for ref in refs:
                    spline.AddPoint(ref)
                if closed:
                    spline.SetClosing(1)
                wanted = base if len(polylines) == 1 else f"{base}.{number}"
                try:
                    spline.Name = wanted
                except Exception:  # noqa: BLE001 - the generated name still works
                    pass
                geoset.AppendHybridShape(spline)
                created.append(spline)
                part.UpdateObject(spline)
                spline_names.append(str(spline.Name))
        except Exception as error:  # noqa: BLE001 - nothing may survive a refusal
            dropped = 0
            for shape in reversed(created):
                try:
                    self._drop_element(shape)
                    dropped += 1
                except Exception:  # noqa: BLE001 - counted, not raised
                    pass
            raise CodedError(
                f"Putting the outline on the surface failed at "
                f"{len(spline_names)} spline(s) in ({error}). {dropped} element(s) "
                "this call created were removed again.",
                code="SNAP_FAILED", stage="execute",
            ) from error

        stats = ""
        if moved:
            low, high = min(moved), max(moved)
            mean = sum(moved) / len(moved)
            stats = (f" Each of the {len(moved)} point(s) travelled {low:.4f} to "
                     f"{high:.4f} mm (mean {mean:.4f}) to reach it")
            stats += (" - a spread this wide means the plane the outline came from "
                      "is not parallel to the skin, which is normal on a shaped "
                      "face." if high - low > 1.0 else ".")
            # The 2026-11-12 report's shape: 36 points, every one of them moved
            # exactly 0.6000 mm, which was the depth of the recess the text was
            # meant to sit in - so the outline had landed on the outer wall and
            # the engrave that followed removed nothing (NO_MATERIAL, 10 strokes
            # lost). The distribution is free: it is already in `moved`. Saying it
            # costs nothing and is the one fact that separates "it snapped where I
            # drew it" from "it snapped to another wall".
            if low > 0.02 and high - low <= max(0.01, 0.05 * mean):
                stats += (" All of them moved the SAME distance, which is what a "
                          "wall offset from the drawing plane looks like - before "
                          "cutting this, check that wall is the one you meant "
                          "(catia_list_faces names the faces and their areas, "
                          "catia_measure_distance reads the gap). If it is not, "
                          "move the plane offset onto that wall instead of relying "
                          "on the snap.")
        elif measure:
            stats = (" How far the points moved could not be measured, so how far "
                     "the outline was from the surface is unknown.")

        # WHERE IT LANDED, as a box. The 2026-11-13 report proved its own
        # 36-point outline landed correctly by matching an area (418.265 against
        # 18x24) and asked for the landing box instead of that inference. The
        # exact snapped coordinates are not readable through this API, but the
        # box they were drawn in IS known and so is the furthest any point
        # travelled - so this is the box grown by that distance: a bound that
        # contains every snapped point, labelled as a bound.
        box = ""
        if polylines:
            xs = [item[0] for line in polylines for item in line]
            ys = [item[1] for line in polylines for item in line]
            zs = [item[2] for line in polylines for item in line]
            box = (f" Drawn in x {min(xs):.3f}..{max(xs):.3f}, y {min(ys):.3f}.."
                   f"{max(ys):.3f}, z {min(zs):.3f}..{max(zs):.3f}")
            if moved:
                box += (f"; the furthest point travelled {max(moved):.4f} mm, so "
                        "every snapped point lies inside that box grown by that "
                        "much - a BOUND, not a reading: the snapped points are not "
                        "read back here.")
            else:
                box += ("; how far the points travelled could not be measured, so "
                        "this is where they were DRAWN and says nothing about "
                        "where they landed.")
            box += "."

        named = ", ".join(f"'{name}'" for name in spline_names)
        return (
            f"Snapped {total_points} point(s) from {where} onto {support_note}, "
            f"and built {len(spline_names)} open spline(s): {named}."
            f"{stats}{box} NEXT: catia_surface_engrave(curve=<one of those names>, "
            "depth=...) cuts it. Two facts worth knowing before you rely on it: "
            "each point landed on the NEAREST part of that surface, so a point "
            "inside a thin body can come back on the far wall; and the spline is "
            "only as faithful as the point spacing - a long straight run needs no "
            "extra points, a tight curve does."
        )

    def _extrude(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        factory = self._factory()
        profile_ref = self._ref(args["profile"])
        dx, dy, dz = args["direction"]
        limit1 = args["limit1"]
        limit2 = args.get("limit2", 0)

        direction = factory.AddNewDirectionByCoord(dx, dy, dz)
        extrude = factory.AddNewExtrude(profile_ref, limit1, limit2, direction)
        try:
            result = self._finish(
                extrude, args.get("name"),
                f"Extruded surface created: {limit1} mm along [{dx}, {dy}, {dz}].",
            )
        except RuntimeError as error:
            raise PreconditionRejected(
                f"CATIA rejected the extrusion of '{args['profile']}' at update and "
                "the feature was removed again. Measured on B30 2026-12-23 "
                "(Sport_Glasses_v0161): AddNewExtrude takes a 3D GSD curve / wire as "
                "its profile. A GSD circle/spline and an Extract of a SINGLE-curve "
                "sketch extruded fine; a raw Sketch reference and the Extract of a "
                "MULTI-curve sketch both failed with this same bare 'update failed'. "
                "Fix the profile, not the limits: call catia_gsd_extract on a "
                "single-curve sketch, or draw a multi-curve outline as one sketch per "
                "curve, extract each and join them with catia_gsd_join into one wire. "
                f"Original error: {error}",
                code="EXTRUDE_PROFILE_NOT_CURVE", stage="execute", modified=False,
                next_actions=[
                    "For a single-curve sketch: catia_gsd_extract(element=sketch, "
                    "propagation=1) and pass that extract as 'profile'",
                    "For a multi-curve outline (lines + splines): one single-curve "
                    "sketch per piece -> catia_gsd_extract each -> catia_gsd_join "
                    "into ONE wire -> pass the join as 'profile'",
                    "Or build the profile as a GSD curve directly (catia_gsd_spline / "
                    "catia_gsd_circle) and extrude that",
                ]) from error
        self._note_extrude(result, args.get("name"), str(args["profile"]),
                           [dx, dy, dz], limit1, limit2)
        return result

    def _revolve(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        profile_ref = self._ref(args["profile"])
        # The axis takes the same 'x'/'y'/'z' shorthand rotate does. 0.3.60 gave
        # the shorthand to rotate only, and a caller quoting "axis: 'z'" at
        # revolve got "Element 'z' not found ... searched 12 tree name(s)" - a
        # message that reads like a data problem instead of a parameter one
        # (reported 2026-11-04).
        axis_ref, axis_note = self._axis_ref(args["axis"], str(args["profile"]))
        angle1 = args.get("angle1", 360)
        angle2 = args.get("angle2", 0)
        revol = self._factory().AddNewRevol(profile_ref, angle1, angle2, axis_ref)
        total = angle1 + angle2
        return self._finish(
            revol, args.get("name"),
            f"Revolution surface created: {total:g}° swept about '{args['axis']}' "
            f"(angle1={angle1:g}° toward one side of the profile plane, "
            f"angle2={angle2:g}° toward the other; total is their sum).{axis_note}",
        )

    def _fill(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        boundaries = args["boundaries"]
        fill = self._factory().AddNewFill()
        for boundary_name in boundaries:
            # 'Edge.N' means "use this edge as the boundary": a raw topological
            # edge is not a curve (Fill.AddBound answers E_INVALIDARG), so it is
            # extracted first - the same route _topology_reference already takes
            # for loft sections. On a surface in a geometrical set that search
            # walks the SET, not the body (0.3.85); before that, every Edge.N
            # against a GSD surface answered "the active body has no solid shape
            # yet", which was true and useless.
            if self._TOPO_NAME.fullmatch(str(boundary_name).strip()):
                fill.AddBound(self._topology_reference(str(boundary_name)))
            else:
                fill.AddBound(self._ref(boundary_name))
        try:
            message = self._finish(
                fill, args.get("name"),
                f"Fill surface created from {len(boundaries)} boundary curve(s).",
            )
        except RuntimeError as error:
            raise PreconditionRejected(
                f"{error} A fill needs CLOSED boundaries that meet each other: one "
                "wire for a single loop, or several curves that actually share "
                "endpoints (the two ends of a loft plus its section rings, for "
                "instance). Boundaries that only come close do not bind. If the "
                "boundary came from catia_gsd_boundary on a surface that has a "
                "hole, it carries BOTH loops in one curve and this fill will "
                "cover the whole face - cut the surface with the curve you want "
                "as the border instead (catia_gsd_split), then fill that curve. "
                "If they do "
                "meet and this still fails, it is session-sensitive like the loft: "
                "retry once in a fresh session, and if it still fails build the cap "
                "as a swept-and-thickened section instead.",
                code="FILL_NOT_CLOSED", stage="execute", modified=False,
            ) from error

        # MEASURE WHAT CAME BACK. Before 0.3.87 this returned "Fill surface
        # created" for a 25.0000 mm open straight line, while the same call with
        # "Edge.1" was refused with "needs CLOSED boundaries" - two routes, two
        # answers, and the silent one put a zero-area face in the tree that only
        # showed up when a later thickening produced non-manifold edges (reported
        # 2026-11-09, twice). The area is the number that separates the two
        # cases, so it is measured, published, and a degenerate result is taken
        # back out instead of being handed over.
        area = self._shape_area_mm2(fill)
        if area is None:
            return message
        if area < self._FILL_MIN_AREA_MM2:
            self._drop_element(fill)
            raise PreconditionRejected(
                f"The fill was built and measured {area:.6f} mm2, which is a "
                "degenerate face: the boundaries do not close a region. Nothing "
                "was left in the tree - the fill this call created has been "
                "deleted again. The usual cause is a boundary that is an OPEN "
                "piece rather than a loop: catia_gsd_boundary(edge=N) can return "
                "one SEGMENT of a border (measured 2026-11-09: 25.0000 mm for one "
                "radial side of a 91.1450 mm four-sided border), and filling that "
                "segment does not fail on this build - it makes this face. Check "
                "the boundary is a single closed wire, or pass every segment of "
                "the loop in order, then retry.",
                code="FILL_DEGENERATE", stage="execute", modified=False,
            )
        message["message"] += (f" Its area measures {area:.4f} mm2, which is what says "
                               "the boundary really closed a region.")
        return message

    def _blend(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        blend = self._factory().AddNewBlend()
        blend.SetCurve(1, self._ref(args["curve1"]))
        blend.SetCurve(2, self._ref(args["curve2"]))
        return self._finish(
            blend, args.get("name"),
            f"Blend surface created between '{args['curve1']}' and '{args['curve2']}'.",
        )

    def _offset_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        surface_ref = self._ref(args["surface"])
        offset = args["offset"]
        reverse = args.get("reverse", False)
        # AddNewOffset(surface, value, orientation, repetition)
        offset_surf = self._factory().AddNewOffset(surface_ref, offset, reverse, 0)
        reply = self._finish(
            offset_surf, args.get("name"),
            f"Offset surface created: {offset} mm from '{args['surface']}'.",
        )
        reply["message"] += self._offset_side_note(part, surface_ref, offset_surf,
                                                   reverse)
        return reply

    def _offset_side_note(self, part: Any, surface_ref: Any, offset_surf: Any,
                          reverse: bool) -> str:
        """What the offset's side can and cannot be read from here.

        The 2026-11-10 report offset a bottle skin by 0.4 mm and could not tell
        inside from outside: the reply said only "0.4 mm from 'BottleSkin'", and
        `reverse` is CATIA's orientation flag, not a word for a direction.

        THE OBVIOUS ANSWERS DO NOT WORK, and both were measured on B30 2026-11-10
        with this exact code before being rejected:

          * ``SPAWorkbench.GetMeasurable(<reference to a hybrid surface>)``
            resolves to the enclosing SOLID. A 100x100 face extract reports
            Area 24000 mm2 - the whole 100x100x10 block - and its COG is the
            block's (0, 0, 5), so comparing the two centroids measures the same
            block twice and answers 0.0000 mm.
          * the distance between the surface and EITHER of its two offsets is
            0.3999999 mm, so a distance cannot separate the two directions.

        What is left is the flag that was used, the distance that shows the
        offset landed where it was asked, and the operation that answers the
        question by consequence: cut toward it and read the volume.
        """
        flag = ("reverse=false (CATIA orientation flag 0)" if not reverse
                else "reverse=true (CATIA orientation flag 1)")
        gap = None
        try:
            gap = self._cutter_gap(part.CreateReferenceFromObject(offset_surf),
                                   surface_ref)
        except Exception:  # noqa: BLE001 - the note degrades, the call succeeded
            gap = None
        distance = (
            f"The two surfaces measure {gap:.4f} mm apart, so the offset landed "
            "where it was asked to. " if gap is not None else
            "The distance between the two surfaces could not be measured here. "
        )
        return (
            f" Orientation used: {flag}. {distance}"
            "WHICH SIDE that is cannot be read from here, and the two obvious "
            "measurements were tried and rejected on B30 (2026-11-10): a measurable "
            "taken on a hybrid surface resolves to the enclosing SOLID (a 100x100 "
            "face extract reports the whole block's area and centroid), and both "
            "offset directions sit 0.4000 mm from the original, so a distance "
            "cannot tell them apart. To settle the side, cut toward it and read the "
            "volume - catia_boolean(remove) reports before/after, and a tool body "
            "built on this surface that removes nothing went the wrong way, so pass "
            "reverse=true and repeat."
        )

    # ────────────────────────────────────────────────────────────
    # Operations
    # ────────────────────────────────────────────────────────────

    def _join(self, args: dict[str, Any]) -> str:
        # 'elements' everywhere else is 'sections' / 'boundaries' / 'edges'; the
        # bare KeyError this used to raise said none of that (reported
        # 2026-10-23). Accept 'surfaces' as a synonym and explain the shape.
        # Arguments are validated before CATIA is even touched.
        elements = args.get("elements") or args.get("surfaces") or args.get("curves")
        if not elements:
            raise ArgumentRejected(
                "catia_gsd_join needs 'elements': the list of curves/surfaces to "
                "join, in order, e.g. {\"elements\": [\"C1\", \"C2\", \"Shell\"]}. "
                "('surfaces' is accepted as a synonym.)"
            )
        if not isinstance(elements, list) or len(elements) < 2:
            raise ArgumentRejected(
                "catia_gsd_join needs at least two elements; got "
                f"{elements!r}. Joining one element is a no-op in CATIA."
            )
        self.conn.ensure_connected()
        refs = [self._ref(name) for name in elements]

        join = self._factory().AddNewJoin(refs[0], refs[1])
        for ref in refs[2:]:
            join.AddElement(ref)

        try:
            return self._finish(join, args.get("name"),
                                f"Join created from {len(elements)} elements.")
        except RuntimeError as error:
            # The 0.3.49 acceptance report was blunt about this one: the rule
            # ("join needs a shared edge; a split takes it away") had been written
            # into the docstring, where the caller could not read it at the moment
            # it mattered - the failure was 167 characters of raw COM. Measured on
            # B30 2026-11-03: two coaxial surfaces sharing the r10 circle at z=20
            # join fine untouched; split the lower one at z=10 and join the kept
            # piece with the upper one and the update fails exactly like this.
            listed = []
            for name in elements:
                try:
                    type_name = self._com_type_name(self._find_element(name))
                except Exception:  # noqa: BLE001 - a name that will not resolve
                    type_name = None
                listed.append(f"'{name}'" + (f" ({type_name})" if type_name else ""))
            raise RuntimeError(
                f"{error} Joined: {', '.join(listed)}. "
                "A join needs a SHARED EDGE between consecutive elements, and this "
                "failure is what 'there is none' looks like - CATIA reports nothing "
                "more specific. The usual cause, measured on B30 2026-11-03: one of "
                "these was SPLIT away from the edge it used to share. Two coaxial "
                "surfaces meeting on an r10 circle join while untouched; split the "
                "lower one at z=10 and join the kept piece with the upper one, and "
                "the update fails with this same message. Two more shapes that do "
                "NOT join: surfaces that merely touch along circles of different "
                "radii (r10 against r12 at the same z), and a piece whose boundary "
                "is open on the side you expect to meet. Fix by JOINING FIRST and "
                "SPLITTING AFTERWARDS, by re-cutting both sides on the same plane, or "
                "by using catia_gsd_trim, which needs an intersection rather than a "
                "shared edge."
            ) from error

    def _cutter_gap(self, elem_ref: Any, cutter_ref: Any) -> float | None:
        """Closest approach between a cutter and the element, in mm.

        One number, two uses. Before the split it separates "this cutter never
        reaches the element" from "it reaches it and the update still fails" -
        CATIA answers both with a bare ``方法 UpdateObject 失败``, which is what
        the 2026-11-09 report could not get past. After a failed update it is
        still readable: measured the same day, once an update fails EVERY new
        point in that document refuses to update too, so sampling the cutter
        afterwards is impossible and this is what is left.

        Returns None when it cannot be measured (a datum plane of a workbench
        that is not loaded), never a zero.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(cutter_ref).GetMinimumDistance(elem_ref))
        except Exception:  # noqa: BLE001 - an unmeasurable pair is not a zero
            return None

    @staticmethod
    def _closed_points_convex(points: Any) -> bool | None:
        """Convexity of a closed loop through 3D points: True/False/None."""
        if not isinstance(points, (list, tuple)) or len(points) < 3:
            return None
        coords: list[list[float]] = []
        for point in points:
            xyz = GSDTools._as_xyz(point)
            if xyz is None:
                return None
            coords.append(xyz)
        n = len(coords)
        # Newell's normal: works for a planar loop and gives a best-fit plane
        # for a slightly twisted one, so the 2D turn test below never needs a
        # support plane to be supplied.
        nx = ny = nz = 0.0
        for index in range(n):
            x1, y1, z1 = coords[index]
            x2, y2, z2 = coords[(index + 1) % n]
            nx += (y1 - y2) * (z1 + z2)
            ny += (z1 - z2) * (x1 + x2)
            nz += (x1 - x2) * (y1 + y2)
        norm = math.sqrt(nx * nx + ny * ny + nz * nz)
        if norm <= 1e-12:
            return None
        normal = (nx / norm, ny / norm, nz / norm)
        axis = (0.0, 0.0, 1.0) if abs(normal[2]) < 0.9 else (1.0, 0.0, 0.0)
        e1 = (normal[1] * axis[2] - normal[2] * axis[1],
              normal[2] * axis[0] - normal[0] * axis[2],
              normal[0] * axis[1] - normal[1] * axis[0])
        length1 = math.sqrt(sum(value * value for value in e1))
        if length1 <= 1e-12:
            return None
        e1 = tuple(value / length1 for value in e1)
        e2 = (normal[1] * e1[2] - normal[2] * e1[1],
              normal[2] * e1[0] - normal[0] * e1[2],
              normal[0] * e1[1] - normal[1] * e1[0])
        flat = [(x * e1[0] + y * e1[1] + z * e1[2],
                 x * e2[0] + y * e2[1] + z * e2[2]) for x, y, z in coords]
        positive = negative = False
        for index in range(n):
            ax, ay = flat[index - 1]
            bx, by = flat[index]
            cx, cy = flat[(index + 1) % n]
            ux, uy = bx - ax, by - ay
            vx, vy = cx - bx, cy - by
            cross = ux * vy - uy * vx
            scale = math.hypot(ux, uy) * math.hypot(vx, vy)
            if scale <= 1e-12:
                continue
            if cross > 1e-6 * scale:
                positive = True
            elif cross < -1e-6 * scale:
                negative = True
            if positive and negative:
                return False
        if not (positive or negative):
            return None
        return True

    def _doc_key_name(self, name: str) -> str:
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - a bare mock or no document
            document = "?"
        return f"{document}::{name}"

    def _note_gsd_shape(self, name: str | None, record: dict[str, Any]) -> None:
        if not name:
            return
        store = getattr(self.conn, "gsd_shape_notes", None)
        if not isinstance(store, dict):
            store = {}
            try:
                setattr(self.conn, "gsd_shape_notes", store)
            except Exception:  # noqa: BLE001 - a frozen/odd connection
                return
        store[self._doc_key_name(str(name))] = record

    def _get_gsd_shape(self, name: str | None) -> dict[str, Any] | None:
        if not name:
            return None
        store = getattr(self.conn, "gsd_shape_notes", None)
        if not isinstance(store, dict):
            return None
        record = store.get(self._doc_key_name(str(name)))
        return dict(record) if isinstance(record, dict) else None

    @staticmethod
    def _result_element_name(result: Any, fallback: str | None) -> str:
        if isinstance(result, dict):
            data = result.get("data")
            if isinstance(data, dict) and data.get("element"):
                return str(data["element"])
        return str(fallback) if fallback else ""

    def _note_extrude(self, result: Any, wanted_name: str | None,
                      profile: str, direction: list[float],
                      limit1: float, limit2: float) -> None:
        surface = self._result_element_name(result, wanted_name)
        if not surface:
            return
        profile_record = self._get_gsd_shape(profile)
        closed = convex = None
        if isinstance(profile_record, dict) and profile_record.get("kind") == "spline":
            closed = profile_record.get("closed")
            if closed is True:
                convex = profile_record.get("convex")
        self._note_gsd_shape(surface, {
            "kind": "extrude",
            "profile": profile,
            "profile_closed": closed,
            "profile_convex": convex,
            "direction": [float(value) for value in direction],
            "limit1": float(limit1),
            "limit2": float(limit2),
        })

    def _split_result_facts(self, shape: Any) -> tuple[float | None, int | None, int | None]:
        area = self._shape_area_mm2(shape)
        faces = edges = None
        try:
            selection = self.conn.hso
        except Exception:  # noqa: BLE001 - a mock may not carry the HSO
            selection = None
        if selection is not None:
            try:
                for kind, key in (("Face", "faces"), ("Edge", "edges")):
                    count = None
                    try:
                        selection.Clear()
                        selection.Add(shape)
                        search_topology(selection, kind)
                        count = int(selection.Count)
                    except Exception:  # noqa: BLE001 - each count is optional
                        count = None
                    if key == "faces":
                        faces = count
                    else:
                        edges = count
            finally:
                try:
                    selection.Clear()
                except Exception:  # noqa: BLE001 - nothing left to clear
                    pass
        return (round(area, 4) if area is not None else None, faces, edges)

    def _add_split_facts(self, result: Any, split: Any,
                          args: dict[str, Any]) -> None:
        cutter = str(args.get("cutter"))
        record = self._get_gsd_shape(cutter)
        profile_record = None
        if isinstance(record, dict) and record.get("kind") == "extrude":
            profile_record = {
                "profile": record.get("profile"),
                "closed": record.get("profile_closed"),
                "convex": record.get("profile_convex"),
            }
        nonconvex = bool(profile_record and profile_record.get("closed") is True
                         and profile_record.get("convex") is False)
        area, faces, edges = self._split_result_facts(split)
        pieces = []
        if area is not None:
            pieces.append(f"area {area:.4f} mm2")
        if faces is not None:
            pieces.append(f"{faces} face(s)")
        if edges is not None:
            pieces.append(f"{edges} boundary edge(s)")
        facts_note = (". Result: " + ", ".join(pieces) + ".") if pieces else ""
        warning = ""
        if nonconvex:
            warning = (
                f" WARNING: cutter '{cutter}' is an extrusion of the CLOSED "
                f"NON-CONVEX profile '{profile_record.get('profile')}' (through "
                "points turn both ways). On a curved base this route can return a "
                "mixed region rather than one clean side (2026-12-23 B30 report: a "
                "notched outline gave a 3-face narrow strip and a 40,959.4 mm3 "
                "sheet that still carried the base's own border). Check area_mm2 "
                "and the boundary before catia_gsd_thick_surface; for a notched outline "
                "split by a CONVEX outline and cut the notches in the solid stage "
                "(closed spline sketch -> catia_pad -> catia_boolean(remove)).")
        if isinstance(result, dict):
            data = result.get("data")
            if not isinstance(data, dict):
                data = {}
                result["data"] = data
            if area is not None:
                data["area_mm2"] = area
            if faces is not None:
                data["faces"] = faces
            if edges is not None:
                data["edges"] = edges
            if profile_record is not None:
                data["cutter_profile"] = profile_record
                data["nonconvex_cutter"] = nonconvex
            if facts_note or warning:
                result["message"] = str(result.get("message", "")) + facts_note + warning
            if warning:
                warnings = result.get("warnings")
                if not isinstance(warnings, list):
                    warnings = []
                warnings.append(warning.strip())
                result["warnings"] = warnings
        return None


    def _split(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        cutter_ref = self._ref(args["cutter"])
        orientation = -1 if args.get("reverse", False) else 1
        # A cutter that does not reach the element cannot cut it, and this build
        # says so with the same generic "update failed" it uses for everything
        # else. Settle that case BEFORE building anything (2026-11-09 report: a
        # circle 3 mm above a patch produced only the generic error; the distance
        # measured 3.0000 mm, which is the whole diagnosis).
        gap = self._cutter_gap(elem_ref, cutter_ref)
        if gap is not None and gap > 0.01:
            raise PreconditionRejected(
                f"'{args['cutter']}' is {gap:.4f} mm from '{args['element']}' at "
                "its closest point, so it cannot cut it - a split needs the "
                "cutter to reach the element. Nothing was created. Two cases "
                "produce this: a curve drawn where the surface is not (a circle "
                "on a plane the surface never passes through), or a plane offset "
                "past the geometry. Move the cutter until this distance is "
                "0.0000 mm - catia_measure_distance reports the same number.",
                code="SPLIT_CUTTER_MISSES", stage="validate", modified=False,
                next_actions=[
                    "Move the cutter onto the element until this distance is "
                    "0.0000 mm - catia_measure_distance reports the same number, so "
                    "iterate there instead of guessing",
                    "A curve cutter has to be BUILT on the surface (a circle whose "
                    "support plane the surface passes through, or a sketch on the "
                    "face itself); a plane cutter has to cross the element",
                ],
            )
        split = self._factory().AddNewHybridSplit(elem_ref, cutter_ref, orientation)
        # Which side survived is the one thing a caller has to know and the one
        # thing the old reply never said: a plain split of a 133 mm bottle at
        # z=100 returned 742.80 mm3 instead of 9488.98 and looked like a broken
        # model (reported 2026-11-03, P1-3). Measured on B30 the same day with a
        # cylinder r10 z 0..40 cut at z=10: orientation +1 keeps z 10..40, i.e.
        # the side the cutter's normal points to, and -1 keeps 0..10. The STL of
        # the result is what answered it - Measurable.Area reads 0.0 for a
        # surface, so it cannot.
        side = ("the side the cutter's normal points to (orientation +1)"
                if orientation == 1 else
                "the side the cutter's normal points away from (orientation -1)")
        try:
            result = self._finish(
                split, args.get("name"),
                f"Split of '{args['element']}' by '{args['cutter']}' created, "
                f"keeping {side}; reverse=true swaps the two.",
            )
        except Exception as error:  # noqa: BLE001 - the diagnostic is the point
            after = self._cutter_gap(elem_ref, cutter_ref)
            measured = (f"{after:.4f} mm" if after is not None
                        else "not measurable after the failure")
            # THE NUMBER THAT USED TO LEAD THIS MESSAGE WAS A MINIMUM (0.3.95).
            # A 2026-11-10 report with three cutters (a projected curve, its
            # extract, and a projected circle) got "closest approach 0.0000 mm"
            # three times and spent three controlled experiments rebuilding a
            # cutter that was already lying on the surface by construction - the
            # projected curve touches the surface, and the minimum is 0 whether
            # or not the whole contour follows it. A minimum cannot answer the
            # question. The maximum deviation along the contour can, and it IS
            # measurable. This comment used to claim "there is no way to sample a
            # curve on this build (AddNewPointOnCurveFromPercent does not update -
            # measured 2026-11-09)", and that claim was WRONG: the primitive
            # updates, this very file depends on it in _plane_normal_to_curve, and
            # 0.3.119 added catia_measure_deviation to sample a curve at N points.
            # Measured on B30 2026-11-14: a 50 mm ramp 0 -> 3 mm off a face
            # sampled 0.0000 / 0.7500 / 1.5000 / 2.2500 / 3.0000 mm.
            raise PreconditionRejected(
                f"CATIA rejected the split of '{args['element']}' by "
                f"'{args['cutter']}' at update, and the attempt was removed from "
                f"the tree again. The closest approach between the two measures "
                f"{measured} AFTER the refusal - and that is a MINIMUM, so it is 0 "
                "for a curve that merely touches the element in one place. It does "
                "NOT prove the contour follows the element. Run "
                "catia_measure_deviation on the cutter BEFORE the split: it "
                "samples the curve and reports the MAXIMUM deviation, which is "
                "what decides this - a minimum never can. What the measurements "
                "do separate: "
                "a closed curve lying on a PLANE patch splits cleanly (1486.903 "
                "mm2 kept, 2026-11-09); the same circle 3 mm above that patch "
                "fails, and a circle over a five-lobe loft fails, and on 2026-11-10 "
                "a curve projected onto a NON-PLANAR surface failed THREE ways - "
                "the projection itself, an extract of it, and a projected circle. "
                "So: if the cutter came from catia_gsd_project onto a curved "
                "surface, this is the measured-unsupported combination on B30 and "
                "no argument will turn it into a split. "
                "What works instead: (a) split a PLANAR patch; (b) take the piece "
                "BEFORE a join or an array (the same limit catia_gsd_boundary"
                "(edge=N) reports); (c) to cap a hole whose centre is not flat, "
                "catia_gsd_circ_pattern(cap_center=true, cap_curve=<the hole's own "
                "edge>) - it caps with the hole's OWN border and needs no coplanar "
                "disc; (d) to remove material inside a curve on a curved surface, a "
                "solid tool body through catia_boolean(remove) - with the caveat "
                "that its depth follows an axis, not the surface normal; (e) to "
                "trim a NON-PLANAR surface by a CLOSED OUTLINE SKETCH, extrude the "
                "outline into a surface and split by THAT surface - one single-curve "
                "sketch per outline piece, catia_gsd_extract each, catia_gsd_join "
                "them into one closed wire, catia_gsd_extrude along the sketch "
                "normal past both sides, then split by the extruded surface "
                "(measured on B30 2026-12-23: the raw sketch cutter failed, the "
                "extruded surface kept 3146.53 mm2 inside the outline). "
                "Nothing this call created was left behind. One more measurement: "
                "after a failed update even an unrelated point refuses to update in "
                "this document, so do not read a second failure as a second cause.",
                code="SPLIT_FAILED", stage="execute", modified=False,
                next_actions=list(_SPLIT_FAILURE_ACTIONS),
            ) from error
        self._add_split_facts(result, split, args)
        return result

    def _trim(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._ref(args["element1"])
        ref2 = self._ref(args["element2"])
        orient1 = -1 if args.get("reverse1", False) else 1
        orient2 = -1 if args.get("reverse2", False) else 1
        trim = self._factory().AddNewHybridTrim(ref1, orient1, ref2, orient2)
        return self._finish(
            trim, args.get("name"),
            f"Trim of '{args['element1']}' with '{args['element2']}' created.",
        )

    def _symmetry(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        plane_ref = self._ref(args["plane"])
        symmetry = self._factory().AddNewSymmetry(elem_ref, plane_ref)
        return self._finish(
            symmetry, args.get("name"),
            f"Symmetry of '{args['element']}' about '{args['plane']}' created.",
        )

    # ────────────────────────────────────────────────────────────
    # Transforms — the primitive a GSD pattern is built from
    # ────────────────────────────────────────────────────────────

    _ORIGIN_AXIS = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0),
                    "z": (0.0, 0.0, 1.0)}

    def _axis_ref(self, spec: Any, owner: str) -> tuple[Any, str]:
        """Reference to a rotation axis, and a note if one had to be built.

        ``AddNewRotate`` takes a REFERENCE to a line here — the opposite of
        ``AddNewTranslate``'s direction argument, which takes the Direction
        OBJECT (passing a Reference there raises "type mismatch, argument 2";
        measured on B30 2026-11-04, both in one script). Two members of the same
        family, two different argument kinds, so neither is guessed.

        'x'/'y'/'z' become a LINE from the origin, because an axis needs a
        position and a direction, and a direction alone cannot say where the
        origin is. Built on demand and named after the element it rotates, so a
        five-fold pattern leaves five readable axes rather than five "直线.37".
        """
        key = str(spec).strip().lower()
        vector = self._ORIGIN_AXIS.get(key)
        if vector is None:
            return self._ref(str(spec)), ""

        part = self.conn.get_active_part()
        wanted = f"{owner}_axis_{key}"
        wanted, _ = self._free_name(part, wanted)
        origin = self._point_ref([0.0, 0.0, 0.0])
        tip = self._point_ref(list(vector))
        line = self._factory().AddNewLinePtPt(origin, tip)
        self._get_geoset().AppendHybridShape(line)
        line.Name = wanted
        part.UpdateObject(line)
        return (part.CreateReferenceFromObject(line),
                f" The origin {key}-axis was built as line '{wanted}'.")

    def _direction_obj(self, spec: Any, owner: str) -> tuple[Any, str]:
        """A Direction OBJECT for ``AddNewTranslate``, plus a note when built.

        The object has to be in the tree: a translate that references a
        tree-less direction is a dependency nobody can see or select, and the
        same 2026-11-03 lesson that made splines keep their points in the part
        applies here.
        """
        factory = self._factory()
        vector: tuple[float, float, float] | None = None
        label = ""
        if isinstance(spec, (list, tuple)):
            if len(spec) != 3:
                raise ArgumentRejected(
                    "catia_gsd_translate's direction needs exactly 3 numbers "
                    f"[x, y, z]; got {len(spec)}."
                )
            vector = (float(spec[0]), float(spec[1]), float(spec[2]))
            label = "[" + ", ".join(f"{value:g}" for value in vector) + "]"
        else:
            key = str(spec).strip().lower()
            vector = self._ORIGIN_AXIS.get(key)
            if vector is not None:
                label = f"the origin {key} direction"
            else:
                from_line = factory.AddNewDirection(self._ref(str(spec)))
                return self._adopt_direction(from_line, owner, f"the direction of '{spec}'")

        if not any(abs(value) > 1e-9 for value in vector):
            raise ArgumentRejected(
                "catia_gsd_translate's direction is the zero vector, so there is "
                "no direction to move along."
            )
        direction = factory.AddNewDirectionByCoord(vector[0], vector[1], vector[2])
        return self._adopt_direction(direction, owner, label)

    def _adopt_direction(self, direction: Any, owner: str,
                         label: str) -> tuple[Any, str]:
        """Put a Direction in the geometrical set so the translate can cite it."""
        part = self.conn.get_active_part()
        wanted, _ = self._free_name(part, f"{owner}_dir")
        self._get_geoset().AppendHybridShape(direction)
        direction.Name = wanted
        part.UpdateObject(direction)
        return direction, f" Direction element '{wanted}' ({label}) was created for it."

    def _rotate(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        element = args["element"]
        angle = float(args["angle"])
        axis_ref, axis_note = self._axis_ref(args["axis"], element)
        rotate = self._factory().AddNewRotate(self._ref(element), axis_ref, angle)
        return self._finish(
            rotate, args.get("name"),
            f"'{element}' copied and rotated {angle:g}° about '{args['axis']}'."
            f"{axis_note}",
        )

    def _circ_pattern(self, args: dict[str, Any]) -> str:
        """Repeat an element N times around an axis and join the copies.

        This is rotate+join behind one call, not a CATIA GSD pattern. Two
        separate facts, kept separate because conflating them is what made the
        0.3.82 description wrong:

          * HybridShapeFactory declares no pattern member: 160 members in all,
            131 of them AddNew*, none with "Pattern" in its name (B30
            2026-11-08).
          * ShapeFactory DOES declare AddNewGSDCircPattern (14 arguments), and
            an object comes back - but part.UpdateObject refuses it in all seven
            call shapes tried (iType 0/1/2, completeCrown on and off, a GSD
            surface and a Part Design pad as the source, the body as the in-work
            object; B30 2026-11-09, scripts/b30_v0384_pattern.py and _final.py).

        So a single pattern node is declared and not callable here. The reply
        the caller gets says exactly that instead of claiming the member does
        not exist - the 2026-11-09 report was right that "not in A" does not
        mean "not anywhere".
        """
        self.conn.ensure_connected()
        element = args["element"]
        count = int(args["count"])
        total = float(args.get("total_angle", 360.0))
        if count < 2:
            raise ArgumentOutOfRange(
                f"count must be at least 2 - one instance is the original alone, "
                f"and nothing would be joined. Got {count}.",
                code="PATTERN_COUNT_OUT_OF_RANGE", stage="validate")
        if not 0 < abs(total) <= 360:
            raise ArgumentOutOfRange(
                "total_angle must be greater than 0 and at most 360 degrees "
                f"(got {total}). For a five-lobe base pass total_angle=360, "
                "count=5 - the step is derived, not passed.",
                code="PATTERN_ANGLE_OUT_OF_RANGE", stage="validate")
        # Resolve before anything is built: a typo must not leave four rotations.
        self._ref(element)
        # cap_center is validated HERE, not in the capping code: by the time the
        # rotations exist, refusing costs four features and an apology.
        cap_center = bool(args.get("cap_center"))
        cap_curve = args.get("cap_curve")
        if cap_center:
            if not cap_curve:
                raise ArgumentRejected(
                    "cap_center=true also needs cap_curve: the name of the curve "
                    "that runs along the hole's border ON THE SOURCE ELEMENT "
                    f"'{element}'. There is no way to find it automatically - "
                    "measured on B30 2026-11-09: AddNewBoundary(edge, surface, 1) "
                    "walks the whole border ring of a filled patch (a four-sided "
                    "sector came back as 91.1450 mm, all four sides), and an "
                    "extract of one of its edges came back as the same 91.1450 mm. "
                    "So the caller has to name the curve, and every ring built from "
                    "it is then exact geometry rather than a circle that nearly "
                    "fits.",
                    code="CAP_CURVE_REQUIRED", stage="validate")
            if abs(total - 360.0) > 1e-6:
                raise PreconditionRejected(
                    f"cap_center=true needs a full turn (total_angle=360) - a "
                    f"centre hole is what the ring leaves behind when it closes. "
                    f"Got total_angle={total:g}: the copies would leave a pie "
                    "slice open, not a hole. Drop cap_center for a partial array.",
                    code="CAP_NOT_FULL_TURN", stage="validate")
            self._ref(str(cap_curve))

        part = self.conn.get_active_part()
        factory = self._factory()
        geoset = self._get_geoset()
        axis_ref, axis_note = self._axis_ref(args.get("axis", "z"), element)
        step = total / count

        copies: list[str] = []
        for index in range(1, count):
            angle = index * step
            rotate = factory.AddNewRotate(self._ref(element), axis_ref, angle)
            geoset.AppendHybridShape(rotate)
            wanted, _ = self._free_name(part, f"{element}_r{angle:g}")
            rotate.Name = wanted
            try:
                part.UpdateObject(rotate)
            except Exception as error:  # noqa: BLE001 - the rotation is the report
                raise PreconditionRejected(
                    f"CATIA refused to build rotation #{index} "
                    f"({angle:g} degrees) of '{element}' "
                    f"({str(error).splitlines()[0][:120]}). "
                    + (f"{len(copies)} rotation(s) were already in the tree: "
                       f"{', '.join(copies)}. " if copies else "")
                    + "Nothing was joined and nothing was deleted.",
                    code="PATTERN_ROTATE_FAILED", stage="execute",
                ) from error
            copies.append(wanted)

        if args.get("join", True) is False:
            return operation_result(
                tool=self._current_tool or "catia_gsd_circ_pattern",
                ok=True, code="OK",
                message=(
                    f"Repeated '{element}' {count} times over {total:g} degrees "
                    f"(step {step:g} degrees) about '{args.get('axis', 'z')}' - "
                    f"{len(copies)} rotated element(s): {', '.join(copies)}.{axis_note} "
                    "They were NOT joined (join=false); catia_gsd_join takes them by "
                    "name. A join needs a shared edge, and it has to be shared by TWO "
                    "faces: copies that all touch one common line are refused."
                ),
                modified=True,
                data={"instances": len(copies), "joined": False, "elements": copies},
            )

        join = factory.AddNewJoin(self._ref(element), self._ref(copies[0]))
        for name in copies[1:]:
            join.AddElement(self._ref(name))
        try:
            reply = self._finish(
                join, args.get("name") or f"{element}_pattern",
                f"Repeated '{element}' {count} times over {total:g} degrees "
                f"(step {step:g} degrees) about '{args.get('axis', 'z')}' and "
                f"joined the copies.{axis_note} "
                f"The tree holds the original plus {len(copies)} rotated "
                f"elements ({', '.join(copies)}) and this join - there is no "
                "single pattern node on this build, so changing count means "
                "running this again rather than editing one number.",
            )
        except Exception as error:  # noqa: BLE001 - the rotations stay
            raise PreconditionRejected(
                f"The {len(copies)} rotations were built but CATIA refused the "
                f"join ({str(error).splitlines()[0][:140]})."
                + self._join_diagnosis(part, element, copies[0])
                + " The copies are still in the tree and they are VISIBLE, so they "
                "enter every mesh-based measurement (catia_get_bounding_box, "
                "catia_check_surface, any STL export) - remove them in one call "
                f"with catia_delete_feature(names={copies!r}) if this attempt is "
                "being abandoned, or call this tool again with join=false to keep "
                "the rotations deliberately.",
                code="PATTERN_JOIN_FAILED", stage="execute",
            ) from error

        if cap_center:
            reply["message"] += self._cap_centre(part, factory, geoset, axis_ref,
                                                 str(cap_curve), count, step, join)
        return reply

    def _cap_centre(self, part: Any, factory: Any, geoset: Any, axis_ref: Any,
                    curve: str, count: int, step: float, base: Any) -> str:
        """Close the hole an array leaves in the middle, using the hole's edge.

        The report's Step 6 in one call. Three routes were measured on B30
        2026-11-09 and two of them do not work on an array result:

          * fill the whole border curve - it carries every loop, and the fill
            comes back as one flat face per loop, stacked (1570.796 mm2 for the
            two discs of a cone border, i.e. pi*400 + pi*100, not the lateral
            area), which then breaks a thickening;
          * split by a circle - a five-sided hole's nearest point to the axis is
            5*cos36 = 4.045, not 5, so a circle at that radius lies wholly inside
            the hole and cuts nothing;
          * rotate the hole's OWN edge and join the copies - exact, no near miss.

        The third one is this. Measured end to end on a five-lobe base (r 5..30,
        five 72-degree sectors, 2080.436 mm2): the joined inner edges measured
        29.3893 mm (the pentagon's perimeter), the fill 59.441 mm2 (the pentagon's
        area), and the closed base 2139.877 = 2080.436 + 59.441.

        Every intermediate is named and every failure deletes what this call
        already built: a caller who abandons an attempt should not be left with
        five rotated copies to hunt down.
        """
        built: list[Any] = []
        try:
            copies: list[str] = []
            for index in range(1, count):
                angle = index * step
                rotate = factory.AddNewRotate(self._ref(curve), axis_ref, angle)
                geoset.AppendHybridShape(rotate)
                unique, _verified = self._free_name(
                    part, f"{curve}_cap_r{angle:g}")
                rotate.Name = unique
                part.UpdateObject(rotate)
                built.append(rotate)
                copies.append(unique)
            border = factory.AddNewJoin(self._ref(curve), self._ref(copies[0]))
            for name in copies[1:]:
                border.AddElement(self._ref(name))
            geoset.AppendHybridShape(border)
            unique, _verified = self._free_name(part, f"{base.Name}_hole")
            border.Name = unique
            part.UpdateObject(border)
            built.append(border)
            cap = factory.AddNewFill()
            cap.AddBound(part.CreateReferenceFromObject(border))
            geoset.AppendHybridShape(cap)
            unique, _verified = self._free_name(part, f"{base.Name}_centre")
            cap.Name = unique
            part.UpdateObject(cap)
            built.append(cap)
            closed = factory.AddNewJoin(part.CreateReferenceFromObject(base),
                                        part.CreateReferenceFromObject(cap))
            geoset.AppendHybridShape(closed)
            unique, _verified = self._free_name(part, f"{base.Name}_closed")
            closed.Name = unique
            part.InWorkObject = closed
            self._safe_update(closed)
            self.conn.refresh_display()
        except Exception as error:  # noqa: BLE001 - clean up, then explain
            for shape in reversed(built):
                try:
                    selection = self.conn.active_document.Selection
                    selection.Clear()
                    selection.Add(shape)
                    selection.Delete()
                except Exception:  # noqa: BLE001 - a leftover is not the failure
                    pass
            try:
                self.conn.active_document.Selection.Clear()
            except Exception:  # noqa: BLE001
                pass
            raise PreconditionRejected(
                f"The {count} copies and their join were built, but capping the "
                f"centre failed ({str(error).splitlines()[0][:160]}). "
                f"The cap needs '{curve}' to run along the hole's border on "
                f"'{base.Name}' and its rotated copies to meet end to end: "
                "a curve that stops short leaves the joined border open and "
                "the fill cannot close it. IF 'element' IS A LOFT "
                "(catia_gsd_multi_section_surface), THIS IS THE USUAL CAUSE AND "
                "THE FIX IS NOT ON THIS CALL: a loft's inner border is an "
                "interpolated curve, not an element, so a curve that merely "
                "sits on it - even at 0.0000 mm, measured 2026-11-09 - is a "
                "different edge and cannot be shared. Pass this same curve as "
                "one of the loft's guides AND make the sections start on it, "
                "then run this call again: the border IS that curve and the cap "
                "shares an edge by construction. That is how the 2026-11-09 "
                "tutorial build succeeded after two failures that looked like "
                "parameter errors. WHAT WAS ROLLED BACK: "
                + (f"{len(built)} element(s) this call created were deleted; "
                   "the array itself was NOT touched. " if built else
                   "nothing this call created was left behind. ")
                + "Measure the joined border with catia_measure_distance before "
                "retrying, or run without cap_center and close the hole by hand.",
                code="CAP_CENTRE_FAILED", stage="execute",
            ) from error
        return (
            f" CENTRE CAPPED: '{curve}' was rotated {count - 1} time(s) about the "
            f"same axis, the copies were joined into '{border.Name}' (the hole's "
            f"border), filled as '{cap.Name}', and joined onto the base as "
            f"'{closed.Name}'. The cap shares the hole's edge by construction - "
            "no circle, no near miss. The tree now holds those "
            f"{2 + (count - 1)} extra elements."
        )

    def _join_diagnosis(self, part: Any, original: str, copy: str) -> str:
        """What the distance between the original and its first copy says.

        The 0.3.82 message asserted a cause - "copies that all touch one common
        line" - and a caller was told to fix a geometry that had nothing to do
        with it: his sector was a ring whose inner boundary is an arc, nowhere
        near the axis, and the real reason was that the sector spans half a
        period so its two side boundaries differ in shape (reported 2026-11-09,
        P2). A cause in a message has to come from a measurement, so measure the
        one thing that separates the two cases that matter, and name the rest as
        possibilities instead of as the reason.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            gap = float(spa.GetMeasurable(self._ref(original)).GetMinimumDistance(
                self._ref(copy)))
        except Exception:  # noqa: BLE001 - an unmeasurable pair is not a failure
            return (" The distance between the original and its first copy could "
                    "not be measured, so this reply does not claim a cause.")
        if gap > 1e-3:
            return (f" The original and its first copy are {gap:.4f} mm apart, so "
                    "they do not touch and a join has nothing to merge. Check the "
                    "step against what the element spans: the step is "
                    "total_angle/count, and copies only meet when that matches the "
                    "sector's own angular size.")
        return (f" The original and its first copy touch ({gap:.4f} mm apart), so "
                "the join was not refused for a gap: a shared edge has to be the "
                "SAME edge on both sides, not two edges that merely coincide. A "
                "sector that spans half a period has two differently shaped side "
                "boundaries, so copy i's trailing edge is not copy i+1's leading "
                "edge and the ring cannot be built from it - make the sector one "
                "full period (valley-ridge-valley) and divide by the number of "
                "periods instead. Compare the boundary edges themselves with "
                "catia_measure_distance if this is still unclear.")

    def _measure_deviation(self, args: dict[str, Any]) -> str:
        """How far a curve runs from a body or a face, sampled ALONG it.

        THE GAP THIS FILLS, and the false statement that had been keeping it
        open. catia_measure_distance returns GetMinimumDistance, and a minimum is
        0 for any curve that touches the target once - measured on B30 2026-11-14,
        a 50 mm line rising from a face to 3 mm above it read 0.0000 mm. A message
        in _split said "there is no way to sample a curve on this build
        (AddNewPointOnCurveFromPercent does not update - measured 2026-11-09)",
        and that claim is wrong: the primitive updates, and the same file already
        depends on it (``_plane_normal_to_curve`` puts a plane's origin on it).
        Measured here, one fresh point per sample on the same ramp:

            t=0     0.000000 mm      t=0.5   1.500000 mm
            t=0.25  0.750000 mm      t=0.75  2.250000 mm
            t=1     3.000000 mm

        which is 3*t to six decimals, i.e. the sample really is at that fraction
        of the curve. A second cell sampled a spline through z = 10, 10.8, 10.2,
        11.4 and got the profile 0.0000 / 0.5985 / 0.8290 / 0.7422 / 0.4747 /
        0.2354 / 0.2339 / 0.6064 / 1.4000 mm with its maximum 1.4000 mm at t=1, on
        the control point that is 1.4 mm up.

        What was measured about the COST of sampling: one point per sample, each
        appended, named, updated and measured; the points are deleted again
        afterwards, which was measured safe - 4/4 deleted and ``part.Update()``
        still fine with the volume unchanged, because nothing references them.
        One point CANNOT be re-used: ``HybridShapePointOnCurve.Ratio`` exists but
        answers "Property ... can not be set" (measured 2026-11-14), so N samples
        need N points.
        """
        curve = args.get("curve")
        if not curve:
            raise ArgumentRejected(
                "catia_measure_deviation needs 'curve': the element to sample "
                "along. Nothing was created.", code="CURVE_REQUIRED",
                stage="validate")
        curve = str(curve)
        try:
            samples = int(args.get("samples", 9))
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "samples must be a whole number of points; got "
                f"{args.get('samples')!r}. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate")
        if not 2 <= samples <= 51:
            raise ArgumentOutOfRange(
                f"samples must be between 2 and 51; got {samples}. Two is the "
                "smallest grid that has both ends, and every sample is a point "
                "CATIA has to build and update, so the ceiling is a cost, not a "
                "style choice.", code="SAMPLES_OUT_OF_RANGE", stage="validate")
        tolerance = args.get("tolerance")
        if tolerance is not None:
            try:
                tolerance = float(tolerance)
            except (TypeError, ValueError):
                raise ArgumentRejected(
                    "tolerance must be a distance in mm; got "
                    f"{args.get('tolerance')!r}. Omit it to have the deviation "
                    "reported instead of judged.", code="BAD_ARGUMENT",
                    stage="validate")
            if tolerance < 0:
                raise ArgumentOutOfRange(
                    f"tolerance must be zero or positive; got {tolerance}. A "
                    "negative allowance would fail every sample.",
                    code="TOLERANCE_OUT_OF_RANGE", stage="validate")
        keep_points = bool(args.get("keep_points", False))

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
        target_name = args.get("surface")
        if target_name:
            target_ref = self._ref(str(target_name))
            target_label = str(target_name)
        else:
            target_ref = part.CreateReferenceFromObject(part.MainBody)
            target_label = str(part.MainBody.Name)
        curve_ref = self._ref(curve)
        try:
            length: float | None = float(spa.GetMeasurable(curve_ref).Length)
        except Exception:  # noqa: BLE001 - decoration, not the measurement
            length = None

        factory = self._factory()
        geoset = self._get_geoset()
        rows: list[tuple[float, float | None]] = []
        made: list[tuple[str, Any]] = []
        notes: list[str] = []
        try:
            for step in range(samples):
                ratio = step / (samples - 1)
                name = ""
                try:
                    point = factory.AddNewPointOnCurveFromPercent(
                        curve_ref, ratio, 0)
                    geoset.AppendHybridShape(point)
                    name, _verified = self._free_name(part, f"{curve}_t{step:02d}")
                    try:
                        point.Name = name
                    except Exception:  # noqa: BLE001 - the name is decoration
                        name = ""
                    made.append((name, point))
                    part.UpdateObject(point)
                    distance = float(
                        spa.GetMeasurable(part.CreateReferenceFromObject(point))
                        .GetMinimumDistance(target_ref))
                except Exception as error:  # noqa: BLE001 - one bad sample
                    notes.append(f"t={ratio:.3f} ({str(error).splitlines()[0][:70]})")
                    rows.append((ratio, None))
                    continue
                rows.append((ratio, distance))
        finally:
            # The points go whether or not the sampling succeeded: they are the
            # tool's own scaffolding, and 0.3.117's lesson was about elements a
            # FEATURE references. These reference nothing.
            gone, still = 0, []
            if not keep_points:
                for name, point in made:
                    self._drop_element(point)
                    if not name:
                        continue
                    if self._name_gone(part, name):
                        gone += 1
                    else:
                        still.append(name)
        worst, verdict = _deviation_verdict(rows, tolerance)
        try:
            whole = float(spa.GetMeasurable(curve_ref).GetMinimumDistance(
                target_ref))
            minimum_note = (
                " The WHOLE curve's own GetMinimumDistance to the same target is "
                f"{whole:.4f} mm - that is a MINIMUM, so it is 0 for any curve "
                "that touches once, however far the rest of it runs. That number "
                "is what catia_measure_distance reports, and it is why this tool "
                "samples instead.")
        except Exception:  # noqa: BLE001 - the profile is already the answer
            minimum_note = ""

        table = "\n".join(
            f"  t={ratio:.3f}  "
            + (f"{distance:.4f} mm" if distance is not None
               else "could not be read")
            for ratio, distance in rows)
        header = (
            f"Deviation of '{curve}' from '{target_label}', sampled at {samples} "
            "point(s) along it"
            + (f" (its measured length is {length:.3f} mm)" if length else "")
            + ":\n" + table)

        cleanup = ""
        if keep_points:
            kept = [name for name, _ in made if name]
            cleanup = (f" The {len(kept)} sample point(s) were KEPT"
                       + (f" ({', '.join(kept[:8])}"
                          + (f", ... ({len(kept) - 8} more)"
                             if len(kept) > 8 else "") + ")" if kept else "")
                       + " because keep_points=true.")
        else:
            cleanup = (f" The {gone} sample point(s) this call created were "
                       "removed again - measured on B30 2026-11-14: they are "
                       "referenced by nothing, so they go and the part keeps "
                       "updating.")
            if still:
                cleanup += (" THESE COULD NOT BE REMOVED and are still in the "
                            "tree: " + ", ".join(f"'{name}'" for name in still)
                            + " - they reference nothing either, so they are "
                            "clutter rather than a breakage.")
        if notes:
            cleanup += " Some samples failed: " + "; ".join(notes[:6]) + "."

        zero_note = (" 0.0000 mm means ON or INSIDE the target: the distance is "
                     "to a solid body, so a sample buried in the material also "
                     "reads 0." if not target_name else "")
        return (
            header + "\n" + verdict
            + f" The grid is {samples} samples, not a proof: a curve can leave "
            "the target and come back between two of them, so raise 'samples' "
            "where clearance matters." + zero_note + minimum_note + cleanup
        )

    def _surface_probe(self, args: dict[str, Any]) -> str:
        """Closest point, distance, normal - and, with 'direction', the height.

        WHY THIS EXISTS (2026-11-16 report, P0). The reporter needed the bottle's
        front skin y at sixteen (z, x) stations and concluded the server could not
        answer it: catia_list_faces gives centroids, catia_measure_distance gives a
        global minimum, catia_measure_deviation samples a curve that already
        exists. He then rebuilt the height from the modelling JSON with linear
        interpolation, which failed exactly where the surface curves - at the neck
        - and put a wedge of material outside the part.

        WHAT WAS MEASURED BEFORE WRITING IT (B30 2026-11-16,
        ``scripts/b30_v0443_probe_surface_probe.py`` and ``...b``), on a cone
        whose answer is analytic:

            closest point   (0,-25,30) -> (-0.0000, -21.3303, 28.8991)
                            radius 21.3303 = 30 - 0.3 * 28.8991, error 0.0000 mm
            a face          Face.1 of a 40x30x20 box -> (20.000, 15.000, 20.000)
            a body          (20,15,25) -> (20.000, 15.000, 20.000); but
                            (20,15,10) INSIDE -> closest point = the query point,
                            distance 0.0000, i.e. a body cannot tell inside from on
            AddNewProject   0.4128 mm off the true foot - a projection, not a foot
            PointCoord.Y    "Property 'AddNewPointCoord.Y' can not be set" - one
                            point cannot serve N probes, so each probe is a point

        So the primitive is GetMinimumDistancePoints (already in this package for
        edge picking), and the normal comes free: for a foot point the vector from
        it to the query point IS the normal.
        """
        points = _probe_points(args.get("points"))
        direction = _probe_direction(args.get("direction"))
        tolerance = args.get("tolerance_mm", 0.001)
        try:
            tolerance = float(tolerance)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"tolerance_mm must be a distance; got {tolerance!r}. Nothing was "
                "read.", code="BAD_ARGUMENT", stage="validate")
        if tolerance <= 0:
            raise ArgumentOutOfRange(
                f"tolerance_mm must be positive; got {tolerance}. A zero tolerance "
                "cannot be reached by an iteration, so every probe would report "
                "itself unconverged. Nothing was read.",
                code="TOLERANCE_OUT_OF_RANGE", stage="validate")
        iterations = args.get("max_iterations", 12)
        try:
            iterations = int(iterations)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"max_iterations must be a whole number; got {iterations!r}.",
                code="BAD_ARGUMENT", stage="validate")
        if not 1 <= iterations <= 100:
            raise ArgumentOutOfRange(
                f"max_iterations must be between 1 and 100; got {iterations}.",
                code="ITERATIONS_OUT_OF_RANGE", stage="validate")
        surface = args.get("surface")
        if not surface:
            raise ArgumentRejected(
                "catia_surface_probe needs 'surface': the surface, face or body to "
                "ask. Nothing was read.", code="SURFACE_REQUIRED",
                stage="validate")

        self.conn.ensure_connected()
        # A BODY IS NOT A TREE ELEMENT, so _find_element cannot reach it and the
        # first version of this tool answered "Element 'PartBody' not found" for a
        # body sitting right there. Bodies are resolved first, by name, then the
        # ordinary lookup handles 'Face.3', surfaces and sets.
        part = self.conn.get_active_part()
        target_ref = None
        try:
            for position in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(position)
                if str(candidate.Name) == str(surface):
                    target_ref = part.CreateReferenceFromObject(candidate)
                    break
        except Exception:  # noqa: BLE001 - no body list, fall through to _ref
            target_ref = None
        target_is_body = target_ref is not None
        if target_ref is None:
            target_ref = self._probe_surface_ref(part, str(surface))
        # The inside check needs the SOLID, and it is only meaningful when the
        # target is something else: against the body itself "inside" and "on the
        # surface" both read 0.0000 (measured on a 40x30x20 box), so passing it
        # would dress a shrug up as an answer.
        solids: list[tuple[str, Any]] = []
        if not target_is_body:
            # EVERY body, not part.MainBody: measured on B30 2026-11-16 with a
            # second body named 'Upper' holding a solid 100 mm higher, a station
            # inside 'Upper' answered inside_solid false when only MainBody was
            # asked - the same silent false a caller cannot distinguish from
            # "in thin air".
            try:
                for position in range(1, int(part.Bodies.Count) + 1):
                    body = part.Bodies.Item(position)
                    try:
                        if int(body.Shapes.Count) <= 0:
                            continue
                    except Exception:  # noqa: BLE001 - cannot count: still ask
                        pass
                    solids.append((str(body.Name),
                                   part.CreateReferenceFromObject(body)))
            except Exception:  # noqa: BLE001 - no body list: fall back to one
                solids = []
            if not solids:
                try:
                    solids = [(str(part.MainBody.Name),
                               part.CreateReferenceFromObject(part.MainBody))]
                except Exception:  # noqa: BLE001 - a part with no body
                    solids = []
        result = fidelity.surface_probe(
            self.conn, target_ref, points, direction, tolerance, iterations,
            solids=solids)
        rows = result["rows"]
        filled = [row for row in rows if "distance_mm" in row or "offset_mm" in row]
        failed = [row for row in rows if row.get("error")]
        calibration = result.get("calibration") or {}

        report: dict[str, Any] = {
            "ok": True,
            "surface": str(surface),
            "mode": "along" if direction else "nearest",
            "probes": rows,
            "stations": len(rows),
            "usable_stations": int(result.get("usable_rows") or 0),
            "inside_checked_against": result.get("inside_checked_against"),
            "probes_created": result.get("probes_created"),
            "left_behind": result.get("left_behind"),
            "calibration": calibration,
            "tips": [],
        }
        if direction:
            report["direction"] = [round(float(value), 6) for value in direction]
        tips = report["tips"]
        if not filled:
            tips.append(
                "No probe answered. The target has to be something SPAWorkbench can "
                "measure and a point can be set against - a GSD surface, a face "
                "('Face.3') or a body. A datum plane or a sketch is not one.")
        elif direction:
            converged = sum(1 for row in filled if row.get("converged"))
            stalled = sum(1 for row in filled if row.get("stalled"))
            restarted = sum(1 for row in filled
                            if row.get("restart_mm") is not None)
            if converged < len(filled):
                tips.append(
                    f"{len(filled) - converged} of {len(filled)} probe(s) did NOT "
                    'converge. That is NOT the same as "the line misses the '
                    'surface": the walk moves along the axis by the axial part of '
                    'the gap, and '
                    "component, so when the nearest point sits at RIGHT ANGLES to "
                    f"the axis there is no step to take ({stalled} of them stopped "
                    "that way). Those rows answer offset_mm and surface_point as "
                    "null and usable as false, because a number there would look "
                    "like a hit and is not one; what they did reach is under "
                    "last_iterate_mm with gap_mm saying how far off it is. Start "
                    "outside the solid, name a surface the line really crosses, or "
                    "raise max_iterations.")
            if restarted:
                tips.append(
                    f"{restarted} probe(s) stalled and were RESTARTED at the "
                    "distance already measured along the axis (forward first, the "
                    "opposite end only when that is no better) - restart_mm on the "
                    "row is where, and stalled marks it. A restart that converged "
                    "is a real hit; one that did not is reported as a miss like any "
                    "other.")
            worst = max(float(row.get("gap_mm") or 0.0) for row in filled)
            tips.append(
                f"The offsets are distances along {report['direction']}; the worst "
                f"gap between the solved point and the surface is {worst:.4f} mm. "
                "A NEGATIVE offset means the surface was met BEHIND the start "
                "point, which is legal: the axis is a line, not a ray.")
            behind = sum(1 for row in filled
                         if row.get("offset_mm") is not None
                         and float(row["offset_mm"]) < 0)
            if behind:
                tips.append(
                    f"{behind} probe(s) met the surface behind the start point "
                    "(negative offset).")
        else:
            rows_with_distance = [row for row in filled if "distance_mm" in row]
            if rows_with_distance:
                low = min(float(row["distance_mm"]) for row in rows_with_distance)
                high = max(float(row["distance_mm"]) for row in rows_with_distance)
                tips.append(
                    f"Distances are NEAREST distances, from {low:.4f} to "
                    f"{high:.4f} mm. On a sloped face the nearest point is not the "
                    "height on your axis - pass 'direction' for that.")
            if any(row.get("on_surface_or_inside") for row in filled):
                tips.append(
                    "At least one probe read 0.0000 mm with itself as the closest "
                    "point: that point is ON the target or INSIDE it, and against a "
                    "solid body the two cannot be told apart (measured on a "
                    "40x30x20 box). Name a face or a surface when the side matters.")
            disagree = [row for row in filled
                        if row.get("agrees") is False]
            if disagree:
                tips.append(
                    f"{len(disagree)} probe(s) report a distance that does not match "
                    "the length of the returned offset vector; do not quote those "
                    "rows - they are listed with both numbers.")
        inside = [row for row in filled if row.get("inside_solid") is True]
        if inside:
            # The 2026-11-16 round reported a "fake hit" from a start point inside
            # the bottle. Measured back on B30: an inside start that the axis DOES
            # reach gives a real hit, and an inside start whose axis does not gives
            # a non-converged row - but neither says "you started inside the
            # material", which is the fact that makes the row worth re-reading.
            # Round 16 then found this flag missing exactly there (null on every
            # along row whose line missed), so the test above is now mode-free.
            missed = [row for row in inside if not row.get("usable")]
            tips.append(
                f"{len(inside)} probe(s) START INSIDE the part's solid "
                "(inside_solid=true). Against a face this is still a real distance "
                "- to that face - but a modelling station inside the material is "
                "not what a skin offset is built from, so check the start points."
                + (f" {len(missed)} of them also failed to reach the surface, so "
                   "their offset is null - starting inside is the usual reason a "
                   "line finds the surface behind it or not at all."
                   if missed else ""))
        if calibration.get("ok") is True:
            where = ""
            station = calibration.get("station")
            if station and int(station) != 1:
                where = (f" Station {int(station)} of {calibration.get('stations')} "
                         "was used, because station 1 gave nothing to check against.")
            if calibration.get("mode") == "along":
                tips.append(
                    "Calibrated: the same ray started "
                    f"{calibration.get('stepped_mm')} mm earlier along the axis "
                    f"returned an offset larger by {calibration.get('read_mm')} mm, "
                    f"and the hit point moved {calibration.get('foot_drift_mm')} mm."
                    + where)
            else:
                tips.append(
                    f"Calibrated: the foot point of station {station} was stepped "
                    f"{calibration.get('stepped_mm')} mm along its normal and read "
                    f"back {calibration.get('read_mm')} mm, foot drift "
                    f"{calibration.get('foot_drift_mm')} mm." + where)
        elif calibration.get("ok") is False:
            tips.append(
                "NOT CALIBRATED: the known-answer step did not read back "
                f"({calibration.get('read_mm')} mm instead of "
                f"{calibration.get('stepped_mm')} mm, point drift "
                f"{calibration.get('foot_drift_mm')} mm). The numbers above are "
                "then not surface distances - report this rather than using them.")
        elif calibration.get("reason"):
            tips.append("Calibration unavailable: " + str(calibration["reason"]))
        if failed:
            tips.append(f"{len(failed)} probe(s) failed; each row carries its error.")
        if result.get("left_behind"):
            tips.append(
                f"{int(result['left_behind'])} helper element(s) could not be "
                "removed and are still in the tree; they reference nothing.")
        return json.dumps(report, ensure_ascii=False, indent=2)

    def _probe_surface_ref(self, part: Any, name: str) -> Any:
        """A reference to the thing the caller NAMED, not to a propagated copy.

        MEASURED, and it changes what the answer means (B30 2026-11-16): the
        generic resolver turns 'Face.N' into an Extract with
        ``PropagationType = 1``, and on a solid that extract propagates across the
        tangent edges - ``GetMeasurable(that extract).Area`` reads 5200.000 mm2 on
        a 40x30x20 box, which is the whole shell, while the face itself is
        1200.000. Probing through it answered "the nearest point of the SHELL",
        so a station inside the solid came back 9.5 mm from a face that is 10.5 mm
        away - a number about a different face than the one that was named, which
        is exactly the credibility defect round 15 reported.

        So 'Face.N' / 'Vertex.N' are taken straight from the topology search, with
        no Extract: the raw face measurable reports its own area (1200/1200/600/
        800/600/800 on that box) and its own distances. No element is created in
        the tree either, which the Extract would have been.
        """
        match = self._TOPO_NAME.fullmatch(name.strip())
        if match and match.group(1).capitalize() in ("Face", "Vertex"):
            index = int(match.group(2))
            sel = self.conn.hso
            try:
                sel.Clear()
                sel.Add(self.conn.get_active_part_body())
                search_topology(sel, match.group(1).capitalize())
                total = int(sel.Count)
                if not 1 <= index <= total:
                    raise ArgumentOutOfRange(
                        f"'{name}' is out of range: the active body has {total} "
                        f"{match.group(1).capitalize().lower()}s. Use "
                        "catia_list_faces to see them.")
                return sel.Item(index).Reference
            finally:
                try:
                    sel.Clear()
                except Exception:  # noqa: BLE001
                    pass
        return self._ref(name)

    def _plane_normal_to_curve(self, args: dict[str, Any]) -> str:
        """A datum plane normal to a curve, with its origin ON that curve.

        The 2026-11-08 report needed the tutorial's "Normal to Curve + Set Origin
        on Curve" and had to fake it with a frame sketch, which gives a sketch but
        no plane element for later features to reference. Both halves exist in the
        type library and were read out of it on B30 (2026-11-08):
        ``AddNewPlaneNormal(iCurve, iPt)`` and
        ``AddNewPointOnCurveFromPercent(iCurve, ...)``, so nothing is guessed
        here except the point's parameter convention - and that one is reported
        back from the measurement rather than asserted.
        """
        self.conn.ensure_connected()
        curve = args["curve"]
        position = float(args.get("position", 0.5))
        if not 0.0 <= position <= 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the curve's length: 0 is its start, 1 "
                f"its end, 0.5 the middle. Got {position}. Compose with a curve "
                "whose direction you know (catia_gsd_line or catia_gsd_spline).",
                code="POSITION_OUT_OF_RANGE", stage="validate")

        part = self.conn.get_active_part()
        factory = self._factory()
        geoset = self._get_geoset()
        curve_ref = self._ref(curve)

        # Three arguments, not two: the type library names them
        # (iCrv, iLong, iOrientation) and a two-argument call answers
        # "无效的参数数目 / invalid number of arguments" - measured on B30
        # 2026-11-08, after the same two-argument guess had been reported as if
        # the plane call were the one refusing.
        point = factory.AddNewPointOnCurveFromPercent(curve_ref, position, 0)
        geoset.AppendHybridShape(point)
        point_name, _ = self._free_name(part, f"{curve}_at{position:g}")
        point.Name = point_name
        try:
            part.UpdateObject(point)
        except Exception as error:  # noqa: BLE001 - the point is the blocker
            # THE POINT IS ALREADY IN THE TREE WHEN THIS RAISES. It was appended
            # and named a few lines up, so a caller that only sees the exception
            # is left with an element that cannot update - and CATIA stops every
            # later update at it. The 2026-11-11 report hit exactly this: the
            # engrave said "Nothing this call created was left behind", the point
            # stayed, and catia_update_part then named it as the blocker, 2/2.
            self._drop_element(point)
            gone = self._name_gone(part, point_name)
            raise PreconditionRejected(
                f"CATIA refused a point at {position:g} along '{curve}' "
                f"({str(error).splitlines()[0][:120]}). A plane normal to a curve "
                "needs a point ON that curve, so the plane was not attempted. "
                + (f"The point this call had already added ('{point_name}') was "
                   "removed again, so the tree is as it was."
                   if gone else
                   f"THE POINT THIS CALL ADDED ('{point_name}') COULD NOT BE "
                   "REMOVED or could not be checked for - if it is still in the "
                   "tree it will stop every later update. Look for it and delete "
                   "it with catia_delete_feature if present.")
                + " '" + curve + "' may not be a curve - a surface or a plane "
                "cannot carry a parameter.",
                code="POINT_ON_CURVE_FAILED", stage="execute",
                modified=not gone,
            ) from error

        where = self._on_curve_note(part, curve_ref, position)
        plane = factory.AddNewPlaneNormal(curve_ref,
                                         part.CreateReferenceFromObject(point))
        return self._finish(
            plane, args.get("name"),
            f"Plane normal to '{curve}' at {position:g} of its length "
            f"(origin '{point_name}'{where}). This is the 'Normal to Curve, origin "
            "on curve' plane - unlike a frame sketch it is a tree element, so "
            "later features can reference it directly.",
        )

    def _on_curve_note(self, part: Any, curve_ref: Any, position: float) -> str:
        """``" on a 100.000 mm curve, 50.000 mm along it"`` - measured.

        The point's own coordinates cannot be read back (`GetPoint` answers
        「方法 GetPoint 失败」 on this build: it wants a by-ref array), so the
        position is reported from the curve's measured LENGTH instead - and that
        length is what makes ``position`` mean something specific. Measured on B30
        2026-11-08: the parameter is a FRACTION, not a length in mm - a point at
        0.5 on a 100 mm line put the plane 0.000 mm from a datum point at z=50,
        and 49.5 mm would be what a length would have given.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            length = float(spa.GetMeasurable(curve_ref).Length)
        except Exception:  # noqa: BLE001 - a curve with no length reports nothing
            return ""
        if not length:
            return ""
        return (f" - which is {position * length:.3f} mm along a {length:.3f} mm "
                "curve, because position is a fraction of the length")

    def _translate(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        element = args["element"]
        distance = float(args["distance"])
        direction, direction_note = self._direction_obj(args["direction"], element)
        translate = self._factory().AddNewTranslate(
            self._ref(element), direction, distance)
        return self._finish(
            translate, args.get("name"),
            f"'{element}' copied and moved {distance:g} mm.{direction_note}",
        )

    # ────────────────────────────────────────────────────────────
    # Surface → solid bridges (Part Design features on GSD surfaces)
    # ────────────────────────────────────────────────────────────

    def _thick_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        surface_ref = self._ref(args["surface"])
        thickness1 = args["thickness1"]
        thickness2 = args.get("thickness2", 0)

        part.InWorkObject = body
        # AddNewThickSurface(surface, isymmetric, top offset, bottom offset)
        thick = part.ShapeFactory.AddNewThickSurface(surface_ref, 0, thickness1, thickness2)
        try:
            self._safe_update(thick)
        except Exception as first_error:
            # RETRY ONCE, same arguments, before saying anything about geometry.
            # Reported 2026-11-04: a 0.3 mm thickening failed on the last step of
            # a 13-step plan, then succeeded immediately when called alone, and
            # again with the whole tree visible - same document, same session,
            # same numbers. This operator is session-sensitive the way the loft
            # already documented is, and gsd_multi_section_surface has said
            # "retry once" for months while thick_surface said nothing and
            # instead handed the caller a radius to design against.
            first_reason = str(first_error).splitlines()[0][:200]
            try:
                thick = part.ShapeFactory.AddNewThickSurface(
                    surface_ref, 0, thickness1, thickness2)
                self._safe_update(thick)
            except Exception as second_error:
                total = abs(float(thickness1)) + abs(float(thickness2))
                # The number that is actually compared against the curvature is
                # ONE SIDE's offset, not the two added together - see the four
                # measurements in _offset_blocker.
                side = max(abs(float(thickness1)), abs(float(thickness2)))
                raise RuntimeError(
                    f"{second_error} ThickSurface offset {thickness1}+{thickness2} mm "
                    "and the update failed TWICE - this call already retried once "
                    f"with the same arguments (first attempt: {first_reason}). The "
                    "usual cause is geometric, not an argument: if the surface is "
                    "thinner somewhere than the total offset, the two offset faces "
                    "cross and CATIA refuses - measured on a 2.30 mm lens section "
                    "with 1.27/1.27 and with 2.54/0, both refused, while a 6 mm "
                    "hexagon of the same shape thickened."
                    + self._offset_blocker(part, total, side)
                ) from second_error
            self.conn.refresh_display()
            return (
                f"ThickSurface solid created from '{args['surface']}' "
                f"({thickness1}/{thickness2} mm) on the SECOND attempt. The first "
                f"update failed with: {first_reason}. That is session-sensitive, "
                f"not a property of the surface - it succeeded with identical "
                f"arguments, so do not re-design on the strength of the first "
                f"failure. Feature: '{thick.Name}'"
            )
        self.conn.refresh_display()
        return (
            f"ThickSurface solid created from '{args['surface']}' "
            f"({thickness1}/{thickness2} mm). Feature: '{thick.Name}'"
        )

    def _offset_blocker(self, part: Any, total: float, side: float | None = None) -> str:
        """The tightest radius of curvature in this document's mesh, measured now.

        "Update failed" is all CATIA says when an offset has to cross itself, and
        the 2026-11-04 report rebuilt a 22-section model twice before working out
        by hand that its valley walls had a 0.19-0.24 mm radius against a 0.3 mm
        wall. The mesh carries that number (measurement._curvature_stats), so it
        is read here and put in the error.

        WHICH NUMBER IS COMPARED AGAINST THAT RADIUS is one side's offset, not
        the two sides added: ``AddNewThickSurface(surface, symmetric, top,
        bottom)`` applies each offset to its own side, so the two faces cross
        when EITHER side exceeds the local radius. Four measurements agree with
        that reading and disagree with "total must stay below the radius":

          0.500 / 0       refused twice at a 0.355 mm radius (bottle base,
                          2026-11-09 - one side of 0.5 over 0.355)
          0.250 / 0.250   built, wall 0.500 (same report - each side 0.25 under
                          0.355, and the TOTAL was still above it)
          2.540 / 0       refused on a 2.30 mm lens section (one side 2.54)
          1.270 / 1.270   refused on the same section (each side 1.27 over the
                          ~1.15 mm half-thickness)

        The 2026-11-09 report's complaint is the reason this is spelled out: the
        old text offered only "keep the total below 0.355 mm", which reads as
        "this wall can never be 0.5 mm" and sent them to abandon the thickness
        the design needed. Splitting the same total across both sides is the
        answer, and it is a different wall only in name.

        It runs in a FAILURE path, so everything is optional: the part is in an
        error state, the export may write nothing, and the caller still has to
        get a usable message. When the measurement cannot be taken, the reply
        says where to get it instead of pretending.
        """
        pointer = (" Run catia_check_surface with thickness=<total> on this document "
                   "to read the smallest radius of curvature and where it is; add "
                   "region, e.g. {\"z\": [-34, -14]}, to look at one band instead of "
                   "the whole model.")
        try:
            from catia_mcp.tools.measurement import (MeasurementTools,
                                                    _curvature_stats)

            captured: dict[str, Any] = {}

            def visit(path: str) -> None:
                captured.update(_curvature_stats(path, total, 2))

            MeasurementTools(self.conn)._mesh_export(part, None, visit)
        except Exception:  # noqa: BLE001 - a failure path may not fail again
            return pointer
        data = captured
        if not data:
            return pointer

        # What the estimate refused to call a bend. A duplicated or double-sided
        # sheet folds back 180 deg, and "radius = facet / pi" from that used to be
        # reported as the blocker - 0.034 mm at the open top border of a skirt,
        # where there was nothing to widen (reported 2026-11-04). Those edges are
        # now excluded, and this says how many so the number cannot silently
        # disappear either.
        excluded = data.get("excluded") or {}
        folded = int(excluded.get("fold_back_edges") or 0)
        ambiguous = int(excluded.get("ambiguous_edges") or 0)
        borders = int(excluded.get("open_boundary_edges") or 0)
        skip = ""
        if folded or ambiguous:
            parts = []
            if folded:
                parts.append(f"{folded} edge(s) fold back by 175 deg or more")
            if ambiguous:
                parts.append(f"{ambiguous} edge(s) are shared by more than two "
                             f"triangles")
            skip = (f" EXCLUDED from this number: {', '.join(parts)} - overlapping "
                    f"or duplicated geometry, where 'radius' would be the facet "
                    f"size, not a bend.")
        if borders:
            skip += (f" The visible mesh has {borders} open boundary edge(s): a "
                     f"surface whose border is visible, so a reading within one "
                     f"facet of a border may describe where the mesh ends rather "
                     f"than a bend.")

        if not data.get("edges_measured"):
            return (f" MEASURED: nothing in the visible mesh is a bend this "
                    f"estimate can use.{skip} Curvature therefore cannot explain "
                    f"the failure; look at the surface's continuity or at a "
                    f"self-intersection." + pointer)

        radius = data.get("tightest_smooth_radius_mm")
        worst = (data.get("tightest_edges") or [{}])[0]
        where = ""
        if worst:
            where = (f" at r={worst.get('r')}, theta={worst.get('theta_deg')} deg, "
                     f"z={worst.get('z')}")
            if worst.get("at_open_border"):
                where += (" (an endpoint of that edge lies on an OPEN BORDER, so "
                          "check whether the bend is real or the mesh ends there)")
        # What the mesh actually covered. This diagnosis reads the DOCUMENT's
        # visible geometry, and the surface being thickened is one element of it.
        # Reported 2026-11-04: a 0.079 mm reading came from a mesh holding nine
        # overlapping lofts plus a skirt, while the element being thickened had
        # two tight edges of its own, both on a seam, and thickened fine once
        # isolated. A number quoted without its scope invites exactly that.
        visible = self._visible_element_count(part)
        scope = ""
        if visible > 1:
            scope = (f" SCOPE: the mesh measured here is the document's VISIBLE "
                     f"geometry - {visible} GSD element(s) are visible and the one "
                     f"being thickened is only one of them, so a tight reading may "
                     f"belong to a neighbour. Hide the others and re-run before "
                     f"acting on any number in this message.")
        on_border = bool(worst.get("at_open_border"))
        # The comparison that matters is ONE side against the radius. When the
        # caller has already split the total, `side` says so and the radius stops
        # being an explanation at all.
        worst_side = total if side is None else side
        if radius is not None and radius < worst_side:
            head = (f" MEASURED: the tightest smooth radius in the visible mesh is "
                    f"{radius:.3f} mm{where}, and the largest SINGLE offset is "
                    f"{worst_side:.3f} mm (of {total:.3f} mm total).")
            if on_border:
                # A CONDITIONAL prescription, not a flat one. The report's point
                # was that "keep the total below 0.079 mm" reads as an instruction;
                # it is only an instruction if the bend is real, and an edge on an
                # open border is where the mesh ends as often as it bends.
                return (head + " That edge lies on an OPEN BORDER, where the mesh "
                        "ends as often as the surface bends - so confirm the bend "
                        "before acting on it. IF THE BEND IS REAL: Widen that "
                        f"feature, or keep EACH SIDE of the offset below "
                        f"{radius:.3f} mm. IF IT "
                        "IS THE BORDER: nothing in the model needs changing, and "
                        f"the failure is elsewhere - a seam or a "
                        f"self-intersection.{skip}{scope}")
            return (head + " There the offset face on that side has to cross the "
                    "other. Two ways out, and the second keeps the wall you "
                    "asked for: (1) widen that feature, or (2) KEEP EACH SIDE "
                    f"BELOW {radius:.3f} mm - this call takes two offsets and "
                    "CATIA applies one to each side, so the SAME total wall split "
                    "in half is compared against the radius one side at a time. "
                    "Measured on a bottle base (2026-11-09): 0.500 on one side "
                    "was refused twice against a 0.355 mm radius, 0.250/0.250 "
                    "built with a 0.500 mm wall - same thickness, different "
                    f"argument. (Read from the document's VISIBLE mesh over "
                    f"{data['edges_measured']} interior edges; the estimate runs a "
                    f"few percent low.){skip}{scope}")
        # ONE SIDE, ALWAYS (0.3.95). The old sentence compared the radius with
        # `total` even when the caller had split it, so 0.1/0.1 was reported as
        # "NOT below the 0.200 mm offset" while the rule this package states
        # everywhere is "EACH SIDE's offset". A report quoted the two side by side
        # (2026-11-10, P1-4); both now use the same number. The branch that read
        # `radius < total` was unreachable anyway - whoever got there had already
        # passed `radius < side` - so it is gone rather than fixed twice.
        if radius is not None:
            return (f" MEASURED: the tightest smooth radius in the visible mesh is "
                    f"{radius:.3f} mm{where}, which is NOT below the "
                    f"{worst_side:.3f} mm single-side offset"
                    + (f" (of {total:.3f} mm total)" if side is not None else "")
                    + ", so on what this mesh resolves, curvature does not explain "
                    "the failure. Look at a seam or a self-intersection in the "
                    "surface itself, not at its radius. NEXT STEP THAT RUNS: "
                    "catia_check_surface on the surface reports its creases and "
                    "non-manifold edges - a seam shows up as one of them, and an "
                    "extract of a periodic loft face carries one. If it is a seam, "
                    "take ONE piece of it with catia_gsd_boundary(edge=N) and "
                    "thicken that piece instead of the whole face."
                    f"{skip}{scope}")
        return pointer

    def _visible_element_count(self, part: Any) -> int:
        """How many GSD elements are visible - i.e. what an STL export contains.

        Read from ``HybridShape.Visible``, which is readable even where writing it
        is refused (setting ``Item.Visible`` fails; catia_set_visibility goes
        through SetShow). An element whose flag cannot be read counts as visible:
        over-reporting the scope is honest, under-reporting it is not.
        """
        total = 0
        try:
            bodies = part.HybridBodies
            for index in range(1, bodies.Count + 1):
                try:
                    shapes = bodies.Item(index).HybridShapes
                    for position in range(1, shapes.Count + 1):
                        try:
                            if shapes.Item(position).Visible:
                                total += 1
                        except Exception:  # noqa: BLE001
                            total += 1
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001 - no geometrical sets at all
            return 0
        return total

    def _close_surface(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        surface_ref = self._ref(args["surface"])
        part.InWorkObject = body
        close = part.ShapeFactory.AddNewCloseSurface(surface_ref)
        self._safe_update(close)
        self.conn.refresh_display()
        return f"CloseSurface solid created from '{args['surface']}'. Feature: '{close.Name}'"
