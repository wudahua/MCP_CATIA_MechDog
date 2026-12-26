"""Sketcher tools for CATIA V5.

2D sketch creation and editing: lines, circles, rectangles, arcs, splines, constraints.
All dimensions are in millimeters. CATIA COM API uses millimeters natively.
"""

from __future__ import annotations

from catia_mcp.tools.sketcher.schemas import get_tool_definitions as _get_sketcher_tool_definitions
from catia_mcp.tools.sketcher.strokes import SketcherStrokesMixin

import json
import math
from typing import Any, Sequence

from catia_mcp.connection import CATIAConnection
from catia_mcp import interpolate
from catia_mcp import nurbs
from catia_mcp.fonts import has_glyph
from catia_mcp.fonts import supported as font_charset
from catia_mcp.fonts import text_to_outlines, text_to_strokes
from catia_mcp import offset as offset_geometry
from catia_mcp.geometry2d import crossings, describe, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    operation_result,
    envelope_message,
    success_result,
)
from catia_mcp.sketch_frames import plane_angle_frame, point_world
from catia_mcp.topo_search import topology_reference


#: How closely a SAMPLED sketch spline has to follow the exact curve, in mm.
#:
#: 0.03 rather than 0.01 since 0.3.146. The 2026-11-18 acceptance report (R1)
#: counted what the 0.01 default cost: 65 point elements for a 3-control-point
#: quadratic and 129 for a 5-point cubic with two spans, and a rebuilt P06 grew
#: from ~400 KB to 491 KB. Those points are the spline's DEFINITION - deleting
#: one changes the curve - and GeometricElements has no Remove, so the caller has
#: no way to trim them afterwards. 0.03 mm still draws a 3-point quadratic at 17
#: samples and a 4-point cubic at 33, and the reply states the deviation it
#: actually reached, so a caller with a 0.02 mm spec passes tolerance=0.02.
DEFAULT_SAMPLING_TOLERANCE_MM = 0.03

#: Samples per span the automatic fit may use at most.
#:
#: The same report: a curve is not allowed to fill a sketch on its own. Past 32
#: the reply says the tolerance was not met and what raising 'samples' would buy.
MAX_SAMPLES_PER_SPAN = 32


def _limited_by(fit: dict[str, Any]) -> str | None:
    """What ended the sampling fit: ``"cap"``, ``"samples"``, or None.

    The 2026-11-18 report (P4) asked for this because ``sampling_tolerance_met:
    false`` conflates two different situations: the 32-per-span budget ran out
    (raise ``samples`` and it may pass) and the caller's own count was not enough
    (nothing was capped). ``None`` means the tolerance was met and no limit
    applied at all - the same "no claim" reading as ``drawn_error_mm: null``.
    """
    if fit["met"]:
        return None
    return "cap" if fit.get("capped") else "samples"


def _pair(value: Any, complaint: str) -> list[float]:
    """``[x, y]`` from whatever shape the caller sent, or a clear refusal."""
    if isinstance(value, dict):
        value = [value.get("x"), value.get("y")]
    if value is None:
        raise ArgumentRejected(f"{complaint}; got nothing.",
                               code="BAD_ARGUMENT", stage="validate")
    try:
        numbers = [float(item) for item in value]
    except (TypeError, ValueError) as exc:
        raise ArgumentRejected(f"{complaint}; got {value!r}.",
                               code="BAD_ARGUMENT", stage="validate") from exc
    if len(numbers) != 2:
        raise ArgumentRejected(
            f"{complaint}; got {len(numbers)} number(s).",
            code="BAD_ARGUMENT", stage="validate")
    return numbers


def _on_circle(center: Sequence[float], radius: float,
               degrees: float) -> list[float]:
    """The point at ``degrees`` on the circle, counter-clockwise from +X."""
    radians = math.radians(degrees)
    return [center[0] + radius * math.cos(radians),
            center[1] + radius * math.sin(radians)]


def _point_gap(first: Sequence[float], second: Sequence[float]) -> float:
    return math.dist(first, second)


#: How far the two ends may sit from R around a MIRRORED centre and still count
#: as "the same arc, written in the other sign convention". 1e-3 mm, the same
#: order as a seam: the nail-clipper table fits to 1.2e-4 mm, which is what a
#: table whose coordinates are rounded to 0.001 mm can do.
CENTRE_MIRROR_TOL_MM = 1e-3


def _centre_mirrors(center: Sequence[float],
                    radius: float,
                    p1: Sequence[float],
                    p2: Sequence[float]) -> dict[str, Any] | None:
    """The same radius DOES fit both ends around the centre with one sign flipped.

    Measured on the 2026-12-12 nail-clipper spec (TXT v2.6, appendix B): 8 of
    its arc rows carry a centre that is not the stated radius from their own
    two ends, and every one of the 8 fits once ONE coordinate's sign is flipped
    (to 1.2e-4 mm on a table rounded to 0.001) - 6 rows in P02.S2 on v, 2 in
    P02.S3 on u. One table written in the
    other sign convention from the points printed beside it, not eight typos,
    and invisible in the numbers until somebody checks the radius. Before this,
    the reply offered only "pass radius=<what one end says>" and "move the
    ends", both of which change the shape; the flip keeps centre, radius and
    both ends and is a different reading of the same row.
    """
    found: list[tuple[float, str, list[float]]] = []
    for label, candidate in (("v", [center[0], -center[1]]),
                             ("u", [-center[0], center[1]]),
                             ("u and v", [-center[0], -center[1]])):
        if _point_gap(candidate, center) < 1e-12:
            continue
        gap = max(abs(_point_gap(candidate, p1) - radius),
                  abs(_point_gap(candidate, p2) - radius))
        if gap <= CENTRE_MIRROR_TOL_MM:
            found.append((gap, label, candidate))
    if not found:
        return None
    found.sort(key=lambda row: row[0])
    gap, label, candidate = found[0]
    return {"centre": candidate, "flip": label, "gap_mm": gap}


def _centre_mirror_hint(mirror: dict[str, Any], number: int, radius: float,
                        center: Sequence[float]) -> str:
    """The sentence a refusal appends when a mirrored centre would have fitted."""
    return (
        f" ONE MORE READING FITS, and it changes nothing but the sign: "
        f"R{radius:.6f} passes through BOTH ends around "
        f"{_fmt_point(mirror['centre'])} - this centre with its {mirror['flip']} "
        f"sign flipped, off by {_fmt_gap(mirror['gap_mm'])} mm - so the row reads "
        "as the other sign convention from the points beside it. Add "
        f"\"repair_centre\": true to segment {number} to draw it there, or use "
        f"{_fmt_point(mirror['centre'])} as the centre yourself; the radius, both "
        "ends and the sweep are then exactly what was written.")


def _seam_report(plan: Sequence[dict[str, Any]],
                 tolerance: float,
                 prior_ends: Sequence[tuple[str, Sequence[float]]] = (),
                 pending_curves: int = 0
                 ) -> tuple[str, int, float, bool]:
    """Whether the planned segments form a closed loop, and where they do not.

    Returns ``(text, loose_end_count, widest_gap, accounted_for)``. The last
    value is True when the loose ends are explained by ``pending_curves`` and the
    reply must NOT read as a closure verdict.

    ORDER IS NOT PART OF THE QUESTION. Until 0.3.114 this compared segment *i*'s
    end with segment *i+1*'s start, so a caller who passed the segments in the
    order its source data listed them - which is the normal case for a spec table,
    a STEP dump or a SolidWorks feature row - got "8 of 8 junctions are wider than
    0.05 mm, widest 33.4548 mm" for a profile that was perfectly connected, and
    ``catia_close_sketch`` then answered "closed" and the pad came out at the
    analytic volume (reported 2026-11-13, problem 6: the caller had already
    checked the volume by hand, 284.8 mm3, and was told 8 of 8 junctions were
    broken).

    Every end is now matched against every OTHER end. A profile is closed when
    each end has a partner; what the partner's index is does not matter, which is
    also how CATIA's own profile analysis treats it.

    ONLY THE CALL'S OWN SEGMENTS WERE IN THE TABLE (2026-12-04 report, P1-1).
    ``prior_ends`` is what the sketch ALREADY held - lines and splines drawn by
    their own tools before this call. Without it, a profile assembled as "lines
    and arcs here, eight splines next" reported every end that meets a spline as
    loose, which is exactly the report's 8 of 168, 8 of 88 and 8 of 24, and the
    close and the pad both succeeded. ``pending_curves=n`` covers the other
    order, where the curves are drawn AFTER this call: n curves can supply up to
    2n ends, so if the loose count fits inside that budget the reply says what is
    still missing instead of calling the profile open. A gap that survives both
    is a real one and is reported as before.

    The text names, for each loose end, where it is and where the nearest end was
    - that is the number a caller can act on, and it is what the old message
    buried under a wrong pairing.
    """
    ends: list[tuple[int, str, Sequence[float]]] = []
    for index, segment in enumerate(plan, start=1):
        ends.append((index, "ends at", segment["end"]))
        ends.append((index, "starts at", segment["start"]))
    if not ends:
        return "", 0, 0.0, False

    prior: list[tuple[str, Sequence[float]]] = [(str(label), point)
                                                for label, point in prior_ends]
    loose: list[tuple[float, int, str, Sequence[float], str, Sequence[float]]] = []
    widest = 0.0
    for position, (index, word, point) in enumerate(ends):
        best: tuple[float, str, Sequence[float] | None] = (float("inf"), "", None)
        for other, (other_index, other_word, other_point) in enumerate(ends):
            if other == position:
                continue
            gap = _point_gap(point, other_point)
            if gap < best[0]:
                best = (gap, f"segment {other_index}'s {other_word}",
                        other_point)
        for label, other_point in prior:
            gap = _point_gap(point, other_point)
            if gap < best[0]:
                best = (gap, label, other_point)
        gap = best[0]
        if gap > tolerance:
            loose.append((gap, index, word, point, best[1], best[2] or point))
        else:
            widest = max(widest, gap)

    if not loose:
        note = ""
        if len(plan) > 1:
            disorder = []
            for index in range(1, len(plan) + 1):
                following = plan[index % len(plan)]
                if _point_gap(plan[index - 1]["end"], following["start"]) > tolerance:
                    disorder.append(index)
            if disorder:
                first = disorder[0]
                note = (f" They do not follow each other in the order given "
                        f"(segment {first}'s end meets segment "
                        f"{first % len(plan) + 1}'s start, not the next one in "
                        f"the list; {len(disorder)} of {len(plan)} adjacent "
                        "pairs differ) - CATIA builds the loop from the "
                        "elements, not from the order they were drawn in.")
        if prior:
            note += (f" The {len(prior)} end(s) already in this sketch were part "
                     "of the pairing, so a segment that meets an earlier line or "
                     "spline counts as joined.")
        return note, 0, widest, False

    loose.sort(key=lambda item: item[0], reverse=True)
    widest = loose[0][0]
    said = [
        f"segment {index} {word} {_fmt_point(point)} has nothing within "
        f"{tolerance:g} mm - its nearest end is {near_label} {_fmt_point(near_point)}, "
        f"{gap:.4f} mm away"
        for gap, index, word, point, near_label, near_point
        in loose[:4]]
    more = (f"; and {len(loose) - 4} more end(s)" if len(loose) > 4 else "")
    text = "; ".join(said) + more

    if pending_curves > 0 and len(loose) <= 2 * pending_curves:
        # The curves are still to be drawn. Saying NOT CLOSED here is a verdict
        # about an unfinished sketch, and the reporter's three parts all closed
        # and padded at their analytic volume right after this warning.
        return (f" {len(loose)} of {2 * len(ends)} segment end(s) have no partner "
                f"yet ({text}). pending_curves={pending_curves} says "
                f"{pending_curves} more curve(s) are still to be drawn, and they "
                f"can supply up to {2 * pending_curves} ends, so this is NOT a "
                "closure verdict - draw them, then catia_close_sketch reports "
                "what the sketch actually holds.", len(loose), widest, True)
    if pending_curves > 0:
        text += (f" Even the {pending_curves} curve(s) still to be drawn supply "
                 f"only {2 * pending_curves} end(s), so at least "
                 f"{len(loose) - 2 * pending_curves} of these stay loose after "
                 "they are in.")
    return text, len(loose), widest, False


#: How close to a half circle a sweep counts as one, in radians. Inside this
#: band `direction` alone decides which of the two semicircles is drawn, because
#: BOTH directions sweep pi. It is not a formality - see `_sweep_choice`.
HALF_CIRCLE_TOL = 1e-6

#: How far either side of pi a sweep still counts as "a half circle the caller
#: meant", in radians (0.5 degrees). Inside this band the short-arc rule must
#: NOT flip the direction: 180.07 and 179.93 degrees are 0.07 of a degree apart
#: at the ends and indistinguishable as geometry, so "the short way round" has
#: nothing to choose between them and `direction` is the only real signal.
#:
#: 2026-12-13 report, P0-2: p1/p2 gave a near-antipodal pair (9.98 and 190.05
#: degrees, 180.07 apart) with direction='ccw' and got the OTHER semicircle -
#: `from -169.9486 to 9.9838, swept 179.9323`, apex on the -80 side instead of
#: the +100 side. The same call with start_angle/end_angle flipped it again.
#: The report's endpoint rounding is 6 decimals, which at R0.687 is ~1e-4 rad:
#: four orders of magnitude past HALF_CIRCLE_TOL, so the narrow band never saw
#: it and `sweep > pi + tol` flipped it every time. major=true was the only way
#: out. 0.5 deg is wider than any 6-decimal rounding (1e-4 rad = 0.006 deg) and
#: narrower than a sweep a caller would mean as "more than half" (the 2026-11-01
#: rule's own example is 4.39 deg past, and the 181-degree test below).
DIRECTION_WINS_TOL = math.radians(0.5)


def _sweep_choice(a1: float, a2: float, direction: str,
                  major: bool) -> tuple[float, float, bool]:
    """Which way round an arc runs, from the angles of its two endpoints.

    ``(start_rad, sweep_rad, chosen_ccw)``. Two callers need this exact rule and
    they must not drift apart: :meth:`SketcherTools._draw_arc` to build the
    circle, and :meth:`SketcherTools._plan_segment` to know where the arc's
    MIDPOINT is - an arc's circle is rebuilt through its two endpoints and that
    mid point, and the mid point depends on which way round it goes.

    The rule: `direction` picks the way, but a sweep past half a circle flips it
    unless `major` says the long way is what was meant. Reported 2026-11-01: two
    endpoints 4.39 degrees apart answered "355.6117 degrees counter-clockwise".

    THE HALF CIRCLE IS THE ONE PLACE THE RULE HAS NO ANSWER, and it used to pick
    by floating-point noise (2026-11-23 report, P0-1). At exactly 180 degrees
    both ways round sweep pi, so "more than half a circle" is decided by whether
    the caller's coordinates came out a hair above or below antipodal. The
    report's capsule slot: centre (211.171943, 18.704630) R6.142572, p1
    (207.648709, 23.736330), p2 (214.695178, 13.672929), direction 'ccw' - the
    two ends are 180.0000023 degrees apart, 4.0e-08 rad past half, so the old
    `> pi + 1e-9` test flipped it and drew the OTHER semicircle: the cap bulged
    into the slot instead of out of it, and 3 of the report's 8 caps came out
    that way (5 came out right, because their own rounding fell just under pi).
    Nothing in the reply said so; the 2352 mm3 of missing material did.

    So a sweep within `HALF_CIRCLE_TOL` of pi is SET to pi and `direction` is
    kept. 1e-6 rad is 0.000057 degrees - 0.006 mm of arc at R100, and far below
    any difference a caller can mean; the coordinate rounding that produced the
    report's 4e-08 is what this band has to cover, and 6-decimal inputs at R6
    produce up to ~2e-07.
    """
    ccw = (a2 - a1) % (2 * math.pi)
    chosen_ccw = direction != "cw"
    sweep = ccw if chosen_ccw else (2 * math.pi - ccw)
    if not major:
        if sweep > math.pi + HALF_CIRCLE_TOL:
            # NEAR-HALF FIRST (2026-12-13 report, P0-2). A sweep 0.07 of a
            # degree past pi has two ends indistinguishable as geometry, so the
            # short-arc rule has nothing to choose between them and flipping it
            # silently draws the OTHER semicircle. Inside DIRECTION_WINS_TOL the
            # caller's `direction` is kept: the sweep stays exactly what it was
            # and the arc still ends on the other endpoint, where it was asked.
            if sweep > math.pi + DIRECTION_WINS_TOL:
                chosen_ccw = not chosen_ccw
                sweep = 2 * math.pi - sweep
            # else: too close to pi for "the short way" to mean anything; keep it.
        elif abs(sweep - math.pi) <= HALF_CIRCLE_TOL:
            # Exactly half: honour `direction`, and make the sweep exactly pi so
            # the arc ends ON the other endpoint rather than a hair past it.
            sweep = math.pi
        # A sweep a hair UNDER pi needs no branch: the flip above only fires for
        # sweep > pi, so `direction` is already kept.
    start = a1 if chosen_ccw else a2
    return start, sweep, chosen_ccw


#: How far an arc's centre may move to put both of its ends on the radius the
#: caller asked for, as a fraction of that radius. Above it the radius and the
#: endpoints describe two different arcs and the call is refused; below it they
#: are one arc with rounding in the ends.
ARC_CENTRE_DRIFT_LIMIT = 0.05

#: How far the two ends of a radius-less arc may disagree about the radius and
#: still be one arc: ``ARC_RADIUS_SPLIT_REL`` of the radius, never less than
#: ``ARC_RADIUS_SPLIT_ABS`` mm. Measured on the 2026-12-04 report (P1-2): 6 of 30
#: arcs from a reversed-engineered segment table split by 0.000107 to 0.001612 mm
#: (0.0007 % to 0.0023 % of the radius) and every one of them was refused by the
#: old 1e-6 relative guard - a threshold 50x tighter than the 0.001 mm seam the
#: same tool checks. 0.5 % is the point where the ends stop describing one arc:
#: at that split the chord/radius relation no longer agrees with the given centre,
#: which is what the refusal now says with its numbers.
#:
#: THE FLOOR IS 0.01 MM, NOT 0.002 (2026-12-05 report, P3). Scaling purely by
#: 0.5 % of the radius gave an R1.917 hook tip a limit of 0.0096 mm and an R2.0003
#: one a limit of 0.0100 mm. Both of that report's arcs passed (they split by
#: 0.000218 and 0.000738 mm), but a reversed-engineered R2 arc disagreeing by
#: 0.01 mm is ordinary, and at that point the caller is back to passing the
#: radius by hand - the capability is off exactly where the data is coarsest.
#: 0.01 mm is still 20x tighter than the 0.05 mm junction gap the same call
#: checks, so it separates two arcs from one; it is a floor, not a new rule.
ARC_RADIUS_SPLIT_REL = 0.005
ARC_RADIUS_SPLIT_ABS = 0.01

#: How much longer than the diameter a chord may be and still count as the caller's
#: rounding rather than as a contradiction, in mm.
#:
#: It was 1e-9 mm, which is asking the caller's own coordinates for more accuracy
#: than they carry. The 2026-11-23 report (P1-1) handed this build a semicircle -
#: R30, ends at (625.533624, 345.467040) and (659.948211, 296.317917) - whose ends
#: were 60.00000075 mm apart, 3.75e-07 mm past the diameter, and the call was
#: refused with "the two ends are 60.0000 mm apart, which is more than the 60.0000
#: mm diameter, so no arc of R30.0000 can join them at all". The same sketch built
#: fine on their other part, so the tool was unpredictable on 6-decimal data.
#:
#: 1e-5 mm covers the 0.5e-6 rounding of two coordinates each end (up to ~1.4e-6
#: on the chord, ~0.7e-6 on the half) with an order to spare, and is still 100x
#: below CATIA's own 1e-3 mm modelling precision - a chord that much too long is
#: not geometry, it is the last digit of a coordinate.
CHORD_TOL = 1e-5


def _circle_at_radius(first: Sequence[float], second: Sequence[float],
                      center: Sequence[float], radius: float
                      ) -> tuple[list[float], float] | None:
    """The circle of the GIVEN radius through both endpoints, nearest ``center``.

    WHY NOT THREE POINTS (2026-11-19 report, §3.1). This used to fit a circle
    through the two endpoints and the old arc's midpoint, and that midpoint is
    not data: it is computed FROM the radius the caller gave. Feeding it back as
    a third constraint adds no information and freezes the wrong degree of
    freedom, so the whole residual comes out as a radius change - amplified by
    1/(1-cos(sweep/2)), which is 34x for the report's 28-degree web arc. There,
    0.0027 mm of endpoint error became 0.0924 mm of radius AND of centre, and two
    features the drawing calls coaxial (R72.367 twice) came out 0.09 mm apart.
    The same amplification is why a 0.0005 mm error on R10 answered R9.7386.

    Two endpoints and a radius leave exactly one degree of freedom - which side
    the centre is on - and taking the branch nearest the caller's centre keeps
    the radius to the last bit and moves the centre by about the endpoint error
    itself. ``None`` when no such circle exists: the chord is longer than the
    diameter, so the radius and the endpoints are not rounding but a
    contradiction.
    """
    ax, ay = float(first[0]), float(first[1])
    bx, by = float(second[0]), float(second[1])
    half = math.hypot(bx - ax, by - ay) / 2.0
    if half <= 1e-12 or half > radius + CHORD_TOL:
        return None
    middle_x, middle_y = (ax + bx) / 2.0, (ay + by) / 2.0
    nx, ny = ay - by, bx - ax            # normal to the chord, before scaling
    norm = math.hypot(nx, ny)
    if norm <= 1e-12:
        return None
    nx, ny = nx / norm, ny / norm
    # A chord within CHORD_TOL of the diameter is a HALF CIRCLE: there is exactly
    # one circle of this radius through the two ends and its centre is the chord's
    # midpoint, so `height` is 0 (clamped - the ends cannot both be pushed out to
    # the radius without moving the centre, and the centre is what gives).
    height = math.sqrt(max(0.0, radius * radius - half * half))
    best: tuple[list[float], float] | None = None
    for sign in (1.0, -1.0):
        candidate = [middle_x + sign * height * nx, middle_y + sign * height * ny]
        drift = _point_gap(candidate, center)
        if best is None or drift < best[1]:
            best = (candidate, drift)
    return best


def _project_to_circle(point: Sequence[float], center: Sequence[float],
                       radius: float) -> list[float]:
    """Where CATIA will actually put ``point`` when it draws on this circle."""
    dx, dy = float(point[0]) - center[0], float(point[1]) - center[1]
    distance = math.hypot(dx, dy)
    if distance < 1e-12:
        return [center[0] + radius, center[1]]
    scale = radius / distance
    return [center[0] + dx * scale, center[1] + dy * scale]


def _fmt_coord(value: float) -> str:
    """Four decimals, and never ``-0.0000``.

    The same rule as ``_mm`` (which was written for ``centred on (-0.000, 0.000)``
    in 0.3.113) at the precision points are printed with. It showed up again as a
    bulge apex of ``(-0.0000, -20.0000)`` for an arc whose apex is exactly
    (0, -20): a minus sign on a coordinate that is zero reads as a direction.
    """
    if abs(value) < 5e-5:
        return "0.0000"
    return f"{value:.4f}"


def _fmt_point(point: Sequence[float]) -> str:
    return "(" + ", ".join(_fmt_coord(float(c)) for c in point[:2]) + ")"


def _fmt_gap(value: float) -> str:
    """A residual written at a precision that can still be read.

    0.3.156: ``{deviation:.6f}`` printed a 1.4e-9 mm gap as ``0.000000`` while the
    message said the arc was "off its own circle" - i.e. the reply asserted a
    disagreement and then showed zero, which reads as a broken check. The
    2026-11-21 report (P1-16) hit exactly that and could not tell how many digits
    to add. Below 1e-4 mm the number is written in scientific notation instead.
    """
    if value == 0:
        return "0"
    if 1e-4 <= abs(value) < 1e4:
        return f"{value:.6f}"
    return f"{value:.3e}"


def _fmt_gap_signed(value: float) -> str:
    """``_fmt_gap`` with an explicit sign - "%+.3e" on a string would raise."""
    return ("+" if value >= 0 else "-") + _fmt_gap(abs(value))


def _mm(value: float) -> str:
    """Three decimals, and never ``-0.000``: a round-off just below zero is zero.

    The first run of the 0.3.113 audit asserted ``centred on (0.000, 0.000)`` and
    got ``centred on (-0.000, 0.000)`` - a correct number written so that a
    caller comparing text sees a minus sign.
    """
    if abs(value) < 5e-4:
        return "0.000"
    return f"{value:.3f}"


def _stroke_box(strokes: list[list[list[float]]]
                ) -> tuple[float, float, float, float]:
    """``(h_min, h_max, v_min, v_max)`` over every point of the strokes.

    Returned on EVERY catia_text_strokes call, not only with include_points: the
    report of 2026-11-12 measured 32.6 mm of text against a 32 mm pocket and
    found it out by printing 36 points and taking min/max by hand.
    """
    xs = [float(point[0]) for stroke in strokes for point in stroke]
    ys = [float(point[1]) for stroke in strokes for point in stroke]
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), max(xs), min(ys), max(ys))


def _stroke_data(strokes: list[list[list[float]]], include: bool,
                 limit: int = 600) -> str:
    """The polylines as data, so a caller can put them somewhere else.

    ``catia_text_strokes`` draws into a sketch and used to answer with counts
    only, so the 2026-11-11 report had to import ``catia_mcp.fonts`` to get the
    same numbers - which works for a caller who can read this repository and not
    for one talking over MCP. The limit keeps a long title from turning a reply
    into a wall of numbers; what is left over is COUNTED, never dropped silently.
    """
    if not include:
        return ""
    printed: list[str] = []
    used = 0
    left = 0
    for stroke in strokes:
        if used + len(stroke) > limit:
            left += len(stroke)
            continue
        printed.append("[" + ", ".join(f"[{float(x):.4f}, {float(y):.4f}]"
                                       for x, y in stroke) + "]")
        used += len(stroke)
    text = (" POINTS (sketch mm, same coordinates the sketch got): "
            + ", ".join(printed) + ".")
    if left:
        text += (f" {left} further point(s) were not printed because this reply "
                 f"stops at {limit}; call catia_text_strokes on fewer characters or "
                 "read catia_mcp.fonts.text_to_strokes directly for all of them.")
    return text




def _vector_text(values: list[float]) -> str:
    """``"(0, 0, 1)"`` - a direction as it would be typed back in."""
    return "(" + ", ".join(f"{float(c):g}" for c in values) + ")"


# Plane name mapping
PLANE_MAP = {
    "xy": "PlaneXY",
    "yz": "PlaneYZ",
    "zx": "PlaneZX",
    "xz": "PlaneZX",  # alias
}


class SketcherTools(SketcherStrokesMixin):
    """Tools for 2D sketch operations in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_sketch: Any | None = None
        self._active_factory: Any | None = None
        # Endpoints of the profile as drawn, in sketch coordinates. Kept
        # because the COM API will not give them back: see _draw_arc.
        self._profile_ends: list[tuple[float, float]] = []
        # What this session drew into each sketch, by sketch name. The only
        # read-back that survives closing a sketch, because it comes from the
        # arguments rather than from CATIA (see the note in _get_geometry).
        self._drawn: dict[str, list[dict[str, Any]]] = {}

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_sketcher_tool_definitions()


    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str | dict[str, Any]:
        match tool_name:
            case "catia_create_sketch":
                return self._create_sketch(
                    arguments.get("plane", "xy"), arguments.get("offset"),
                    arguments.get("name")
                )
            case "catia_close_sketch":
                return self._close_sketch(bool(arguments.get("structured", False)),
                                          arguments.get("purpose"),
                                          arguments.get("sketch_name"))
            case "catia_sketch_line":
                return self._draw_line(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                    arguments.get("construction", False),
                )
            case "catia_sketch_rectangle":
                return self._draw_rectangle(
                    arguments["x1"], arguments["y1"],
                    arguments["x2"], arguments["y2"],
                )
            case "catia_sketch_centered_rectangle":
                return self._draw_centered_rectangle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["width"], arguments["height"],
                )
            case "catia_sketch_circle":
                return self._draw_circle(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["radius"],
                    bool(arguments.get("driven", True)),
                )
            case "catia_sketch_ellipse":
                return self._draw_ellipse(
                    arguments.get("cx", 0), arguments.get("cy", 0),
                    arguments["major"], arguments["minor"],
                    arguments.get("angle", 0),
                    bool(arguments.get("construction", False)),
                    bool(arguments.get("driven", True)))
            case "catia_sketch_arc":
                return self._draw_arc(
                    arguments["cx"], arguments["cy"], arguments["radius"],
                    arguments.get("start_angle"), arguments.get("end_angle"),
                    p1=arguments.get("p1"), p2=arguments.get("p2"),
                    direction=arguments.get("direction") or "ccw",
                    major=bool(arguments.get("major", False)),
                )
            case "catia_sketch_spline":
                return self._draw_spline(
                    arguments.get("points"), arguments.get("closed", False),
                    max_segment_mm=arguments.get("max_segment_mm"),
                    control_points=arguments.get("control_points"),
                    degree=arguments.get("degree"),
                    knots=arguments.get("knots"),
                    weights=arguments.get("weights"),
                    samples=arguments.get("samples"),
                    tolerance=arguments.get("tolerance"),
                    structured=bool(arguments.get("structured", False)),
                )
            case "catia_sketch_point":
                return self._draw_point(arguments["x"], arguments["y"],
                                        bool(arguments.get("construction", False)))
            case "catia_sketch_constraint":
                return self._add_constraint(arguments)
            case "catia_set_constraint_value":
                return self._set_constraint_value(arguments.get("sketch_name"),
                                                  arguments["constraint"],
                                                  arguments["value"])
            case "catia_sketch_get_geometry":
                return self._get_geometry(arguments.get("sketch_name"),
                                          bool(arguments.get("hide_construction", True)))
            case "catia_sketch_edit":
                return self._edit_sketch(arguments.get("sketch_name"))
            case "catia_sketch_delete_element":
                return self._delete_element(arguments["index"],
                                            arguments.get("sketch_name"),
                                            bool(arguments.get("recompute", True)))
            case "catia_sketch_copy":
                return self._copy_sketch(arguments)
            case "catia_sketch_strokes":
                return self._draw_strokes(arguments["strokes"],
                                          bool(arguments.get("construction", False)))
            case "catia_sketch_profile":
                return self._draw_profile(
                    arguments["segments"],
                    float(arguments.get("tolerance", 0.05)),
                    bool(arguments.get("strict_arc", False)),
                    int(arguments.get("pending_curves", 0) or 0),
                    bool(arguments.get("allow_reversed_arcs", False)),
                    arguments.get("offset"))
            case "catia_text_strokes":
                return self._draw_text(arguments)
            case _:
                raise ArgumentRejected(f"Unknown sketcher tool: {tool_name}")

    def _ensure_sketch_open(self) -> None:
        if self._active_sketch is None:
            raise PreconditionRejected(
                "No active sketch. Use catia_create_sketch first to open a sketch."
            )

    def _reference_plane(self, part: Any, body: Any, plane_key: str,
                         offset: float | None) -> Any:
        """Reference to the sketch support: a main plane, or one offset from it.

        The offset plane is inserted into the body, not into a geometrical set:
        AddNewPad refuses a sketch whose support lives outside the body (E_FAIL
        from the factory), which is not an error message that points anywhere
        useful. Without offsets at all, every feature that sits at z=0 can be
        modelled and nothing else can - which is the wall a spec like a cylinder
        with a counterbore at z=352.5 hits immediately.
        """
        origin = part.OriginElements
        ref = part.CreateReferenceFromObject(getattr(origin, PLANE_MAP[plane_key]))
        if offset is None or abs(offset) < 1e-9:
            return ref

        factory = part.HybridShapeFactory
        # Negative offsets go the other way along the plane normal.
        plane = factory.AddNewPlaneOffset(ref, abs(offset), offset < 0)
        plane.Name = f"Datum_{plane_key}_{offset:g}"
        body.InsertHybridShape(plane)
        part.UpdateObject(plane)
        return part.CreateReferenceFromObject(plane)

    _PLANE_LABELS = {"xy": "XY (front)", "yz": "YZ (right)", "zx": "ZX (top)"}

    # Which global axis each sketch axis is. Measured on V5-6R2020 B30: on zx
    # the H axis runs along global Z and V along X, so a profile drawn "x by z"
    # comes out rotated 90 degrees - reported 2026-10-23 after a barrel built
    # with x=63.42 / z=60.96 instead of x=60.96. Sketch axis names are not
    # negotiable, but they are worth saying out loud in the reply.
    _AXES = {
        "xy": "H = X, V = Y, normal = Z",
        "yz": "H = Y, V = Z, normal = X",
        "zx": "H = Z, V = X, normal = Y",
    }

    @staticmethod
    def _origin_note(placement: dict[str, Any] | None) -> str:
        """World origin of a datum-support sketch, from the recorded placement.

        0.3.203 (2026-12-23 report B2): the reply already stated the H/V/normal 
        RULE ('zx: H = Z, V = X, normal = Y'); the origin is the other half a 
        caller needs to check a coordinate mapping before drawing. The sketch's 
        own GetAbsoluteAxisData takes by-ref arguments that this automation 
        interface cannot call (measured, same wall as Plane.GetFirstAxis), so 
        the origin is computed from the placement this server itself applied."""
        if not isinstance(placement, dict):
            return ""
        if str(placement.get("base")) == "frame":
            origin = placement.get("origin")
            if isinstance(origin, (list, tuple)) and len(origin) == 3:
                return (f" Origin in world coordinates: ({float(origin[0]):g}, "
                        f"{float(origin[1]):g}, {float(origin[2]):g}) mm.")
            return ""
        base = str(placement.get("base") or "").lower()
        try:
            distance = float(placement.get("distance") or 0.0)
        except (TypeError, ValueError):
            return ""
        origins = {"xy": (0.0, 0.0, distance), "yz": (distance, 0.0, 0.0),
                   "zx": (0.0, distance, 0.0)}
        origin = origins.get(base)
        if origin is None:
            return ""
        return (f" Origin in world coordinates: ({origin[0]:g}, {origin[1]:g}, "
                f"{origin[2]:g}) mm.")


    @classmethod
    def _axis_note(cls, plane: Any, placement: dict[str, Any] | None = None) -> str:
        """What H/V mean here - and for a rotated plane, the actual vectors.

        A reconstructed frame is known at creation time (0.3.87 recorded it), so
        answering "unknown for this support" here while `catia_gsd_spline` hands
        over a checked frame two calls later was this server contradicting
        itself: a caller read the first sentence and gave up on the readback that
        would have worked (reported twice, 2026-11-09).
        """
        if isinstance(placement, dict) and placement.get("derived"):
            u = [float(c) for c in placement.get("u") or (1.0, 0.0, 0.0)]
            v = [float(c) for c in placement.get("v") or (0.0, 1.0, 0.0)]
            normal = [u[1] * v[2] - u[2] * v[1],
                      u[2] * v[0] - u[0] * v[2],
                      u[0] * v[1] - u[1] * v[0]]
            return (
                f"H/V/normal: H = {_vector_text(u)}, V = {_vector_text(v)}, normal = "
                f"{_vector_text(normal)} - reconstructed from {placement['derived']} "
                "(this build cannot read a sketch frame back), and checked "
                "against a measured distance the first time coordinates are asked "
                "for")
        if isinstance(plane, str) and plane.lower() in cls._AXES:
            return "H/V/normal: " + cls._AXES[plane.lower()]
        if isinstance(plane, dict):
            kind = str(plane.get("type", "")).lower()
            if kind == "frame":
                return ("H/V/normal: H = your u, V = your v, normal = u x v")
            if kind == "face":
                return ("H/V/normal: the face's own frame, which automation cannot "
                        "read back - prefer an offset datum plane")
            base = str(plane.get("base", "")).lower()
            if base in cls._AXES:
                return "H/V/normal: " + cls._AXES[base]
        return "H/V/normal: unknown for this support (see catia_sketch_get_geometry)"

    def _frame_plane(self, part: Any, body: Any, plane: dict[str, Any]) -> Any:
        """A datum plane from origin + two directions, so (u, v) mean what they say.

        Measured on B30 2026-10-25: a sketch on such a plane takes its H axis from
        ``u`` and its V axis from ``v`` exactly - a rectangle drawn at
        u 0..10 / v 0..4 with origin (17.525, 185.862, 0), u (0.995584, -0.093875,
        0), v (0, 0, -1) padded to x 17.525..27.6686, y 184.9233..187.8532,
        z -4..0, which is O + 10u + 4v plus 2 mm along u x v. That is the point of
        the form: a spec's numbers go in unchanged, with no frame conversion.

        Two traps, both measured: ``HybridShapeFactory.AddNewPlane`` does not
        exist (the three-point form is ``AddNewPlane3Points``), and everything the
        plane depends on has to be inserted INTO THE BODY. A plane in a geometrical
        set still lets the sketch be drawn, but the pad built on it cannot be
        filleted afterwards (measured 2026-10-26), and on B32 SP6 the pad itself
        creates and then fails to update - so the points go into the body too.
        """
        origin = plane.get("origin")
        first = plane.get("u")
        second = plane.get("v")
        for label, value in (("origin", origin), ("u", first), ("v", second)):
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ArgumentRejected(
                    f"plane of type 'frame' needs '{label}' as [x, y, z], got {value!r}."
                )
        o = [float(v) for v in origin]
        u = [float(v) for v in first]
        v = [float(v) for v in second]
        if max(abs(c) for c in u) < 1e-9 or max(abs(c) for c in v) < 1e-9:
            raise ArgumentRejected("'u' and 'v' must be direction vectors, not zero.")
        cross = [u[1] * v[2] - u[2] * v[1],
                 u[2] * v[0] - u[0] * v[2],
                 u[0] * v[1] - u[1] * v[0]]
        if max(abs(c) for c in cross) < 1e-9:
            raise ArgumentRejected("'u' and 'v' are parallel, so they span no plane.")

        def unit(vector: list[float], length: float = 10.0) -> list[float]:
            norm = sum(component * component for component in vector) ** 0.5
            return [component / norm * length for component in vector]

        # The three points are O, O + 10*u-hat and O + 10*v-hat. Ten millimetres
        # rather than one: a plane built on a 1 mm baseline is numerically the
        # same plane, but the sketch frame derived from it is less stable.
        along_u, along_v = unit(u), unit(v)
        corners = [
            o,
            [o[i] + along_u[i] for i in range(3)],
            [o[i] + along_v[i] for i in range(3)],
        ]
        factory = part.HybridShapeFactory
        # Points, plane and sketch all live in the BODY. A geometrical set looks
        # tidier and is what 0.3.20 did, but it poisons everything built on the
        # sketch: measured on B30 2026-10-26, a pad on a frame sketch with its
        # points in a set built 400 mm3 and then REFUSED a R1 fillet on its own
        # edge ("AddNewSolidEdgeFilletWithConstantRadius failed"), while the same
        # pad with points and plane inserted into the body took the fillet
        # ([applied Edge.1@R1]). One tree means one update order, and the B32 SP6
        # report of a frame pad that creates and never updates is the same fault
        # one step earlier.
        part.InWorkObject = body
        features = []
        points = []
        for coords in corners:
            point = factory.AddNewPointCoord(*coords)
            body.InsertHybridShape(point)
            part.UpdateObject(point)
            features.append(point)
            points.append(part.CreateReferenceFromObject(point))
        plane_feature = factory.AddNewPlane3Points(points[0], points[1], points[2])
        # A name of its own, not the same string for every frame in the body. On
        # B30, P04 of the 2026-11-06 build held FOUR features called
        # 'Datum_frame': the name is the only handle a caller has, and
        # Collection.Item(name) cannot tell four identical names apart.
        plane_name = self._free_feature_name(body, "Datum_frame")
        plane_feature.Name = plane_name
        body.InsertHybridShape(plane_feature)
        part.UpdateObject(plane_feature)
        features.append(plane_feature)
        # Hide the scaffolding. A datum plane and its three points are drawn as a
        # white diamond and three crosses ON TOP of the solid, and a finished
        # part's screenshot then reads as if it had geometry defects. The
        # 2026-11-07 report could not get rid of them at all: kind='construction'
        # /'sketch'/'datum_plane' returned success and left the picture
        # byte-identical, because that walk covers sketches and the three origin
        # planes and this plane lives in the body's HybridShapes; hiding by name
        # answered ARGUMENT_REJECTED for '平面.1' (its name, on a Chinese build,
        # is the one this server set - and there were four of them). So the
        # features are hidden where they are created, and the reply names them so
        # catia_set_visibility can bring one back.
        hidden = self._hide_datum(part, features)
        # The four objects go to _create_sketch, which knows the sketch's name
        # and can therefore give them a name that SAYS WHOSE THEY ARE. Nothing
        # else can: measured on B30 2026-11-18 (probe v0454), the sketch has no
        # Plane / Support property, and the plane answers no FirstPoint /
        # SecondPoint / ThirdPoint - so "which datum belongs to this sketch"
        # cannot be asked afterwards. A name can be read afterwards, and it
        # survives a save and reopen.
        self._last_frame_scaffold = {"plane": plane_feature,
                                     "plane_name": plane_name,
                                     "points": list(features[:-1])}
        # THEY OUTLIVE THE SKETCH, and the reply used to leave that out: the
        # 2026-11-12 report deleted 草图.6 and found the plane and its three
        # points still in the tree, with nothing said about what delete_feature
        # does to them. Hidden is not absent, and a frame is a tree element, not
        # an internal datum - so say so where the caller reads it.
        note = (f"; its datum plane '{plane_name}' and the 3 construction points "
                "behind it are hidden (show one again with "
                f"catia_set_visibility(name='{plane_name}', show=true))"
                if hidden else
                "; its datum plane and the 3 construction points behind it stayed "
                "VISIBLE - this build refused the visibility call, so hide them "
                f"with the CATIA UI (catia_set_visibility(name='{plane_name}') "
                "may work once the part has been saved and reopened)")
        # THE NAME ABOVE IS PROVISIONAL: _create_sketch renames these four to
        # '<sketch>_FRAME*' once the sketch exists, and rewrites this sentence
        # with that name - the frame is built before the sketch, so the sketch's
        # name cannot be known here yet.
        note += (". They are tree elements, not an internal datum: deleting this "
                 "sketch does NOT take them with it, so "
                 f"'{plane_name}' and its "
                 "three points stay until you delete them by name - either pass "
                 "cleanup_frame_datum=true to catia_delete_feature with this "
                 "sketch, or delete them with names=['"
                 f"{plane_name}', ...]).")
        return part.CreateReferenceFromObject(plane_feature), note

    @staticmethod
    def _free_feature_name(body: Any, base: str) -> str:
        """``base``, or the first free ``base.N``, inside one body."""
        taken: set[str] = set()
        for collection in ("Shapes", "Sketches", "HybridShapes"):
            try:
                items = getattr(body, collection)
            except Exception:     # noqa: BLE001 - a body without that collection
                continue
            for index in range(1, int(getattr(items, "Count", 0)) + 1):
                try:
                    taken.add(str(items.Item(index).Name).casefold())
                except Exception:  # noqa: BLE001 - one unreadable member
                    continue
        if base.casefold() not in taken:
            return base
        suffix = 2
        while f"{base}.{suffix}".casefold() in taken:
            suffix += 1
        return f"{base}.{suffix}"

    def _hide_datum(self, part: Any, features: list[Any]) -> bool:
        """Hide datum features in the part's own document; True when it took.

        ``SetShow`` is 0 = show / 1 = hide on B30 (2 is accepted and does
        nothing, which is how a set of GSD surfaces once stayed on screen while
        the tool reported hiding them). The selection is the DOCUMENT's, so this
        works whoever is in front.
        """
        try:
            selection = self.conn.active_document.Selection
        except Exception:  # noqa: BLE001 - no selection, nothing to hide with
            return False
        done = 0
        try:
            for feature in features:
                try:
                    selection.Clear()
                    selection.Add(feature)
                    selection.VisProperties.SetShow(1)
                    done += 1
                except Exception:  # noqa: BLE001 - one feature, not the rest
                    continue
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - a selection left behind
                pass
        self.conn.refresh_display()
        return done > 0

    @staticmethod
    def _describe_frame(plane: dict[str, Any]) -> str:
        o = ", ".join(f"{float(value):g}" for value in plane["origin"])
        return (f"datum plane through ({o}) with H = your u, V = your v, "
                "normal = u x v - sketch (u, v) coordinates are the numbers you "
                "gave, unchanged")

    def _describe_plane(self, plane_key: str, offset: float | None) -> str:
        where = self._PLANE_LABELS.get(plane_key, plane_key)
        if offset is not None and abs(offset) > 1e-9:
            where += f" offset {offset:g} mm"
        return where

    @staticmethod
    def _named_element(part: Any, name: str) -> Any:
        """The part-tree element called ``name``, or None.

        ``FindObjectByName`` reaches into the geometrical sets, which is why the
        same call is used for name collisions in gsd.py: a name it could not see
        would never report as taken.
        """
        try:
            found = part.FindObjectByName(name)
        except Exception:  # noqa: BLE001 - no such name, or the call is unsupported
            return None
        return found

    @staticmethod
    def _element_type_name(element: Any) -> str | None:
        """The automation type behind a tree node, or None if it will not say."""
        try:
            info = element._oleobj_.GetTypeInfo()
            return str(info.GetDocumentation(-1)[0])
        except Exception:  # noqa: BLE001 - not every node exposes type information
            return None

    def _datum_plane_names(self, part: Any) -> list[str]:
        """Names of the datum planes in this part, for an error message.

        A caller who passed a name needs to see what names exist - "Unknown
        plane" alone sends him looking for a spelling mistake that is not there.
        """
        found: list[str] = []

        def collect(container: Any) -> None:
            """Every hybrid shape in one collection whose type is a plane."""
            try:
                count = container.Count
            except Exception:  # noqa: BLE001
                return
            for index in range(1, count + 1):
                try:
                    node = container.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                name = str(getattr(node, "Name", ""))
                kind = self._element_type_name(node) or ""
                if "Plane" in kind and name:
                    found.append(name)

        def walk(geosets: Any, depth: int) -> None:
            if depth > 4:
                return
            try:
                count = geosets.Count
            except Exception:  # noqa: BLE001
                return
            for index in range(1, count + 1):
                try:
                    geoset = geosets.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                # A datum plane is a HybridShape INSIDE the set, not a child set:
                # walking HybridBodies alone found nothing and the message said
                # "Datum planes here: none" for a part that held two of them.
                try:
                    collect(geoset.HybridShapes)
                except Exception:  # noqa: BLE001 - a set with no shapes
                    pass
                try:
                    walk(geoset.HybridBodies, depth + 1)
                except Exception:  # noqa: BLE001 - not a nested set
                    pass

        try:
            walk(part.HybridBodies, 1)
        except Exception:  # noqa: BLE001 - a part with no geosets
            return []
        return found

    def _resolve_support(self, part: Any, body: Any, plane: Any,
                         offset: float | None) -> tuple[Any, str]:
        """Turn the `plane` argument into (reference, human description).

        Two shapes are accepted, because two different needs show up in a
        spec: 'on the z=530 face' is really an offset from xy (robust, and the
        sketch survives a rebuild), while a face that is not parallel to a
        main plane can only be reached through the solid's own topology.
        """
        if isinstance(plane, str):
            from catia_mcp.topo_search import is_face_fingerprint

            if is_face_fingerprint(plane):
                return self._resolve_face_support(part, body, plane.strip())
            key = plane.lower()
            if key in PLANE_MAP:
                return (
                    self._reference_plane(part, body, key, offset),
                    self._describe_plane(key, offset),
                )
            # A datum plane (or any planar element) by NAME. 0.3.82's
            # catia_sketch_copy advertised "or the name of a datum plane" and
            # refused every one of them - so the two tools added that day could
            # not be chained: plane_normal_to_curve built a plane, and
            # sketch_copy answered "Unknown plane", which reads as a typo
            # (reported 2026-11-09, P1). The lookup is the same one every other
            # tool uses for an element name.
            element = self._named_element(part, plane)
            if element is not None:
                type_name = self._element_type_name(element) or ""
                if "Plane" not in type_name:
                    raise ArgumentRejected(
                        f"'{plane}' is a {type_name or 'element'} in this part, not "
                        "a plane, so a sketch cannot be supported by it. Pass a "
                        "datum plane, or a frame {type:'frame', origin:[..], "
                        "u:[..], v:[..]}.",
                        code="SUPPORT_NOT_PLANAR", stage="validate",
                    )
                return (part.CreateReferenceFromObject(element),
                        f"the datum plane '{plane}'")
            planes = self._datum_plane_names(part)
            raise ArgumentRejected(
                f"Unknown plane '{plane}': not 'xy'/'yz'/'zx', and no datum plane "
                f"with that name is in this part. Datum planes here: "
                f"{planes or 'none'} - build one with catia_gsd_plane_offset, "
                "catia_gsd_plane_normal_to_curve or catia_gsd_plane_3points, then "
                "pass its name.",
                code="PLANE_NOT_FOUND", stage="validate",
            )

        if not isinstance(plane, dict):
            raise ArgumentRejected(
                "plane must be 'xy'/'yz'/'zx' or an object with a 'type' of "
                f"'offset' or 'face', got {type(plane).__name__}."
            )

        kind = str(plane.get("type", "")).strip().lower()

        if kind == "frame":
            reference, datum_note = self._frame_plane(part, body, plane)
            return reference, self._describe_frame(plane) + datum_note

        if kind == "face":
            fp_sel = plane.get("fingerprint") or plane.get("selector")
            if fp_sel is not None:
                return self._resolve_face_support(part, body, fp_sel)
            index = plane.get("index")
            if isinstance(index, bool) or not isinstance(index, int):
                raise ArgumentRejected(
                    "plane of type 'face' needs an integer 'index' - a 1-based "
                    "Face.N from catia_list_faces. The face order is CATIA's "
                    "own, so read the list before choosing."
                )
            found = topology_reference(
                self.conn, body, "Face", index,
                hint="Call catia_list_faces on this body and pick one of its indices.",
            )
            # Coordinates drawn on a face are in that face's own frame, and the
            # frame cannot be read back through automation (measuring the
            # 2D axis origin fails). Say so, because a wrong guess does not
            # error - the pocket simply removes nothing.
            return found.reference, (
                f"Face.{index} of the solid (sketch coordinates are in that "
                "face's own frame, not global - prefer the offset form when the "
                "face is parallel to a datum plane)"
            )

        if kind == "offset":
            base = str(plane.get("base", "xy")).strip().lower()
            if base not in PLANE_MAP:
                raise ArgumentRejected(
                    f"Unknown offset base '{plane.get('base')}'. Use 'xy', 'yz', or 'zx'."
                )
            distance = plane.get("distance", plane.get("offset", 0))
            if isinstance(distance, bool) or not isinstance(distance, (int, float)):
                raise ArgumentRejected(
                    "plane of type 'offset' needs a numeric 'distance' in mm "
                    f"(it may be negative), got {distance!r}."
                )
            distance = float(distance)
            return (
                self._reference_plane(part, body, base, distance),
                self._describe_plane(base, distance),
            )

        raise ArgumentRejected(
            f"Unknown plane type {plane.get('type')!r}. Use 'offset', 'face', or "
            "pass plane='xy' | 'yz' | 'zx'."
        )

    def rebuild_lost_sketch(self, part: Any, body: Any,
                            sketch_name: str | None) -> tuple[str | None, str]:
        """Re-create a sketch from the record made when it was drawn.

        A failed pad/pocket/hole rolls back, and whether CATIA takes the input
        sketch with it depends on the document's history: three failures of
        *identical* geometry in one acceptance run left the sketch in place twice
        and deleted it once (reported 2026-10-27). Disclosing that is not enough -
        the same error code then has two different recoveries, and a retry with
        the same name answers ``SKETCH_NOT_FOUND`` instead of ``NO_MATERIAL``. So
        the sketch is redrawn here from its recorded placement and drawing calls,
        the old name is aliased onto the new one, and a retry behaves exactly as
        it does in the case where the sketch survived.

        Returns ``(new name, "")`` or ``(None, why not)``. Nothing is guessed: a
        sketch whose support is not a datum plane, or which held an element this
        server cannot redraw from numbers alone, is left to the caller with the
        coordinates in the message.

        Since 0.3.193 an ARC is redrawn too. The record has held cx / cy /
        radius / start_rad / sweep_rad since 0.3.156, which is exactly what
        ``CreateCircle(cx, cy, r, start, end)`` takes - so the old "an arc,
        whose start angle is not in the record" reason was false, and the
        2026-12-13 report paid for it by redrawing a 9-segment outline by hand
        (P1-3).
        """
        name = str(sketch_name or "")
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        if not name:
            return None, "which sketch was lost could not be read back"
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        placement = record.get("placement")
        if not elements:
            return None, ("this session holds no drawing record for it - a sketch "
                          "that came from a reopened file has none")
        if not placement:
            return None, ("it was drawn on a support that is not a datum plane, and "
                          "whose frame this server cannot reproduce")
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "spline":
                # Replayable only from 0.3.81 on, when the record started keeping
                # the control points. An older record says how many points the
                # spline had and nothing about where they were, and guessing a
                # profile is worse than saying it cannot be done.
                if len(element.get("pts") or []) < 2:
                    return None, ("it held a spline whose record kept the point "
                                  "COUNT but not the coordinates (records written "
                                  "before 0.3.81), so there is nothing to redraw it "
                                  "from")
                continue
            if kind not in ("line", "rectangle", "circle", "point", "arc"):
                return None, (f"it held a {kind}, which cannot be redrawn from a "
                              "record")
        try:
            if str(placement.get("base")) == "frame":
                # The record stores the frame as ``base: "frame"`` (the form the
                # GSD side replays), while _resolve_support reads ``type``. It
                # used to be forwarded as-is, so re-creating a frame sketch
                # answered "Unknown plane type None" about a sketch whose
                # creation had just been accepted - the recovery path refusing a
                # plane type the creating path documents (reported 2026-11-07,
                # P5, on a 109-step run where the side section was a frame).
                support_ref = self._resolve_support(part, body, {
                    "type": "frame",
                    "origin": placement.get("origin"),
                    "u": placement.get("u"),
                    "v": placement.get("v"),
                }, None)[0]
            else:
                support_ref = self._resolve_support(
                    part, body, placement["base"], placement.get("distance"))[0]
        except Exception as exc:  # noqa: BLE001 - nothing was changed
            return None, f"its plane could not be re-created: {str(exc)[:90]}"
        sketch = None
        try:
            sketch = body.Sketches.Add(support_ref)
            factory = sketch.OpenEdition()
            for element in elements:
                self._replay_element(factory, element)
            sketch.CloseEdition()
            # Update the SKETCH, not the whole part (0.3.93). This runs on a part
            # that has just failed a feature - the reason the sketch is missing -
            # so `part.Update()` can still fail on whatever else is wrong, and it
            # did: the 2026-11-10 reply said "it could NOT be re-created ...
            # 方法 Update 失败" about a sketch whose drawing calls had all worked.
            # The rebuild is worth keeping even when the tree is still broken; the
            # sketch's own update is the one that says whether IT is sound.
            try:
                part.UpdateObject(sketch)
            except Exception:  # noqa: BLE001 - the part may be in error elsewhere
                # Nothing to lose by asking for the whole update: if it succeeds
                # the sketch is updated as well, and if it fails the caller learns
                # that from the feature that broke, not from this rebuild.
                try:
                    part.Update()
                except Exception:  # noqa: BLE001 - reported by the caller
                    pass
        except Exception as exc:  # noqa: BLE001
            try:
                if sketch is not None:
                    sketch.CloseEdition()
            except Exception:  # noqa: BLE001
                pass
            return None, f"redrawing it failed: {str(exc).splitlines()[0][:90]}"
        new_name = str(sketch.Name)
        # Keep the record under the new name too, so a second rollback on the
        # rebuilt sketch can rebuild it again instead of running out of record.
        fresh = self._outline_record(self._sketch_key(new_name))
        if fresh is not None:
            fresh["placement"] = placement
            fresh["elements"] = [dict(element) for element in elements]
        # `_drawn` is a SECOND store, and it is the one catia_sketch_get_geometry
        # reads for drawn_this_session. It was not migrated, so after a rebuild
        # the record stayed under the dead name: the read tool found nothing, the
        # loft's per-section point count (which can only come from this record -
        # CATIA cannot read a spline's points back) silently stopped comparing,
        # and the 0.3.77 safeguard was off exactly on the sections that had been
        # through a rollback (reported 2026-11-08, M6).
        self._drawn[self._sketch_key(new_name)] = [dict(element)
                                                   for element in elements]
        # One writer, one rule: every name that pointed at the sketch CATIA just
        # deleted is re-pointed at the rebuild, so a caller that still holds
        # 草图.2 keeps resolving however many rebuilds happen (reported 2026-10-27:
        # the mapping only held one hop, so the third retry answered
        # SKETCH_NOT_FOUND while the sketch was in the tree as 草图.4).
        linker = getattr(self.conn, "note_sketch_alias", None)
        if linker is not None:
            try:
                linker(name, new_name, document=document)
            except Exception:  # noqa: BLE001 - the mapping is a convenience
                pass
        else:
            aliases = getattr(self.conn, "sketch_aliases", None)
            if aliases is None:
                aliases = {}
                try:
                    self.conn.sketch_aliases = aliases
                except Exception:  # noqa: BLE001
                    aliases = None
            if aliases is not None:
                aliases[f"{document}::{name}"] = new_name
        try:
            self.conn.last_sketch = sketch
        except Exception:  # noqa: BLE001
            pass
        return new_name, ""

    @staticmethod
    def _replay_element(factory: Any, element: dict[str, Any]) -> None:
        """Redraw one recorded element. Only the kinds the record is exact for."""
        kind = str(element.get("kind"))
        if kind == "line":
            factory.CreateLine(element["x1"], element["y1"],
                               element["x2"], element["y2"])
        elif kind == "rectangle":
            x1, y1 = element["x1"], element["y1"]
            x2, y2 = element["x2"], element["y2"]
            for ax, ay, bx, by in ((x1, y1, x2, y1), (x2, y1, x2, y2),
                                   (x2, y2, x1, y2), (x1, y2, x1, y1)):
                factory.CreateLine(ax, ay, bx, by)
        elif kind == "circle":
            factory.CreateClosedCircle(element["cx"], element["cy"],
                                       element["radius"])
        elif kind == "arc":
            # ARC IS REPLAYABLE AND WAS NOT (2026-12-13 report, P1-3). The
            # record has carried cx / cy / radius / start_rad / sweep_rad since
            # 0.3.156, and an arc is drawn by exactly the same call _draw_arc
            # makes: CreateCircle with start and end left open. Leaving it out
            # meant a lost sketch whose only curved element was an arc answered
            # "it held a arc, which cannot be redrawn from a record" and quoted
            # the centre and radius it had just declined to use - the report's
            # 9-segment outline had to be redrawn by hand.
            start = float(element["start_rad"])
            sweep = float(element.get("sweep_rad") or 0.0)
            if sweep == 0.0:
                raise PreconditionRejected(
                    "the record holds no sweep for this arc, so it cannot be "
                    "redrawn")
            factory.CreateCircle(element["cx"], element["cy"], element["radius"],
                                 start, start + sweep)
        elif kind == "point":
            point = factory.CreatePoint(element["x"], element["y"])
            try:
                point.Construction = bool(element.get("construction", False))
            except Exception:  # noqa: BLE001 - construction is the default
                pass
        elif kind == "spline":
            control = [[float(x), float(y)] for x, y in element.get("pts") or []]
            if len(control) < 2:
                raise PreconditionRejected(
                    "the record holds no control points for this spline, so it "
                    "cannot be redrawn")
            # Same closure rule as the drawing call: repeating the first point
            # keeps it ONE curve. Appending a line back to the start makes two
            # entities, and a loft section has to be a single curve.
            if element.get("closed") and len(control) >= 3:
                control.append(list(control[0]))
            points = [factory.CreatePoint(x, y) for x, y in control]
            factory.CreateSpline(points)

    @staticmethod
    def _shift_element(element: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
        """A copy of a recorded element moved by (dx, dy) in the sketch plane."""
        moved = dict(element)
        if dx == 0 and dy == 0:
            return moved
        kind = str(moved.get("kind"))
        if kind in ("line", "rectangle"):
            moved["x1"] = float(moved["x1"]) + dx
            moved["y1"] = float(moved["y1"]) + dy
            moved["x2"] = float(moved["x2"]) + dx
            moved["y2"] = float(moved["y2"]) + dy
        elif kind == "circle":
            moved["cx"] = float(moved["cx"]) + dx
            moved["cy"] = float(moved["cy"]) + dy
        elif kind == "arc":
            moved["cx"] = float(moved["cx"]) + dx
            moved["cy"] = float(moved["cy"]) + dy
        elif kind == "point":
            moved["x"] = float(moved["x"]) + dx
            moved["y"] = float(moved["y"]) + dy
        elif kind == "spline":
            moved["pts"] = [[float(x) + dx, float(y) + dy]
                            for x, y in moved.get("pts") or []]
        return moved

    def _copy_sketch(self, args: dict[str, Any]) -> str:
        """Replay one sketch's recorded geometry into a new sketch on a plane.

        The tutorial step this exists for is "copy the profile, paste it on the
        next plane, 72 degrees round". The coordinates have to come from the
        RECORD: a Point2D exposes no readable X/Y on this build, so the sketch
        cannot be interrogated, only replayed. That is also why the limits are
        stated in the reply instead of being discovered later - a reopened sketch
        has no record, and a constraint that moved a point is not reproduced.
        """
        self.conn.ensure_connected()
        source = str(args["source"])
        plane = args["plane"]
        raw_offset = args.get("offset") or [0, 0]
        dx, dy = float(raw_offset[0]), float(raw_offset[1])

        elements = self._drawn.get(self._sketch_key(source))
        if not elements:
            recorded = sorted({key.split("::", 1)[-1] for key in self._drawn
                               if self._drawn.get(key)})
            raise ArgumentRejected(
                f"No drawn geometry is recorded for '{source}', so there is nothing "
                "to replay. The record only covers sketches drawn by these tools in "
                "THIS session: a sketch reopened from disk cannot be read back (a "
                "Point2D has no readable coordinates on this build), and copying it "
                "would mean inventing the geometry. "
                f"Sketches with a record now: {recorded or 'none'}.",
                code="SKETCH_NOT_RECORDED", stage="validate",
            )

        # A sketch still open for editing has to be closed first: creating the
        # copy opens a new edition, and two simultaneous OpenEdition sessions in
        # one body are not something this server tracks (the second would take
        # over _active_sketch and the first would be left open).
        source_note = ""
        active = getattr(self, "_active_sketch", None)
        if active is not None:
            try:
                if str(active.Name) == source:
                    self._close_sketch()
                    source_note = (" (the source was open for editing and was "
                                   "closed first)")
            except Exception:  # noqa: BLE001 - the copy is still worth trying
                source_note = ""

        # WHERE THE COPY LANDS (0.3.94). _create_sketch builds in the ACTIVE body,
        # so copying a profile meant for another solid put it back in the one you
        # were already in - the "label on its own body" case needed a
        # catia_set_active_body detour whose side effect (which body is active
        # afterwards) the caller then had to track. Here the body is named up
        # front and read back after the fact.
        body_note = ""
        wanted_body = args.get("target_body")
        if wanted_body:
            part = self.conn.get_active_part()
            body = self._named_body(part, str(wanted_body))
            try:
                part.InWorkObject = body
            except Exception:  # noqa: BLE001 - the parent read below is the check
                pass
            self.conn.active_body = body
            body_note = " in body '%s'" % body.Name

        self._create_sketch(plane=plane)
        if wanted_body:
            # ASK THE BODY, NOT THE SKETCH (0.3.95). 0.3.94 read
            # `sketch.Parent.Name` and compared it to the body's - but on B30
            # `Sketch.Parent` is the **Sketches collection**, whose Name is
            # literally "Sketches" (measured 2026-11-10: 草图.1 -> Sketches ->
            # 零件几何体 -> Bodies -> Part -> document), so the comparison could
            # never match and every single call ended with "the copy is in the
            # wrong body" while the copy was exactly where it was asked to go
            # (reported 2/2, with the pad landing in the right body at the right
            # volume). The question is membership - "is it in THIS body" - so it
            # is asked of that body's own collection.
            owner = self._body_holding(self.conn.get_active_part(),
                                       self._active_sketch)
            if owner is not None and owner != str(body.Name):
                body_note = (
                    " in body '%s' - WARNING: the copy is in '%s' instead, so the "
                    "switch did not take; do not pad from it until it is moved"
                    % (body.Name, owner)
                )
        target = str(self._active_sketch.Name)
        rename_note = ""
        wanted = args.get("name")
        if wanted:
            before = target
            try:
                self._active_sketch.Name = str(wanted)
                target = str(self._active_sketch.Name)
                rename_note = self._make_sketch_name_unique(
                    self.conn.get_active_part(), self._active_sketch)
                target = str(self._active_sketch.Name)
                self._rekey_records(before, target)
            except Exception as error:  # noqa: BLE001 - the copy keeps its name
                rename_note = (f" Could not rename it to '{wanted}' "
                               f"({str(error).splitlines()[0][:60]}).")

        factory = self._active_factory
        count = 0
        for element in elements:
            moved = self._shift_element(dict(element), dx, dy)
            self._replay_element(factory, moved)
            # Record it again, so the copy can itself be copied and used as a
            # loft section - a record that stops at the original makes the second
            # copy impossible for no reason.
            self._note_element(**moved)
            count += 1

        closed = self._close_sketch()
        where = f"offset by ({dx:g}, {dy:g}) mm" if (dx or dy) else "unchanged"
        msg = (
            f"Sketch '{target}' created as a copy of '{source}' "
            f"({count} element(s), 2D coordinates {where}) on the new plane"
            f"{body_note}{source_note}{rename_note}. " + str(closed)
            + self._copy_placement_note(target)
            + " The copy holds the coordinates that were PASSED IN, not the ones "
            "CATIA solved to: constraints on the original are not carried over, so "
            "if the source was constrained after drawing, check the copy with "
            "catia_sketch_get_geometry before using it as a loft section."
        )
        return success_result(
            "catia_sketch_copy",
            msg,
            data={"sketch_name": str(target), "source": str(source), "elements": count},
            modified=True,
        )

    def _copy_placement_note(self, target: str) -> str:
        """Where the copy landed in global XYZ, when the frame is known.

        The 2026-11-09 report had to derive this by hand - a copy onto a plane
        rotated by 72 degrees moves a point at radius r by 2*r*sin(36), and the
        measured 7.0534 mm was the only evidence the copy landed on the right
        side. Printing the coordinates is cheaper than that derivation, and the
        reply says which frame they came from, because a reconstructed frame is
        a claim that has to be checked (the GSD side does that with a probe
        point when it hands coordinates over).
        """
        outlines = getattr(self.conn, "sketch_outlines", None)
        if not isinstance(outlines, dict):
            return ""
        record = outlines.get(self._sketch_key(target)) or {}
        placement = record.get("placement")
        if not isinstance(placement, dict):
            return (" Its 2D coordinates cannot be turned into global XYZ here "
                    "(no frame for that plane), so check the placement by "
                    "measuring the copy against the original.")
        points: list[list[float]] = []
        for element in record.get("elements") or []:
            for x, y in self._element_points(dict(element))[:2]:
                world = point_world(placement, x, y)
                if world:
                    points.append(world)
            if len(points) >= 3:
                break
        if not points:
            return ""
        listed = "; ".join(
            "(%g, %g, %g)" % tuple(round(c, 4) for c in point) for point in points)
        derived = placement.get("derived")
        if derived:
            return (f" Where it landed, computed from {derived}: {listed} mm. "
                    "That frame is reconstructed from the plane's construction, "
                    "not read back (this build cannot read a sketch frame), so "
                    "check it with catia_measure_distance against the original "
                    "before relying on it.")
        return f" Key points in global XYZ: {listed} mm."

    def _create_sketch(self, plane: Any = "xy", offset: float | None = None,
                       name: str | None = None) -> str:
        # Checked before the session is opened: a name that is already in use has
        # to be a refusal, not a silent 草图.1#2 - a plan written against a name
        # the caller chose is exactly what this parameter exists for.
        wanted = None
        if name is not None:
            wanted = str(name).strip()
            if not wanted:
                raise ArgumentRejected(
                    "name was given but is empty. Pass the sketch name you want, "
                    "or leave it out to let CATIA number it. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        # Built by _resolve_support (below) when the support is a frame. Cleared
        # here so a sketch on 'xy' after a frame sketch does not inherit the
        # previous sketch's scaffolding names.
        self._last_frame_scaffold = None
        ref, where = self._resolve_support(part, body, plane, offset)

        # Create the sketch on the plane
        sketches = body.Sketches
        sketch = sketches.Add(ref)
        request_note = ""
        if wanted is not None:
            taken = self._all_sketch_names(part)
            # A hit means somebody else already holds it: this sketch has just
            # arrived under CATIA's own number.
            if any(existing == wanted for existing in taken):
                # The empty sketch goes. 0.3.135 left it and said "Nothing was
                # kept" - and the next list_features showed 'TopSection_new' in
                # the tree (2026-11-15 report N4), which is a rollback contract
                # regressing on the one path that exists to keep the model clean.
                removed = self._discard_sketch(sketch)
                leftover = "" if removed else (
                    " The sketch just created could NOT be deleted and is still "
                    f"in the tree as '{getattr(sketch, 'Name', '?')}' - remove it "
                    "with catia_delete_feature.")
                raise ArgumentRejected(
                    f"This part already holds a sketch named '{wanted}' - every "
                    "by-name tool (loft sections, pad, delete_feature, "
                    "sketch_edit) would reach one of the two at random, which is "
                    "the bug that made new sketches rename themselves. "
                    + ("The empty sketch this call had just created was DELETED "
                       "again, so the part is unchanged."
                       if removed else "Nothing was drawn, but the model is NOT "
                                       "unchanged:")
                    + leftover
                    + " Pick another `name`, or read the ones in use with "
                      "catia_list_features (its 'sketches' array).",
                    code="SKETCH_NAME_TAKEN", stage="execute",
                    modified=not removed,
                    data={"name": wanted, "sketches": taken[:40],
                          "removed": removed})
            try:
                sketch.Name = wanted
                part.UpdateObject(sketch)
                request_note = f" Named '{wanted}' as asked."
            except Exception as error:  # noqa: BLE001 - reported, not hidden
                request_note = (f" WARNING: the name '{wanted}' could not be "
                                f"applied ({str(error).splitlines()[0][:80]}); the "
                                f"sketch is called '{sketch.Name}'.")
        rename_note = self._make_sketch_name_unique(part, sketch)

        # Open the sketch for editing
        self._active_sketch = sketch
        self._sketch_part = part
        self._active_factory = sketch.OpenEdition()
        # Where this sketch sits, so GSD can place its outline in 3D later.
        # Keyed by document too, and reset here: a record that is not cleared
        # would carry the previous sketch's elements into this one's echo.
        key = self._sketch_key(str(sketch.Name))
        self._drawn[key] = []
        try:
            self._last_geom_count = int(sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001 - spans are then simply unknown
            self._last_geom_count = None
        placement = self._placement_of(plane, offset)
        if placement is None:
            placement = self._angled_placement(plane)
        # Kept on the instance as well as in the outline record: a caller that
        # draws a sketch and then wants to turn its 2D points into world XYZ
        # (the deviation probes do) needs the frame of the sketch it just made,
        # and reading it back out of the record means knowing the record's key.
        self._last_placement = placement
        record = self._outline_record(key)
        if record is not None:
            record["placement"] = placement
            record["elements"] = []
        # Remember it by identity: body.Sketches is ordered by tree position,
        # not by creation, so a later feature cannot find "the sketch I just
        # made" by index. Recording it here is what makes pad/pocket/shallow
        # features land on the intended profile in a multi-sketch part.
        self.conn.last_sketch = sketch
        # The sketch is now in edit mode, and CATIA will not delete an open
        # sketch (0.3.113). Recorded on the CONNECTION because the delete lives
        # in another tool class.
        self.conn.open_sketch = str(sketch.Name)
        self._profile_ends = []
        # How many CLOSED curves were drawn (a circle, or a spline closed on
        # itself). They have no free end, so they contribute nothing to the
        # pairing - which is why a sketch holding only one circle answered
        # closed:null ("nothing recorded") instead of "closed". Reported
        # 2026-11-08, P1-1, as the same "the pairing does not see this kind of
        # element" problem.
        self._profile_closed_curves = 0
        # The frame's datum plane and its 3 points now take the sketch's name, so
        # a later delete can find them by name alone (see _rename_frame_scaffold).
        if getattr(self, "_last_frame_scaffold", None):
            provisional = str(self._last_frame_scaffold.get("plane_name") or "")
            final = self._rename_frame_scaffold(sketch)
            if provisional and provisional != final:
                where = where.replace(provisional, final)

        msg = (f"Sketch '{sketch.Name}' created on {where}. "
               f"{self._axis_note(plane, placement)}."
               + self._origin_note(placement)
               + " Ready for geometry."
               + request_note + rename_note)
        return success_result(
            "catia_create_sketch",
            msg,
            data={"sketch_name": str(sketch.Name), "plane": str(plane)},
            modified=True,
        )

    def _resolve_face_support(self, part: Any, body: Any, selector: Any) -> tuple[Any, str]:
        """Resolve a face fingerprint/selector to a planar Face reference."""
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        res = pd._resolve_face({"selector": selector, "body_name": getattr(body, "Name", None)})
        if not isinstance(res, dict) or not res.get("ok"):
            msg = res.get("message", f"Could not resolve face {selector!r}.") if isinstance(res, dict) else str(res)
            code = res.get("code", "SELECTOR_NO_MATCH") if isinstance(res, dict) else "SELECTOR_NO_MATCH"
            raise ArgumentRejected(msg, code=code, stage="validate", modified=False)
        data = res["data"]
        face_info = data.get("face") or {}
        if face_info.get("kind") != "planar" and not face_info.get("normal"):
            raise ArgumentRejected(
                f"Resolved face {data.get('resolved')} is {face_info.get('kind', 'non-planar')}, "
                "not planar, so a sketch cannot be supported by it.",
                code="SUPPORT_NOT_PLANAR", stage="validate", modified=False,
            )
        idx = int(data["index"])
        found = topology_reference(
            self.conn, body, "Face", idx,
            hint="Call catia_list_faces to refresh current face fingerprints.",
        )
        return found.reference, (
            f"Face.{idx} ({data.get('fingerprint')}) of the solid "
            "(resolved by fingerprint; sketch coordinates are in that face's own frame)"
        )

    def _rename_frame_scaffold(self, sketch: Any) -> str:
        """Name a frame's datum plane and its three points after the sketch.

        WHY A NAME AND NOT A LOOKUP (measured on B30 2026-11-18, probe v0454):
        the ownership cannot be asked afterwards. ``Sketch.Plane`` and
        ``Sketch.Support`` do not exist ('Add.Plane'), ``AbsoluteAxis`` answers
        no GetAxisData / Origin, and the plane built by ``AddNewPlane3Points``
        has no FirstPoint / SecondPoint / ThirdPoint ('Item.FirstPoint'). The
        three points come out of ``AddNewPointCoord`` unnamed, as 点.1..点.3.
        So every frame sketch used to leave four anonymous tree elements that
        nothing could tie back to it - which is why the 2026-11-17 report's 20+
        frame sketches accumulated and could not be cleaned in a batch.

        A name survives a save and reopen, and it is what the delete path reads
        (``catia_delete_feature(..., cleanup_frame_datum=true)``). The name is
        read back after writing it: the value in the reply is the one CATIA
        kept, not the one we asked for.
        """
        scaffold = getattr(self, "_last_frame_scaffold", None)
        if not scaffold:
            return "Datum_frame"
        part = getattr(self, "_sketch_part", None)
        try:
            body = self.conn.get_active_part_body()
        except Exception:  # noqa: BLE001 - no body, keep the names CATIA gave
            return str(getattr(scaffold["plane"], "Name", "Datum_frame") or
                       "Datum_frame")
        base = f"{sketch.Name}_FRAME"
        plane = scaffold["plane"]
        try:
            plane.Name = self._free_feature_name(body, base)
            part.UpdateObject(plane)
        except Exception:  # noqa: BLE001 - the reply reports the name in use
            pass
        final = str(getattr(plane, "Name", base) or base)
        for index, point in enumerate(scaffold["points"]):
            suffix = "OUV"[index] if index < 3 else str(index + 1)
            try:
                point.Name = self._free_feature_name(body, f"{final}.{suffix}")
                part.UpdateObject(point)
            except Exception:  # noqa: BLE001 - one name, not the sketch
                continue
        self._last_frame_scaffold = None
        return final

    def _discard_sketch(self, sketch: Any) -> bool:
        """Delete a sketch this call just created, and say whether it went.

        Used by the name refusal, which must leave the part exactly as it found
        it. Measured on B30 2026-11-15: the selection route deletes an
        unreferenced sketch (and an empty geometrical set), while
        ``Sketches.Remove`` / ``HybridBodies.Remove`` do not exist on this build
        - both answer ``<unknown>.Remove``. So the delete goes through the
        selection, the same route catia_delete_feature takes.
        """
        try:
            selection = self.conn.active_document.Selection
            selection.Clear()
            selection.Add(sketch)
            selection.Delete()
            selection.Clear()
            return True
        except Exception:  # noqa: BLE001 - the caller reports what happened
            return False

    @classmethod
    def _all_sketch_names(cls, part: Any) -> list[str]:
        """Every sketch name in the PART: all bodies, and nested geometrical sets."""
        names: list[str] = []

        def collect(holder: Any, depth: int = 0) -> None:
            if depth > 4:
                return
            for collection in ("Sketches", "HybridSketches"):
                try:
                    items = getattr(holder, collection)
                except Exception:  # noqa: BLE001 - the holder has no such list
                    continue
                for i in range(1, items.Count + 1):
                    try:
                        names.append(str(items.Item(i).Name))
                    except Exception:  # noqa: BLE001 - one item, not the rest
                        continue
            try:
                sets = holder.HybridBodies
            except Exception:  # noqa: BLE001 - no nested sets here
                return
            for i in range(1, sets.Count + 1):
                try:
                    collect(sets.Item(i), depth + 1)
                except Exception:  # noqa: BLE001 - one set, not the rest
                    continue

        try:
            for i in range(1, part.Bodies.Count + 1):
                collect(part.Bodies.Item(i))
            for i in range(1, part.HybridBodies.Count + 1):
                collect(part.HybridBodies.Item(i))
        except Exception:  # noqa: BLE001 - an unreadable tree answers "unknown"
            return names
        return names

    def _body_holding(self, part: Any, sketch: Any) -> str | None:
        """Name of the body whose ``Sketches`` collection holds this sketch.

        NOT ``sketch.Parent.Name``: that is the collection ("Sketches"), one level
        below the body. Membership is the question a caller's "which body did it
        land in" actually asks, so it is asked of each body's own collection -
        identity first, name second, because a part can hold two sketches with the
        same name after a rollback.

        None means "could not tell", which is not "wrong body": an unreadable
        answer must never turn into a warning.
        """
        try:
            wanted = str(sketch.Name)
        except Exception:  # noqa: BLE001
            return None
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        rows: list[tuple[str, Any]] = []
        for i in range(1, int(getattr(bodies, "Count", 0)) + 1):
            try:
                body = bodies.Item(i)
                sketches = body.Sketches
            except Exception:  # noqa: BLE001
                continue
            for j in range(1, int(getattr(sketches, "Count", 0)) + 1):
                try:
                    rows.append((str(body.Name), sketches.Item(j)))
                except Exception:  # noqa: BLE001
                    continue
        # IDENTITY FIRST, ACROSS ALL BODIES. A part can hold two sketches with the
        # same name after a rollback, and a name match taken in body order would
        # answer with whichever came first - the wrong body, confidently.
        for name, entry in rows:
            try:
                if entry == sketch:
                    return name
            except Exception:  # noqa: BLE001
                continue
        for name, entry in rows:
            try:
                if str(entry.Name) == wanted:
                    return name
            except Exception:  # noqa: BLE001
                continue
        return None

    def _named_body(self, part: Any, name: str) -> Any:
        """An existing solid body by name, or a refusal that lists them.

        Part design keeps its own copy of this: the two tool classes do not call
        into each other (a Sketcher that needed PartDesignTools to name a body
        would fail on any connection that built only one of them).
        """
        bodies = part.Bodies
        for i in range(1, int(getattr(bodies, "Count", 0)) + 1):
            candidate = bodies.Item(i)
            if str(candidate.Name) == name:
                return candidate
        try:
            return bodies.Item(name)
        except Exception:  # noqa: BLE001 - the list is the useful part
            names = ", ".join(str(bodies.Item(i).Name)
                              for i in range(1, int(getattr(bodies, "Count", 0)) + 1))
            raise ArgumentRejected(
                f"No body named '{name}', so the copy has nowhere to go. Bodies: "
                f"{names or 'none'}.",
                code="BODY_NOT_FOUND", stage="validate",
            ) from None

    def _make_sketch_name_unique(self, part: Any, sketch: Any) -> str:
        """Rename a new sketch whose name the PART already uses, and say so.

        CATIA numbers a new sketch from its own counter and does not check for a
        conflict: after rollbacks, body switches and document changes one part
        can end up holding two ``草图.1`` and two ``草图.2`` (reported 2026-11-08,
        N2 - six sketches listed as 草图.1 / 草图.3 / 草图.2 / 草图.4 / 草图.1 /
        草图.2). Everything downstream is BY NAME - loft sections, pad's
        ``feature_name``, delete_feature, sketch_edit - so a duplicate silently
        re-points at the other object mid-session, and the drawing record keyed
        by ``document::name`` merges the two profiles, which is why
        ``catia_sketch_get_geometry`` then described a 4-line rectangle as a
        7-point spline.

        The rename is measured to work on B30 (``Sketch.Name`` is settable, and
        CATIA goes on numbering from its own counter, so this check has to run
        every time rather than once).
        """
        try:
            names = self._all_sketch_names(part)
            current = str(sketch.Name)
        except Exception:  # noqa: BLE001 - nothing to rename by
            return ""
        if names.count(current) <= 1:
            return ""
        suffix = 2
        while f"{current}#{suffix}" in names:
            suffix += 1
        renamed = f"{current}#{suffix}"
        try:
            sketch.Name = renamed
            try:
                part.UpdateObject(sketch)
            except Exception:  # noqa: BLE001 - the rename already took
                pass
        except Exception:  # noqa: BLE001 - read-only on some builds
            return (f" WARNING: '{current}' is also the name of another node in "
                    "this part and renaming this one failed - every by-name tool "
                    "may reach either of them, so refer to it by index or rename "
                    "it by hand before building on it")
        return (f" It was renamed to '{renamed}': the part already held a "
                f"'{current}', and every by-name tool would otherwise reach one "
                "of the two at random")

    # What counts as "the same endpoint" and what counts as a gap that will
    # still break a pad. A 3.5 um gap did (reported 2026-10-23), so the second
    # number is deliberately generous.
    _END_TOL = 1e-4
    _NEAR_TOL = 0.05

    def _note_ends(self, *points: tuple[float, float]) -> None:
        self._profile_ends.extend((float(x), float(y)) for x, y in points)

    def _note_element(self, kind: str, **params: Any) -> None:
        """Remember what was drawn, for the profile echo at close time.

        Each entry also carries ``_span``: the indices of the LIVE elements that
        this one draw created. Without it the record cannot follow a delete - and
        it did not (found 2026-11-09 re-probing a report): two lines, delete the
        second, and the record still held both, so ``catia_sketch_copy`` replayed
        a line the sketch no longer had and the copy's outline came out exactly
        twice the source's. That is the shape of the "2 spline(s)" report.
        """
        params.pop("_span", None)          # a replayed entry carries the source's
        try:
            name = str(self._active_sketch.Name)
        except Exception:  # noqa: BLE001 - the record is still useful
            name = "?"
        key = self._sketch_key(name)
        entry = {"kind": kind, **params}
        span = self._live_span()
        if span is not None:
            entry["_span"] = span
        self._drawn.setdefault(key, []).append(entry)
        # Same record on the connection, where catia_gsd_spline can reach it:
        # GSD needs the outline's coordinates to build a 3D spline through a
        # polygon's corners, and the sketch itself cannot hand them back (a
        # Point2D exposes no readable X/Y through automation on this build).
        record = self._outline_record(key)
        if record is not None:
            record["elements"].append(dict(entry))

    def _live_span(self) -> list[int] | None:
        """The live element indices one draw just added, or None if unknown."""
        try:
            count = int(self._active_sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001 - no sketch in hand
            return None
        previous = getattr(self, "_last_geom_count", None)
        self._last_geom_count = count
        if previous is None or count <= previous:
            return None
        return [previous + 1, count]

    def _forget_deleted_element(self, sketch_name: str, index: int) -> str:
        """Keep the drawing record in step with ``catia_sketch_delete_element``.

        Two answers, both honest: an entry that produced exactly one live element
        is dropped (the common case - a line, a circle, a spline) and the rest of
        the record still describes the sketch; anything else (a rectangle is ONE
        entry over four elements) cannot be redrawn faithfully, so the record is
        dropped whole rather than left lying about a sketch it no longer matches.
        """
        key = self._sketch_key(sketch_name)
        drawn = self._drawn.get(key) or []
        if not drawn:
            return ""
        spans = [entry.get("_span") for entry in drawn]
        if all(isinstance(span, list) and len(span) == 2 for span in spans):
            hits = [position for position, span in enumerate(spans)
                    if int(span[0]) <= index <= int(span[1])]
            if len(hits) == 1 and int(spans[hits[0]][1]) == int(spans[hits[0]][0]):
                dropped = drawn.pop(hits[0])
                spans.pop(hits[0])
                for span in spans:
                    if int(span[0]) > index:
                        span[0] = int(span[0]) - 1
                        span[1] = int(span[1]) - 1
                record = self._outline_record(key)
                if record is not None:
                    record["elements"] = [entry for entry
                                          in record.get("elements") or []
                                          if entry.get("_span") != dropped.get("_span")]
                return (f" The drawing record dropped that {dropped.get('kind')} "
                        "too, so a copy of this sketch now reproduces what is left.")
        self._drawn[key] = []
        record = self._outline_record(key)
        if record is not None:
            record["elements"] = []
        return (" The session's drawing record for this sketch no longer matched it "
                f"after removing element {index} (that shape is made of several "
                "elements, and CATIA cannot read the remaining coordinates back), "
                "so the record was dropped: catia_sketch_copy will refuse this "
                "sketch until it is drawn again, and the profile echo will be "
                "empty. The sketch itself is intact.")

    def _rekey_records(self, before: str, after: str) -> None:
        """Carry what was recorded under a sketch's old name to its new one.

        A rename splits one sketch's record in two, because every store here is
        keyed by name: the copy records its placement under the auto name
        ('草图.2'), is renamed a moment later, and then records its elements under
        the chosen name - so the GSD side was told about a sketch whose frame was
        under a different key and refused it ("has no recorded frame here").
        One fact, two records, same shape as the 0.3.82 duplicate-recorder bug.
        """
        if not before or not after or before == after:
            return
        stores = [self._drawn, getattr(self.conn, "sketch_outlines", None)]
        for store in stores:
            if not isinstance(store, dict):
                continue
            old_key, new_key = self._sketch_key(before), self._sketch_key(after)
            if old_key not in store:
                continue
            moved = store.pop(old_key)
            if new_key not in store:
                store[new_key] = moved
                continue
            target = store[new_key]
            if isinstance(target, dict) and isinstance(moved, dict):
                if not target.get("placement") and moved.get("placement"):
                    target["placement"] = moved["placement"]
                if moved.get("elements") and not target.get("elements"):
                    target["elements"] = moved["elements"]
            elif isinstance(target, list) and isinstance(moved, list):
                target.extend(moved)

    def _outline_record(self, key: str) -> dict[str, Any] | None:
        """The shared outline record for one sketch (None with no connection)."""
        outlines = getattr(self.conn, "sketch_outlines", None)
        if outlines is None:
            return None
        record = outlines.setdefault(key, {"placement": None, "elements": []})
        # WHICH FILE THIS RECORD WAS MADE IN (2026-12-04 report, P3-1). The key
        # is document Name + sketch name, and two open documents can share both -
        # the reporter's `build\P03.CATPart` and `build\v174\P03.CATPart` were
        # drawn in the same session, so the record described whichever was drawn
        # last and the reply could not say which. The path cannot fix the lookup
        # (that would move every key in the server), but it lets the reply say
        # which file the coordinates came from.
        if isinstance(record, dict) and "document_path" not in record:
            try:
                record["document_path"] = str(self.conn.active_document.FullName)
            except Exception:  # noqa: BLE001 - unsaved or no session
                pass
        return record

    def _sketch_key(self, name: str) -> str:
        """Document-scoped key for a sketch name.

        Every part names its first sketch '草图.1', so a bare name is not an
        identity: with one key per name, the profile echo of a fresh part listed
        the rectangle drawn in the PREVIOUS part, and the outline record handed
        GSD another document's corners (reported 2026-10-25, reproduced on B30 -
        a new part holding one circle echoed "1 circle(s), 1 rectangle(s)").
        Scoping by the document name fixes both, and a reopened file simply has
        no record instead of somebody else's.
        """
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - record it anyway, under a catch-all
            document = "?"
        return f"{document}::{name}"

    @classmethod
    def _placement_of(cls, plane: Any, offset: float | None) -> dict[str, Any] | None:
        """Where a new sketch sits, in terms GSD can turn into global XYZ.

        Only the datum-plane forms are answered, because only those have a frame
        this server knows: xy is (u, v, offset), yz is (offset, u, v) and zx is
        (v, offset, u) - measured on B30 2026-10-25 by padding a 20 x 6 rectangle
        on each plane and reading the box back. A sketch on a face, or on an
        element that is not a datum plane, gets None and the GSD side refuses
        rather than guessing a frame.
        """
        if isinstance(plane, str) and plane.lower() in cls._AXES:
            return {"base": plane.lower(), "distance": float(offset or 0.0)}
        if isinstance(plane, dict) and str(plane.get("type", "")).lower() == "frame":
            try:
                return {"base": "frame",
                        "origin": [float(v) for v in plane["origin"]],
                        "u": [float(v) for v in plane["u"]],
                        "v": [float(v) for v in plane["v"]]}
            except Exception:  # noqa: BLE001 - unreadable frame, no record
                return None
        if isinstance(plane, dict) and str(plane.get("type", "")).lower() == "offset":
            base = str(plane.get("base", "xy")).lower()
            if base in ("xy", "yz", "zx"):
                distance = plane.get("distance", plane.get("offset", 0))
                try:
                    return {"base": base, "distance": float(distance)}
                except (TypeError, ValueError):
                    return None
        return None

    def _angled_placement(self, plane: Any) -> dict[str, Any] | None:
        """The frame of a sketch on a datum plane this server built by rotation.

        ``catia_gsd_plane_angle`` records what its plane was made from, because
        the plane's own axes cannot be read back (``GetFirstAxis`` and friends
        take by-ref out-parameters - 44-member typeinfo dump, 2026-11-09). With
        that record the frame is reconstructible, and the 2026-11-09 report is
        explicit about why it matters: a sketch on a 36/72-degree plane is the
        whole point of the tutorial's Step 3-4, and until now nothing could turn
        its 2D coordinates back into XYZ to show it landed there.

        The record is a CLAIM, not a reading, so the ``derived`` note travels with
        it and the GSD side checks it against a measured distance before it
        publishes coordinates.
        """
        if not isinstance(plane, str):
            return None
        store = getattr(self.conn, "datum_plane_angles", None)
        if not isinstance(store, dict):
            return None
        spec = store.get(plane.strip())
        if not isinstance(spec, dict):
            return None
        try:
            frame = plane_angle_frame(str(spec["base"]), list(spec["axis"]),
                                      float(spec["angle"]))
        except (KeyError, TypeError, ValueError):
            return None
        if frame is None:
            return None
        u, v = frame
        axis_name = spec.get("axis_name") or "the axis"
        return {
            "base": "frame",
            # A plane built by rotation about an axis through the origin passes
            # through the origin, so the origin is exact rather than assumed.
            "origin": [0.0, 0.0, 0.0],
            "u": [round(c, 12) for c in u],
            "v": [round(c, 12) for c in v],
            "derived": (f"'{plane.strip()}' = the {spec['base']} plane rotated "
                        f"{float(spec['angle']):g} degrees about {axis_name}"),
        }

    @staticmethod
    def _element_points(item: dict[str, Any]) -> list[tuple[float, float]]:
        """Every point of one recorded element that bounds its extent.

        The bbox used to be computed from ``_profile_ends`` - the endpoints that
        are PAIRED at close time. For a single closed spline both of those are
        the same coordinate (it repeats its first point), so a 6 x 6 square came
        back as ``bbox (10,10) .. (10,10)``: a point (reported 2026-11-09, P2).
        The extent has to come from the geometry, not from the pairing table.
        """
        import math

        kind = str(item.get("kind"))
        if kind == "line":
            return [(float(item["x1"]), float(item["y1"])),
                    (float(item["x2"]), float(item["y2"]))]
        if kind == "rectangle":
            x1, y1 = float(item["x1"]), float(item["y1"])
            x2, y2 = float(item["x2"]), float(item["y2"])
            return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        if kind == "circle":
            cx, cy, r = float(item["cx"]), float(item["cy"]), float(item["radius"])
            return [(cx - r, cy - r), (cx + r, cy + r)]
        if kind == "point":
            return [(float(item["x"]), float(item["y"]))]
        if kind == "spline":
            return [(float(x), float(y)) for x, y in item.get("pts") or []]
        if kind == "arc":
            # Endpoints alone can under-report: an arc that sweeps past 0, 90,
            # 180 or 270 degrees reaches further out than both of its ends.
            if "start_rad" not in item:
                return []
            cx, cy = float(item["cx"]), float(item["cy"])
            radius = float(item["radius"])
            start = float(item["start_rad"])
            sweep = float(item.get("sweep_rad") or 0.0)
            low, high = (start, start + sweep) if sweep >= 0 else (start + sweep, start)
            points = [
                (cx + radius * math.cos(start),
                 cy + radius * math.sin(start)),
                (cx + radius * math.cos(start + sweep),
                 cy + radius * math.sin(start + sweep)),
            ]
            for quarter in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2):
                turned = quarter
                while turned < low:
                    turned += 2 * math.pi
                if turned <= high:
                    points.append((cx + radius * math.cos(quarter),
                                   cy + radius * math.sin(quarter)))
            # Rounded and de-duplicated: cos(pi/2) is 6.1e-16, not 0, so the
            # same corner arrived twice with two spellings and a caller comparing
            # coordinates saw a point that was "not there".
            rounded = [(round(x, 9) + 0.0, round(y, 9) + 0.0) for x, y in points]
            return list(dict.fromkeys(rounded))
        return []

    def _profile_summary(self, sketch_name: str | None = None) -> str:
        """Echo the drawn profile: element counts, size, total outline length.

        This is the counter to "the profile was wrong and nothing said so": the
        2026-10-24 report lost two segments of a revolved profile and saw it only
        as a 32 % volume error after 14 more features. The numbers come from the
        drawing calls, because CATIA's own coordinates cannot be read back.
        """
        import math

        ends = self._profile_ends
        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001
                sketch_name = None
        drawn = (self._drawn.get(self._sketch_key(sketch_name), [])
                 if sketch_name else [])
        if not ends and not drawn:
            return ""
        counts: dict[str, int] = {}
        length = 0.0
        bounds: list[tuple[float, float]] = []
        straight_spline = False
        for item in drawn:
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
            bounds.extend(self._element_points(item))
            if item["kind"] == "line":
                length += math.hypot(item["x2"] - item["x1"], item["y2"] - item["y1"])
            elif item["kind"] in ("arc", "circle"):
                length += item["radius"] * abs(item["sweep_rad"])
            elif item["kind"] == "rectangle":
                length += 2 * (abs(item["x2"] - item["x1"])
                               + abs(item["y2"] - item["y1"]))
            elif item["kind"] == "spline":
                # Straight-line sum through the control points, and the closing
                # segment included: a closed 4-point spline has FOUR sides, and
                # leaving the last one out is what turned 24 mm into 18 mm
                # (reported 2026-11-09, P2 - 18.000 = 3 x 6).
                control = [[float(x), float(y)] for x, y in item.get("pts") or []]
                if item.get("closed") and len(control) >= 3:
                    control = control + [control[0]]
                length += sum(math.hypot(control[i + 1][0] - control[i][0],
                                         control[i + 1][1] - control[i][1])
                              for i in range(len(control) - 1))
                straight_spline = True
        parts = []
        if counts:
            parts.append(", ".join(f"{n} {kind}(s)"
                                   for kind, n in sorted(counts.items())))
        if bounds:
            xs = [p[0] for p in bounds]
            ys = [p[1] for p in bounds]
            parts.append("bbox (%.4f, %.4f) .. (%.4f, %.4f)"
                         % (min(xs), min(ys), max(xs), max(ys)))
        if length:
            parts.append("outline %.3f mm" % length)
        text = " Profile: " + "; ".join(parts) + "." if parts else ""
        if straight_spline and length:
            text += (" The outline counts a spline as the straight line through its "
                     "control points, so it is a LOWER BOUND - the curve bulges "
                     "outside it, and the bbox is the control polygon's, not the "
                     "curve's.")
        return text

    def _recorded_ends(self, key: str) -> list[tuple[str, tuple[float, float]]]:
        """The free ends of the elements this sketch ALREADY holds.

        Added for the 2026-12-04 report (P1-1). The seam check paired only the
        segments of the one call it was given, so a profile drawn as "lines and
        arcs here, eight splines next" named every end that meets a spline as
        loose - the report's three parts all answered "8 of 168 / 8 of 88 / 8 of
        24 segment end(s)" and then closed and padded at their analytic volume.
        A closed element has no free end (circle, rectangle, closed spline), a
        point is not one either, and the labels are printed verbatim in the
        warning, so a caller reads "an earlier spline" instead of a segment
        number that belongs to a different call.
        """
        outlines = getattr(self.conn, "sketch_outlines", None)
        record = (outlines or {}).get(key) or {}
        ends: list[tuple[str, tuple[float, float]]] = []
        for item in record.get("elements") or []:
            try:
                kind = str(item.get("kind"))
                if kind == "line":
                    ends.append(("an earlier line",
                                 (float(item["x1"]), float(item["y1"]))))
                    ends.append(("an earlier line",
                                 (float(item["x2"]), float(item["y2"]))))
                elif kind == "spline":
                    points = item.get("pts") or []
                    if len(points) >= 2 and not item.get("closed"):
                        ends.append(("an earlier spline",
                                     (float(points[0][0]), float(points[0][1]))))
                        ends.append(("an earlier spline",
                                     (float(points[-1][0]), float(points[-1][1]))))
                elif kind == "arc" and "start_rad" in item:
                    cx, cy = float(item["cx"]), float(item["cy"])
                    radius = float(item["radius"])
                    start = float(item["start_rad"])
                    sweep = float(item.get("sweep_rad") or 0.0)
                    ends.append(("an earlier arc",
                                 (cx + radius * math.cos(start),
                                  cy + radius * math.sin(start))))
                    ends.append(("an earlier arc",
                                 (cx + radius * math.cos(start + sweep),
                                  cy + radius * math.sin(start + sweep))))
            except (KeyError, TypeError, ValueError):
                continue
        return ends

    def _loop_warning(self, sketch_name: str | None = None) -> str:
        """Warn when one sketch holds several closed loops that overlap.

        Reported 2026-10-26: four ``catia_sketch_rectangle`` calls were used to
        draw ONE rectangular frame, which stacked four rectangles in one sketch.
        ``close_sketch`` reported "4 rectangle(s); outline 440.000 mm" and said
        nothing, and the pad failed at update - so the self-intersection was only
        discovered through a failed feature. Two separate rectangles are a
        legitimate profile (pad both); two that overlap are not, and that is what
        this checks, because the bounding boxes are known from the drawing calls.
        """
        import math

        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001
                sketch_name = None
        drawn = self._drawn.get(self._sketch_key(sketch_name), [])
        loops: list[dict[str, Any]] = []
        for item in drawn:
            if item["kind"] == "rectangle":
                left, right = sorted((item["x1"], item["x2"]))
                bottom, top = sorted((item["y1"], item["y2"]))
                loops.append({
                    "kind": "rectangle",
                    "box": (left, bottom, right, top),
                    "area": abs((right - left) * (top - bottom)),
                })
            elif item["kind"] == "circle":
                r = item["radius"]
                loops.append({
                    "kind": "circle",
                    "box": (item["cx"] - r, item["cy"] - r, item["cx"] + r, item["cy"] + r),
                    "area": math.pi * r * r,
                })
        if len(loops) < 2:
            return ""

        def inside(inner: tuple[float, ...], outer: tuple[float, ...]) -> bool:
            return (inner[0] >= outer[0] and inner[2] <= outer[2]
                    and inner[1] >= outer[1] and inner[3] <= outer[3])

        overlapping: list[tuple[int, int]] = []
        nested: list[tuple[int, int]] = []
        for i in range(len(loops)):
            for j in range(i + 1, len(loops)):
                a, b = loops[i]["box"], loops[j]["box"]
                if not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                # One box inside the other is a HOLE (or a ring), which is the
                # most ordinary profile in CAD: a plate with a bore. It used to be
                # reported as "overlapping loops make a self-intersecting profile"
                # on a rectangle + inscribed circle whose pad then built exactly
                # the right solid - 30066.24 mm3, topology matching the drawing
                # (reported 2026-11-06, P1-2b). Only a partial intersection is a
                # self-intersection.
                if inside(a, b) or inside(b, a):
                    nested.append((i, j))
                else:
                    overlapping.append((i, j))
        notes = ""
        if nested and not overlapping:
            pairs = "; ".join(
                f"loop {j + 1} ({loops[j]['kind']}) sits inside loop {i + 1} "
                f"({loops[i]['kind']})"
                for i, j in nested[:3])
            notes = (f" Note: {pairs} - a loop inside another is a HOLE in that "
                     "face, not a self-intersection, and pad/pocket build it as one "
                     "profile. Total loop area below is therefore larger than the "
                     "profile area; that is expected.")
        if not overlapping:
            return notes
        pairs = "; ".join(
            f"loop {i + 1} ({loops[i]['kind']}, {loops[i]['area']:.1f} mm2) overlaps "
            f"loop {j + 1} ({loops[j]['kind']}, {loops[j]['area']:.1f} mm2)"
            for i, j in overlapping[:4]
        )
        total = sum(loop["area"] for loop in loops)
        return (
            f" WARNING: this sketch holds {len(loops)} closed loops and "
            f"{len(overlapping)} pair(s) of them partially overlap: {pairs}. Two "
            "loops that cross without one containing the other make a "
            "self-intersecting profile - the pad/pocket either fails at update or "
            "builds a solid nobody meant. Total loop area "
            f"{total:.1f} mm2 is NOT the profile area when they overlap. Note that "
            "catia_sketch_rectangle already draws a COMPLETE rectangle, so a "
            "rectangular frame is four LINES, not two rectangle calls. To pocket "
            "or pad their UNION instead: draw each loop in its OWN sketch and "
            "apply the feature once per sketch - the union of the two extrusions "
            "is exactly the merged opening and needs no hand-computed outline "
            "(measured on B30 2026-12-18: a D12 circle and a 12x10 rectangle "
            "overlapping in one 50x30x15 block, one 15 mm symmetric pocket per "
            "sketch, removed 1500.724 mm3 against 1500.724 mm3 analytic union). "
            "A single sketch needs one merged outline whose crossing points you "
            "compute."
        ) + notes

    def _profile_breaks(self) -> dict[str, Any]:
        """The loose endpoints and the gap at each one, as data.

        The same computation ``_profile_warning`` turns into a sentence, kept
        separate because the sentence is what a client cuts off: the 2026-11-06
        report saw the gap list truncated to ``... (1242 chars)`` on a part with
        six-arc outlines, which left nothing to check against and no way to ask
        for the rest (P1-2, third bullet: "put the full gap list in a structured
        field").

        ``closed`` answers three different questions and the difference is the
        point: ``True`` - every endpoint was matched, nothing to fix;
        ``False`` - at least one is loose and ``breaks`` / ``unpaired`` say
        where; ``None`` - no coordinates were recorded in this session (a sketch
        reopened from disk, whose points cannot be read back through
        automation), so this says nothing about the sketch at all and must not
        be mistaken for a clean bill of health.
        """
        import math

        ends = list(self._profile_ends)
        breaks: list[dict[str, Any]] = []
        unpaired: list[list[float]] = []
        report: dict[str, Any] = {
            "closed": None,
            "endpoints": len(ends),
            "endpoints_loose": 0,
            "breaks": breaks,
            "unpaired": unpaired,
            "smallest_gap_mm": None,
            "widest_gap_mm": None,
            "within_tolerance": 0,
            "tolerance_mm": self._NEAR_TOL,
            "endpoint_tolerance_mm": self._END_TOL,
            "measured_from": (
                "coordinates passed to the sketch tools in this session; "
                "CATIA's own points cannot be read back, so a constraint may "
                "have moved them"),
        }
        if not ends:
            if getattr(self, "_profile_closed_curves", 0):
                report["closed"] = True
                report["basis"] = ("every element drawn is a closed curve (a circle "
                                   "or a spline closed on itself), so there is no "
                                   "free end to pair")
            return report
        if len(ends) < 2:
            return report

        used = [False] * len(ends)
        loose: list[tuple[float, float]] = []
        for i, (x, y) in enumerate(ends):
            if used[i]:
                continue
            for j in range(i + 1, len(ends)):
                if used[j]:
                    continue
                if math.hypot(x - ends[j][0], y - ends[j][1]) <= self._END_TOL:
                    used[i] = used[j] = True
                    break
            else:
                used[i] = True
                loose.append((x, y))
        report["endpoints_loose"] = len(loose)
        if not loose:
            report["closed"] = True
            return report
        report["closed"] = False

        # Greedy nearest pairing among the leftovers: each pair is one
        # breakpoint, and the interesting number is the gap. The pairing is
        # arbitrary once three endpoints are loose, so it is kept exactly as the
        # sentence computed it - the 2026-11-06 report quotes these numbers, and
        # re-pairing them would contradict a measurement for no gain.
        remaining = list(range(len(loose)))
        pairs: list[tuple[float, int, int]] = []
        while len(remaining) > 1:
            best: tuple[float, int, int] | None = None
            for ai in range(len(remaining)):
                for bi in range(ai + 1, len(remaining)):
                    a, b = remaining[ai], remaining[bi]
                    gap = math.hypot(loose[a][0] - loose[b][0],
                                     loose[a][1] - loose[b][1])
                    if best is None or gap < best[0]:
                        best = (gap, a, b)
            if best is None:
                break
            pairs.append(best)
            remaining = [r for r in remaining if r not in (best[1], best[2])]
        for gap, a, b in sorted(pairs):
            breaks.append({
                "from": [round(loose[a][0], 6), round(loose[a][1], 6)],
                "to": [round(loose[b][0], 6), round(loose[b][1], 6)],
                "gap_mm": round(gap, 6),
            })
        unpaired.extend([round(loose[i][0], 6), round(loose[i][1], 6)]
                        for i in remaining)
        if pairs:
            gaps = [gap for gap, _, _ in pairs]
            report["smallest_gap_mm"] = round(min(gaps), 6)
            report["widest_gap_mm"] = round(max(gaps), 6)
            report["within_tolerance"] = sum(
                1 for gap in gaps if gap <= self._NEAR_TOL)
        return report

    def _self_crossing_report(self, sketch_name: str | None = None,
                              engraving: bool = False
                              ) -> tuple[str, list[dict[str, Any]], bool]:
        """Does the outline cross itself? Answered from the drawing record.

        The 2026-11-11 eighth report wrote a segment-intersection test in
        Python before daring to feed a 100-point outline to ``catia_pad``,
        because nothing in the toolchain warned when v2's hook curled into a
        loop - it surfaced as "the shape looks wrong", then as a feature that
        would not build. ``_loop_warning`` already catches several OVERLAPPING
        CLOSED LOOPS by bounding box; this is the general case, computed on the
        same record, so it also sees a polyline that doubles back through itself.

        The third value is ``checked``. It is False whenever the record is empty
        - a sketch reopened from disk, or one filled by something else - and the
        reply must not turn that into "no crossings found": the points CATIA
        holds cannot be read back on this build, so there is nothing to check.
        """
        if sketch_name is None:
            try:
                sketch_name = str(self._active_sketch.Name)
            except Exception:  # noqa: BLE001 - no sketch in hand
                sketch_name = None
        drawn = (self._drawn.get(self._sketch_key(sketch_name), [])
                 if sketch_name else [])
        if not drawn:
            return "", [], False
        segments = segments_of(drawn)
        if not segments:
            return "", [], False
        found = crossings(segments)
        return describe(found, len(segments), engraving=engraving), found, True

    def _profile_warning(self) -> str:
        """Name every breakpoint that will make pad/pocket fail.

        The gap itself is invisible in CATIA's error ("open polyline or an arc
        chain with a gap"), and the coordinates cannot be read back afterwards,
        so this is computed from the numbers the sketch tools were given.

        It reports ALL loose endpoints, not just the closest pair (reported
        2026-10-25: point lists rounded to 0.001 mm produce 0.0002-0.0005 mm
        gaps at several joints at once, and a message that names one pair sends
        the caller round the loop once per joint). Where the loose point sits is
        the useful part: two points a few microns apart is a typo, two points
        12 mm apart is a profile that is open on purpose.
        """
        breaks = self._profile_breaks()
        if breaks["closed"] is not False:
            # True: every endpoint was matched, nothing to say. None: nothing
            # was recorded in this session (a sketch reopened from disk), which
            # is not the same as a closed sketch and must not be sold as one.
            return ""
        smallest = breaks["smallest_gap_mm"]
        widest = breaks["widest_gap_mm"]
        # A profile that is open on purpose (a sweep guide, say) must not be
        # nagged about, so the warning only fires when at least one gap is small
        # enough to be a rounding artefact - but then it names EVERY gap, not
        # just that one.
        if smallest is None or smallest > self._NEAR_TOL:
            return ""

        lines = [
            f"({item['from'][0]:.4f}, {item['from'][1]:.4f}) <-> "
            f"({item['to'][0]:.4f}, {item['to'][1]:.4f}) = {item['gap_mm']:.4f} mm"
            for item in breaks["breaks"]
        ]
        if breaks["unpaired"]:
            lines.append("unpaired at " + ", ".join(
                f"({x:.4f}, {y:.4f})" for x, y in breaks["unpaired"]))
        loose_count = breaks["endpoints_loose"]
        break_count = len(breaks["breaks"]) + (1 if breaks["unpaired"] else 0)
        # The summary and the advice come FIRST, the coordinate list last. The
        # list is what makes this message long enough to be cut off by a client
        # (1242 chars in the 2026-11-06 report), and cutting the tail used to
        # throw away the only actionable part - the sentence about rounding
        # artefacts - leaving a wall of coordinates that "cannot be worked
        # with" (reported 2026-11-06, P1-2, third bullet).
        text = (
            f" WARNING: the profile is not closed - {loose_count} loose "
            f"endpoint(s) in {break_count} break(s); "
            f"smallest gap {smallest:.4f} mm, widest {widest:.4f} mm."
        )
        if breaks["within_tolerance"]:
            # It used to say "CATIA still refuses the feature" as a fact. It is
            # not one: this server cannot know whether the update closes a gap of
            # 0.0002 mm, and on the runs measured so far (2026-11-06, three parts
            # with 6-arc outlines) the pad SUCCEEDED every time. Telling an AI
            # caller that a working sketch is broken costs it a rebuild
            # (reported 2026-11-06, P1-2c).
            text += (
                f" The smallest gap(s) are within {self._NEAR_TOL:g} mm: at that "
                "size they are usually a rounding artefact of how the endpoints "
                "were computed, and CATIA closes them at update more often than "
                "not - so close the sketch and try the feature before rebuilding "
                "anything. If pad/pocket do report 'open polyline or an arc chain "
                "with a gap', make the shared coordinate literally identical (the "
                "exact circle-circle intersection at a junction, and a line end "
                "projected onto the arc rather than recomputed)."
            )
        text += (
            " The gaps: " + "; ".join(lines) + "."
        )
        text += (
            " (Computed from the coordinates passed to the sketch tools; "
            "CATIA's own points cannot be read back through automation, so a "
            "constraint may have moved them.)"
        )
        return text


    def _engraving_note(self, breaks: dict[str, Any], strokes: int,
                        elements: int) -> str:
        """The same breaks, said in the voice of an engraving instead of a fault.

        This is the whole of the 2026-11-12 P2-5 fix. Its 26-line text sketch was
        answered with "closed: false, 16 loose endpoints, 8 breaks" and 8 gap
        widths - every number correct, every one of them read as a defect by the
        caller, because nothing in the reply knew the lines were glyphs. Here the
        numbers stay (they are still the only evidence of what is in the sketch)
        and the conclusion changes: branched strokes are what lettering IS.
        """
        loose = breaks.get("endpoints_loose") or 0
        gaps = len(breaks.get("breaks") or []) + (1 if breaks.get("unpaired") else 0)
        spread = ""
        if breaks.get("smallest_gap_mm") is not None:
            spread = (f"; the {gaps} gap(s) run "
                      f"{breaks['smallest_gap_mm']:.4f}..{breaks['widest_gap_mm']:.4f} "
                      "mm and are the space BETWEEN strokes, not a seam to close")
        return (
            f" NOTE: this sketch is not a closed profile, and it was not built as "
            f"one: all {elements} element(s) in it came from catia_text_strokes "
            f"({strokes} stroke(s)), and a glyph is branched by design. The {loose} "
            f"loose endpoint(s) are the FREE ENDS of those strokes{spread}. "
            "Nothing here needs fixing - but nothing here will pad or pocket "
            "either: those want ONE closed contour and will refuse this sketch. "
            "The route for lettering is catia_gsd_project of the strokes onto the "
            "face, then catia_surface_engrave. If you did mean this as a pad "
            "profile, pass purpose='profile' to be warned about it properly."
        )

    @staticmethod
    def _sketch_lookup(part: Any, wanted: str) -> tuple[Any, list[str]]:
        """``(sketch named wanted or None, every sketch name in the part)``.

        SKETCHES LIVE ON THE BODIES, not on Part (2026-12-17 report, issue 5).
        ``part.Sketches`` does not exist on this build - pywin32 answers
        ``AttributeError: <unknown>.Sketches``, which is the text the reporter
        saw and read as a run_plan problem. Every other reader in this package
        walks ``part.Bodies.Item(i).Sketches``; this lookup was the only place
        that did not. Measured on B30 2026-12-17: catia_create_sketch(name=
        'SK_probe') then catia_close_sketch(sketch_name='SK_probe') failed with
        exactly that text.
        """
        found = None
        available: list[str] = []
        bodies = part.Bodies
        for b_index in range(1, int(bodies.Count) + 1):
            try:
                sketches = bodies.Item(b_index).Sketches
            except Exception:          # noqa: BLE001 - a body without sketches
                continue
            for index in range(1, int(sketches.Count) + 1):
                candidate = sketches.Item(index)
                candidate_name = str(candidate.Name)
                available.append(candidate_name)
                if candidate_name == wanted and found is None:
                    found = candidate
        return found, available

    def _close_sketch(self, structured: bool = False,
                      purpose: str | None = None,
                      sketch_name: str | None = None) -> str | dict[str, Any]:
        # Validated before CATIA is touched, so a typo cannot close a sketch the
        # caller meant to keep open for another element.
        if purpose is not None and purpose not in ("profile", "engrave"):
            raise ArgumentRejected(
                f"purpose must be 'profile' or 'engrave'; got {purpose!r}. "
                "Nothing was closed.", code="BAD_ARGUMENT", stage="validate")
        if sketch_name is not None:
            # CLOSE A NAMED SKETCH (2026-12-13 report, P1-1). Without this the
            # tool could only close whatever was in edition, which is not
            # something a batch can control: catia_create_sketch takes `name`,
            # so a run_plan creates named sketches and then had no way to close
            # a chosen one. Look it up in the active part's sketches, refuse by
            # name if absent, and adopt it as the one in edition.
            wanted = str(sketch_name)
            part = self.conn.get_active_part()
            try:
                found, available = self._sketch_lookup(part, wanted)
            except Exception as error:  # noqa: BLE001 - refused below
                raise PreconditionRejected(
                    f"cannot list the sketches of the active part to find "
                    f"{wanted!r}: {error}. Nothing was closed.",
                    code="SKETCH_NOT_FOUND", stage="validate") from error
            if found is None:
                raise PreconditionRejected(
                    f"no sketch named {wanted!r} in the active part (sketches "
                    f"here: {', '.join(available) or 'none'}). Nothing was "
                    "closed - omit sketch_name to close the active sketch "
                    "instead.", code="SKETCH_NOT_FOUND", stage="validate",
                    data={"wanted": wanted, "available": available[:40]})
            self._active_sketch = found
        if self._active_sketch is None:
            # The cached handle does not survive a server restart while CATIA
            # keeps the sketch open in edition. Re-adopt the document's
            # in-work object when it looks like a sketch instead of failing.
            #
            # 0.3.180: `conn.open_sketch` is asked FIRST. It is the handle the
            # connection recorded when the sketch was created, it survives a
            # second tool instance, and it is what catia_delete_feature reads -
            # so a delete that closes the sketch and then a sketcher call cannot
            # disagree about which sketch is open. Measured 2026-12-11: without
            # this, closing an open sketch from another tool class answered "No
            # active sketch" while conn.open_sketch still held it.
            candidate = getattr(self.conn, "open_sketch", None)
            # It is usually the NAME (a str), not the object: the connection
            # records what is open so catia_delete_feature can compare names.
            # Only an object with CloseEdition may be adopted.
            if candidate is not None and hasattr(candidate, "CloseEdition"):
                self._active_sketch = candidate
        if self._active_sketch is None:
            try:
                part = self.conn.get_active_part()
                candidate = part.InWorkObject
                getattr(candidate, "CloseEdition")
                self._active_sketch = candidate
            except Exception:
                pass
        self._ensure_sketch_open()
        sketch = self._active_sketch
        try:
            name = str(sketch.Name)
        except Exception:
            name = "sketch"
        try:
            sketch.CloseEdition()
            owner = getattr(self, "_sketch_part", None) or self.conn.get_active_part()
            owner.UpdateObject(sketch)
            # A reopened sketch that gained geometry leaves the features built on
            # it stale until the part rebuilds - the reporter saw 12000.0 instead
            # of 11214.6 and concluded the edit had not taken (2026-10-24).
            try:
                owner.Update()
            except Exception:  # noqa: BLE001 - the sketch itself is closed
                pass
        finally:
            # Clear cached state even when the close fails, so a broken
            # handle cannot poison subsequent calls.
            self._active_sketch = None
            self._active_factory = None
            # Closed means deletable: CATIA refuses to delete a sketch that is
            # still in edit mode, and the delete lives in another tool class -
            # see CATIAConnection.open_sketch.
            self.conn.open_sketch = None
        self.conn.refresh_display()
        summary = self._profile_summary(name)
        # Read the breaks BEFORE the cache is cleared - and before anything
        # below could raise, so a structured reply still carries them.
        breaks = self._profile_breaks()
        # WHO filled this sketch decides which voice the breaks are reported in.
        # Explicit wins; with no instruction the record itself answers, but only
        # for the one case that admits no doubt: a sketch that is NOTHING but
        # lettering. A mixed sketch stays a profile, because a rectangle plus
        # some text really might be a pad profile with something gone wrong.
        text_elements, strokes, elements, outline_text = (
            self._text_strokes_in(name))
        engraving = (purpose == "engrave"
                     or (purpose is None and bool(elements)
                         and text_elements == elements and not outline_text))
        warning = "" if engraving else self._profile_warning()
        # Lettering from a REAL font is a set of closed contours, so it is a
        # profile - the opposite conclusion from Hershey's single lines, and the
        # only reason the two cases are told apart at all.
        outline_note = (
            " These were drawn from a real font's OUTLINES, so they are CLOSED "
            "contours: pad or pocket them as a profile, "
            "or engrave the contour line itself. The single-line engrave route "
            "(catia_surface_engrave) refuses a closed curve - a point-on-curve "
            "parameter does not exist on one (measured 2026-11-11)."
            if outline_text else "")
        engraving_note = (self._engraving_note(breaks, strokes, elements)
                          if engraving else
                          (f" ({text_elements} element(s) of this sketch came from "
                           "catia_text_strokes - a glyph is branched by design, so "
                           "its free ends are counted among the loose endpoints "
                           "above. Pass purpose='engrave' to have a text sketch "
                           "reported as text.)"
                           if text_elements else ""))
        # An engraving is not a contour, so a stroke crossing itself is not the
        # fatal thing the profile wording says it is: two grooves simply meet.
        loops = self._loop_warning(name)
        crossing_text, crossing_data, crossing_checked = (
            self._self_crossing_report(name, engraving=engraving))
        drawn = self._drawn.get(self._sketch_key(name), [])
        self._profile_ends = []
        self._profile_closed_curves = 0
        breaks["purpose"] = "engrave" if engraving else "profile"
        if engraving:
            # Same fact, different expectation: `closed: false` is still true,
            # and saying why it is expected to be false is what stops the caller
            # from trying to fix it.
            breaks["expected"] = "open"
        message = (
            f"Sketch '{name}' closed."
            + (" Part Design features will REFUSE this sketch on purpose - it is "
               "lettering, not a contour, and the next step is catia_gsd_project "
               "then catia_surface_engrave."
               if engraving else
               " You can now apply Part Design features "
               "(pad, pocket, user pattern on its points, etc.).")
            + summary + warning + engraving_note + outline_note + loops
            + crossing_text
        )
        if not structured:
            return message
        # `modified` is about the SKETCH, and it is knowable: geometry drawn in
        # this session changed it, a reopen-and-close did not. Claiming True
        # unconditionally would report a write for the second case, and False
        # unconditionally would hide the first.
        return operation_result(
            tool="catia_close_sketch",
            ok=True,
            code="SKETCH_CLOSED",
            message=message,
            data={
                "sketch": name,
                "breaks": breaks,
                "loops_warning": loops.strip() or None,
                "elements_drawn": len(drawn),
                # Which voice the reply is in, and why. 'engrave' means the
                # sketch is lettering: `breaks.closed` is still false, and
                # `breaks.expected` says that is the point.
                "purpose": "engrave" if engraving else "profile",
                "expected_open": engraving,
                "text_strokes": strokes,
                "text_elements": text_elements,
                # Checked from the drawing record, so only this session's
                # elements are covered - `checked` says which case this is
                # instead of letting an empty list read as "no crossings".
                "self_intersection_checked": crossing_checked,
                "self_intersections": crossing_data,
            },
            modified=bool(drawn),
        )

    def _draw_line(self, x1: float, y1: float, x2: float, y2: float,
                   construction: bool = False) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        line = factory.CreateLine(x1, y1, x2, y2)
        if construction:
            line.Construction = True
        else:
            self._note_ends((x1, y1), (x2, y2))
            self._note_element("line", x1=x1, y1=y1, x2=x2, y2=y2)
        kind = "Construction line" if construction else "Line"
        msg = f"{kind} created from ({x1}, {y1}) to ({x2}, {y2}) mm"
        return success_result(
            "catia_sketch_line",
            msg,
            data={"p1": [x1, y1], "p2": [x2, y2], "construction": bool(construction)},
            modified=True,
        )


    def _draw_profile(self, segments: list[dict], tolerance: float = 0.05,
                      strict_arc: bool = False,
                      pending_curves: int = 0,
                      allow_reversed_arcs: bool = False,
                      offset: dict | None = None) -> str:
        """Draw a MIXED profile - straight runs and arcs - in one call.

        The gap this fills, from the 2026-11-11 eighth report §2.1: "a profile
        that is straight on one side and curved on the other has no workable
        combination", because ``catia_sketch_spline`` rounds the straight parts
        and ``catia_sketch_strokes`` leaves the curved parts faceted. Both are
        true, and neither is the only route: drawing each element with the
        primitive for its own kind works, and the report did not try it.

        MEASURED on B30 2026-11-12, a 60x40 stadium (two 60 mm lines and two
        r=20 half circles, four elements): ``catia_close_sketch`` answered
        "2 arc(s), 2 line(s) ... outline 245.664 mm", and the 10 mm pad came out
        at **36566.37 mm3, which is 60*40*10 + pi*20^2*10 exactly** - one
        command instead of four plus a close. A 0.05 mm gap at one junction is
        caught here before the pad, with the two coordinates named.

        Endpoints are taken from the arguments: a line's p1/p2, an arc's point
        at start_angle/p1 and at end_angle/p2. If the short way round flips an
        arc's sweep, ``catia_sketch_arc`` says so in its own reply and the
        junction report here will show the mismatch - read them together.
        """
        self._ensure_sketch_open()
        if not segments:
            raise ArgumentRejected(
                'catia_sketch_profile needs at least one segment, e.g. '
                '{"segments": [{"type": "line", "p1": [0, 0], "p2": [60, 0]}]}. '
                "Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate",
            )
        if tolerance <= 0:
            raise ArgumentOutOfRange(
                "tolerance is a junction gap in mm and has to be positive; got "
                f"{tolerance:g}. It decides what counts as 'joined', not what is "
                "drawn.",
                code="TOLERANCE_OUT_OF_RANGE", stage="validate")
        if pending_curves < 0:
            raise ArgumentOutOfRange(
                "pending_curves is how many curves you still intend to draw in "
                f"this sketch; got {pending_curves}. It has to be zero or more. "
                "Nothing was drawn.",
                code="OUT_OF_RANGE", stage="validate")

        # WHAT THE SKETCH ALREADY HOLDS, before this call adds to it (2026-12-04
        # report, P1-1). The pairing below used to know only about the segments in
        # this one call, so a profile drawn as "lines and arcs here, splines next"
        # called every end that meets a spline loose. Read from the drawing record
        # - a Point2D exposes no coordinates on this build, so the record is the
        # only source - and read BEFORE drawing, or this call's own segments would
        # be counted twice.
        try:
            prior_ends = self._recorded_ends(
                self._sketch_key(str(self._active_sketch.Name)))
        except Exception:  # noqa: BLE001 - a missing record never blocks a draw
            prior_ends = []

        # Plan before drawing: a bad third segment must not leave the first two
        # in the sketch. Every endpoint this needs is arithmetic, so nothing has
        # to be probed to validate.
        plan = [self._plan_segment(index, raw, strict_arc)
                for index, raw in enumerate(segments, start=1)]

        # THE WALL AROUND THIS PROFILE (0.3.181; 2026-12-11 report, Q2).
        # Everything here is arithmetic and it runs BEFORE the first element is
        # drawn, so a distance that does not fit refuses with the sketch still
        # empty. The band replaces the profile outright - it is a different
        # outline, not an addition to this one - and the reply says which
        # segments came in and which went out.
        offset_note = ""
        if offset is not None:
            plan, offset_note = self._offset_profile(plan, offset)

        # AN ARC THIS CALL CANNOT DRAW AS ASKED ENDS THE CALL (2026-12-06 report,
        # P0-1). 0.3.178 REPORTED every reversal and that changed nothing the
        # report could see: its seven-arc profile came out 458 mm2 against 654.6,
        # the pad 1024 instead of 1512.6 mm3 (-34 %), and the only thing that made
        # anyone look was the two pockets that then found no material. A sentence
        # at the end of a seven-line reply is the same "it is documented" failure
        # this package keeps paying for, so the refusal is the default and the
        # short arc is the opt-in.
        cannot_draw_as_asked = self._reversed_arcs(plan)
        if cannot_draw_as_asked and not allow_reversed_arcs:
            named = "; ".join(
                f"segment {index}: direction='{segment['direction']}' across these "
                f"two ends is the {360.0 - float(segment['sweep_deg']):.4f} deg way "
                f"round, i.e. the MAJOR arc - the one inside half a circle is "
                f"{float(segment['sweep_deg']):.4f} deg, bulging to "
                f"{_fmt_point(segment.get('apex') or [0.0, 0.0])}, and it is the "
                "same two ends with direction='"
                + ("ccw" if segment['direction'] == 'cw' else "cw") + "'"
                for index, segment in cannot_draw_as_asked[:5])
            extra = (f" (and {len(cannot_draw_as_asked) - 5} more)"
                     if len(cannot_draw_as_asked) > 5 else "")
            raise ArgumentRejected(
                f"Nothing was drawn: {len(cannot_draw_as_asked)} of {len(plan)} "
                f"segment(s) ask for an arc this profile would draw on the OTHER "
                f"side of its chord. {named}{extra}. The rule is shared with "
                "catia_sketch_arc: an arc sweeps the SHORT way round (<= 180 deg) "
                "unless that segment carries \"major\": true, so a direction that "
                "would sweep the long way is reversed - which is why a cw arc from "
                "(10,0) to (0,10) keeps coming out as the 90 deg one however the "
                "two ends are ordered. The two arcs are different geometry, not one "
                "arc named twice: the 2026-12-06 report's 7 such arcs turned a "
                "654.6 mm2 profile into 458 mm2 and its 1512.6 mm3 part into 1024. "
                "WHAT THIS USUALLY IS: one row of a spec table written with the "
                "other sign of direction from the points beside it (the "
                "2026-12-12 nail-clipper table had exactly one such row), and the "
                "repair is the direction named above - same centre, same radius, "
                "same two ends, the other 51 deg. \"major\": true is the OTHER "
                "answer and draws the long arc, so send it only when the long way "
                "is what you meant. allow_reversed_arcs=true draws the short arcs "
                "deliberately and lists every arc it reversed, with its sweep and "
                "apex.",
                code="ARC_DIRECTION_REVERSED", stage="validate", modified=False,
                data={"segments": [index for index, _ in cannot_draw_as_asked],
                      "directions": {str(index): segment["direction"]
                                     for index, segment in cannot_draw_as_asked},
                      "allow_reversed_arcs": False},
                next_actions=[
                    "Add \"major\": true to the segment(s) named in the message - "
                    "that is the whole change, and the arc then sweeps the long way",
                    "Or pass allow_reversed_arcs=true when the short arc is what you "
                    "meant; the reply lists every arc it reversed, with its sweep "
                    "and its bulge apex",
                ])

        for segment in plan:
            if segment["kind"] == "line":
                self._draw_line(*segment["p1"], *segment["p2"])
            else:
                # THE ENDPOINT FORM NEVER REACHED _draw_arc. _plan_segment turns
                # p1/p2 into angles and then clears them to None, and its result
                # carries no 'p1' key - so this call handed _draw_arc three
                # Nones and it answered "needs either start_angle and end_angle,
                # or p1 and p2". Measured 2026-11-12 on a 4-element stadium: the
                # documented endpoint form refused before drawing anything. The
                # plan's own 'start'/'end' are those endpoints.
                angle_form = (segment.get("start_angle") is not None
                              and segment.get("end_angle") is not None)
                self._draw_arc(
                    segment["center"][0], segment["center"][1],
                    segment["radius"],
                    segment.get("start_angle"), segment.get("end_angle"),
                    p1=None if angle_form else segment["start"],
                    p2=None if angle_form else segment["end"],
                    direction=segment["direction"],
                    major=segment["major"],
                )

        seam_text, loose, widest, accounted = _seam_report(
            plan, tolerance, prior_ends, pending_curves)

        # What the arcs did to their circles, if anything. Silent when every
        # endpoint already sat on the circle it was drawn on, which is the
        # normal case for the angle form.
        adjusted = [note for segment in plan for note in segment.get("adjust") or []]
        adjust_text = ""
        if adjusted:
            adjust_text = (" " + "; ".join(adjusted[:4])
                           + (f"; and {len(adjusted) - 4} more" if len(adjusted) > 4 else "")
                           + ". This is the check catia_close_sketch makes, done on "
                           "the endpoints that will be DRAWN rather than the ones "
                           "passed in.")

        # THE ARC LINE, PER ARC (2026-12-06 report, P0-1). Reported for every
        # arc, not only the reversed ones: the sweep and the bulge apex are how a
        # caller checks "did it go where I meant" without building a pad and
        # measuring a volume - the reporter's own workaround was to drop
        # catia_sketch_profile for this profile and call catia_sketch_arc once
        # per arc, which is exactly the information this line carries.
        arc_lines: list[str] = []
        reversed_arcs: list[int] = []
        for arc_index, segment in enumerate(plan, start=1):
            if segment["kind"] != "arc":
                continue
            sweep_deg = float(segment.get("sweep_deg") or 0.0)
            apex = segment.get("apex") or [0.0, 0.0]
            half = abs(sweep_deg - 180.0) <= 0.5
            those = ("half circle (both ways round sweep 180 deg, so `direction` "
                     "decides WHICH half)" if half else
                     f"{sweep_deg:.4f} deg {'MAJOR' if sweep_deg > 180.5 else 'minor'}"
                     f" arc")
            if segment.get("reversed_direction"):
                reversed_arcs.append(arc_index)
                arc_lines.append(
                    f"arc {arc_index}: you asked {segment['direction']}, and on "
                    f"these two ends that is the "
                    f"{360.0 - sweep_deg:.4f} deg way round; the arc DRAWN is the "
                    f"{those} that stays within half a circle, bulging to "
                    f"{_fmt_point(apex)}. Pass major=true on this segment to get "
                    "the arc you asked for - the two are different geometry, not "
                    "the same arc named twice")
            else:
                arc_lines.append(
                    f"arc {arc_index}: {those}, "
                    f"{'counter-clockwise' if segment.get('chosen_ccw') else 'clockwise'}"
                    f" from p1, bulging to {_fmt_point(apex)}")
        arc_text = ""
        if arc_lines:
            arc_text = (" Arcs as drawn: " + "; ".join(arc_lines[:6])
                        + (f"; and {len(arc_lines) - 6} more" if len(arc_lines) > 6 else "")
                        + ".")
            if reversed_arcs:
                arc_text += (
                    f" {len(reversed_arcs)} of {len(arc_lines)} arc(s) were drawn "
                    "on the OTHER side from the `direction` given (listed above "
                    "with the `major=true` that would keep the original one).")

        lines = sum(1 for segment in plan if segment["kind"] == "line")
        arcs = len(plan) - lines
        kinds = ", ".join(part for part in (
            f"{lines} line(s)" if lines else "",
            f"{arcs} arc(s)" if arcs else "") if part)
        head = f"Profile drawn in one call: {len(plan)} segment(s) - {kinds}."
        if accounted:
            head += seam_text
        elif loose:
            head += (f" WARNING: NOT CLOSED - {loose} of {2 * len(plan)} "
                     f"segment end(s) have no partner within {tolerance:g} mm "
                     f"(widest {widest:.4f} mm): " + seam_text
                     + ". The order the segments were passed in does NOT matter "
                     "- this compares every end against every other end, and "
                     "against the lines and splines this sketch already held. "
                     "CATIA closes gaps of a few hundredths of a millimetre at "
                     "update more often than not, so try the pad before "
                     "rebuilding anything - catia_close_sketch reports what the "
                     "sketch actually holds.")
        else:
            head += (f" Every segment end meets another one within {widest:.4f} "
                     "mm, so the elements form a closed loop." + seam_text)
        msg = (head + offset_note + adjust_text + arc_text
               + " NEXT: catia_close_sketch, then catia_pad.")
        return success_result(
            "catia_sketch_profile",
            msg,
            data={
                "segments": len(segments),
                "lines": lines,
                "arcs": arcs,
                "closed": (not loose) and (not accounted),
                "loose_ends": loose,
                "widest_gap_mm": widest,
                "tolerance_mm": tolerance,
                "pending_accounted": bool(accounted),
            },
            modified=True,
        )

    def _offset_profile(self, plan: list[dict[str, Any]],
                        spec: Any) -> tuple[list[dict[str, Any]], str]:
        """Replace an OPEN profile with the closed WALL around it.

        The 2026-12-11 report's Q2 in one method: its ``RevolutionThin`` rim had
        an open 17-segment section and a 3 mm wall, and the wall had to be
        computed outside this server. The arithmetic lives in
        ``catia_mcp.offset`` so every rule (concentric arcs, miter vs round
        corners, a collapsed R3) is a unit test; what happens here is the two
        things that need the tool: turning the segments back into a plan, and
        putting the numbers in the reply.

        Nothing is drawn on refusal - this runs before the first element - so
        ``modified`` is false on every error path.
        """
        if not isinstance(spec, dict):
            raise ArgumentRejected(
                "offset has to be an object with a 'distance' in mm and an "
                f"optional 'side' of 'left' or 'right'; got {spec!r}. Nothing "
                "was drawn.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        try:
            distance = float(spec.get("distance"))
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                "offset.distance is the wall thickness in mm and has to be a "
                f"number; got {spec.get('distance')!r}. Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate", modified=False) from exc
        if distance <= 0:
            raise ArgumentOutOfRange(
                "offset.distance is the wall THICKNESS, so it has to be greater "
                f"than zero; got {distance:g}. The band covers both sides, so "
                "this is the full thickness, not half of it. Nothing was drawn.",
                code="OFFSET_DISTANCE_OUT_OF_RANGE", stage="validate")
        side = str(spec.get("side") or "left").strip().lower()
        if side not in ("left", "right"):
            raise ArgumentRejected(
                f"offset.side is 'left' or 'right' (the side of the outline's "
                f"own direction the band starts on); got {spec.get('side')!r}. "
                "Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate", modified=False)

        try:
            elements = offset_geometry.from_plan(plan)
            shape = offset_geometry.band(elements, distance, side)
            segments = offset_geometry.to_segments(shape["elements"])
        except offset_geometry.OffsetRefused as refusal:
            raise ArgumentRejected(
                f"catia_sketch_profile(offset=...) refused before drawing "
                f"anything: {refusal}",
                code=refusal.code, stage="validate", modified=False,
                data=refusal.data) from refusal

        band_plan = [self._plan_segment(index, raw, False)
                     for index, raw in enumerate(segments, start=1)]
        lines = sum(1 for segment in band_plan if segment["kind"] == "line")
        arcs = len(band_plan) - lines
        area = abs(offset_geometry.area(shape["elements"]))
        box = offset_geometry.bbox(shape["elements"])
        kinds = ", ".join(part for part in (
            f"{lines} line(s)" if lines else "",
            f"{arcs} arc(s)" if arcs else "") if part)
        note = (
            f" OFFSET: this is the WALL around the profile, not the profile - "
            f"{len(plan)} segment(s) in, {len(band_plan)} out ({kinds}), "
            f"{distance:.6f} mm thick, run to the {shape['side']} of the first "
            f"segment and closed at both free ends "
            f"({shape['cap_mm'][0]:.6f} / {shape['cap_mm'][1]:.6f} mm across). "
            f"Its exact area is {area:.4f} mm2, spanning x "
            f"{box['x_min']:.4f}..{box['x_max']:.4f} and y "
            f"{box['y_min']:.4f}..{box['y_max']:.4f} mm.")
        for which, indices in shape["collapsed"].items():
            if not indices:
                continue
            note += (
                f" Segment(s) {', '.join(str(index) for index in indices)} are "
                f"arcs that COLLAPSED on the {which} side (R - "
                f"{distance:.6f} <= 0): their neighbours were intersected at the "
                "arc's own centre, which is the sharp corner a wall as thick as "
                "the arc's radius leaves behind.")
        for axis, label, low, high in (
                ("vertical", "the sketch's V axis (x = 0)",
                 box["x_min"], box["x_max"]),
                ("horizontal", "the sketch's H axis (y = 0)",
                 box["y_min"], box["y_max"])):
            volume = offset_geometry.volume_by_pappus(shape["elements"], axis)
            if low < -1e-9 and high > 1e-9:
                note += (f" About {label} this wall STRADDLES the axis, so the "
                         f"Pappus volume ({volume:.4f} mm3) is arithmetic on a "
                         "region the axis cuts - a revolve there sweeps the same "
                         "space twice and is not a solid.")
            else:
                note += (f" Revolved 360 deg about {label}: {volume:.4f} mm3 "
                         "(Pappus, 2*pi x the first moment of the area - exact "
                         "for this outline, so a shaft's measured volume can be "
                         "checked against it).")
        if shape["collapsed"]["first"] or shape["collapsed"]["second"]:
            note += (" The segment numbers above are the ones in `segments`, so "
                     "they can be compared with what was sent.")
        return band_plan, note

    def _plan_segment(self, number: int, raw: Any,
                      strict_arc: bool = False) -> dict[str, Any]:
        """Validate one segment and work out both of its endpoints."""
        if not isinstance(raw, dict):
            raise ArgumentRejected(
                f"Segment {number} must be an object with a 'type' of 'line' or "
                f"'arc'; got {raw!r}. Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate")
        kind = str(raw.get("type") or "").lower()
        if kind not in ("line", "arc"):
            raise ArgumentRejected(
                f"Segment {number} has type {raw.get('type')!r}; this tool draws "
                "'line' and 'arc' segments. For a polyline use "
                "catia_sketch_strokes, for a spline catia_sketch_spline. Nothing "
                "was drawn.",
                code="BAD_ARGUMENT", stage="validate")

        if kind == "line":
            p1 = _pair(raw.get("p1"), f"Segment {number} (line) needs p1 as [x, y]")
            p2 = _pair(raw.get("p2"), f"Segment {number} (line) needs p2 as [x, y]")
            if _point_gap(p1, p2) < 1e-9:
                raise ArgumentRejected(
                    f"Segment {number} is a line from {_fmt_point(p1)} to the "
                    "same point - zero length. Nothing was drawn.",
                    code="DEGENERATE_SEGMENT", stage="validate")
            return {"kind": "line", "p1": p1, "p2": p2,
                    "start": p1, "end": p2}

        center = _pair(raw.get("center"), f"Segment {number} (arc) needs center as [x, y]")
        p1 = raw.get("p1")
        p2 = raw.get("p2")
        derived_note = ""
        given_radius = raw.get("radius")
        if given_radius is None and p1 is not None and p2 is not None:
            # CENTRE + P1 + P2 ALREADY FIX THE RADIUS (report 2026-12-02, F-9).
            # Three points define a circle, so demanding 'radius' as well refused
            # a well-formed arc with "needs a numeric radius; got None", after the
            # sketch had been created and before anything was drawn - one empty
            # sketch to clean up per attempt. The radius taken is the value the
            # two ends AGREE on: when they disagree they are not on one circle,
            # and averaging them would draw a circle neither end sits on.
            end_a = _pair(p1, f"Segment {number} (arc) needs p1 as [x, y]")
            end_b = _pair(p2, f"Segment {number} (arc) needs p2 as [x, y]")
            radii = (_point_gap(end_a, center), _point_gap(end_b, center))
            if min(radii) <= 0:
                raise ArgumentRejected(
                    f"Segment {number} (arc) has no 'radius', and one of its ends "
                    f"IS the centre {_fmt_point(center)}: p1 is {radii[0]:.6f} mm "
                    f"and p2 is {radii[1]:.6f} mm from it, so the two ends are not "
                    "on one circle and there is no radius to take. Pass 'radius' "
                    "explicitly, or move that end off the centre. Nothing was "
                    "drawn.",
                    code="ARC_RADIUS_UNDERDETERMINED", stage="validate",
                    data={"segment": number, "centre": list(center),
                          "radius_from_each_end_mm": list(radii)})
            gap = abs(radii[1] - radii[0])
            # THE LIMIT IS NOT A ROUNDING LIMIT ANY MORE (2026-12-04 report, P1-2).
            # It used to be 1e-6 RELATIVE - one part per million, i.e. 1.6e-5 mm
            # on R16.36 - and the reporter's reversed-engineered segment table
            # lost 6 of 30 arcs to it, the largest split being 0.001612 mm on R70
            # (2.3e-5 relative). This tool calls 0.05 mm a junction gap and
            # 0.001 mm a seam, so a threshold fifty times tighter than the seam it
            # protects was measuring the source data's last digit, not the arc.
            # A split below ARC_RADIUS_SPLIT_REL of the radius (or the segment's
            # own radius_tolerance_mm) is now DRAWN: the radius is the mean of the
            # two, and the centre moves by the split (see _circle_at_radius) so
            # both endpoints stay exactly where the caller put them.
            raw_limit = raw.get("radius_tolerance_mm")
            if raw_limit is None:
                split_limit = max(ARC_RADIUS_SPLIT_ABS,
                                  ARC_RADIUS_SPLIT_REL * max(radii))
            else:
                try:
                    split_limit = float(raw_limit)
                except (TypeError, ValueError) as exc:
                    raise ArgumentRejected(
                        f"Segment {number} (arc) has radius_tolerance_mm "
                        f"{raw_limit!r}, which is not a number. Nothing was "
                        "drawn.",
                        code="BAD_ARGUMENT", stage="validate") from exc
                if split_limit <= 0:
                    raise ArgumentRejected(
                        f"Segment {number} (arc) has radius_tolerance_mm "
                        f"{split_limit:g}; it has to be positive. Nothing was "
                        "drawn.",
                        code="BAD_ARGUMENT", stage="validate")
            centre_given = list(center)
            if gap > split_limit:
                raise ArgumentRejected(
                    f"Segment {number} (arc) has no 'radius', and its two ends do "
                    f"not agree on one around {_fmt_point(centre_given)}: p1 is "
                    f"{radii[0]:.6f} mm from the centre, p2 is {radii[1]:.6f} mm "
                    f"({_fmt_gap(gap)} mm apart, {100.0 * gap / max(radii):.3f} % "
                    f"of the radius - this path allows {_fmt_gap(split_limit)} mm). "
                    "A split that size is a different arc, not the last digit of "
                    "the coordinates, so drawing it would be a guess. Nothing was "
                    "drawn. Two fixes, and they are different arcs:\n"
                    f"  · keep the centre {_fmt_point(centre_given)}: pass "
                    f"radius={radii[0]:.6f} or {radii[1]:.6f} - one end lands "
                    "exactly where you put it and the other moves by the split;\n"
                    f"  · keep the split's mean R{(radii[0] + radii[1]) / 2.0:.6f} "
                    "and move the ends onto it, or pass radius= yourself if the "
                    "source table gives one.\n"
                    "If you know this gap is legitimate for your data, pass "
                    "radius_tolerance_mm= on the segment and it will be drawn "
                    "with the split reported.",
                    code="ARC_RADIUS_UNDERDETERMINED", stage="validate",
                    data={"segment": number, "centre": centre_given,
                          "radius_from_each_end_mm": list(radii),
                          "end_gap_mm": gap,
                          "radius_split_limit_mm": split_limit,
                          "radius_split_limit_relative": ARC_RADIUS_SPLIT_REL})
            radius = (radii[0] + radii[1]) / 2.0
            fitted = _circle_at_radius(end_a, end_b, centre_given, radius)
            if fitted is not None and fitted[1] <= max(1e-4,
                                                       ARC_CENTRE_DRIFT_LIMIT * radius):
                moved_center, drift = fitted
                center = moved_center
                derived_note = (
                    f"arc {number}: no radius was given, so it was taken from the "
                    f"two ends - R{radius:.6f}, their mean (they differ by "
                    f"{_fmt_gap(gap)} mm, {100.0 * gap / max(radii):.4f} % of the "
                    f"radius, inside this path's {_fmt_gap(split_limit)} mm "
                    "limit). The centre moved "
                    f"{_fmt_gap(drift)} mm to {_fmt_point(moved_center)} so that "
                    "both endpoints stay exactly where they were given")
            else:
                raise ArgumentRejected(
                    f"Segment {number} (arc) has no 'radius', and no circle of the "
                    f"mean R{radius:.6f} passes through both ends near "
                    f"{_fmt_point(centre_given)}: p1 is {radii[0]:.6f} mm and p2 is "
                    f"{radii[1]:.6f} mm from it, so keeping the endpoints means "
                    "moving the centre by more than "
                    f"{ARC_CENTRE_DRIFT_LIMIT * radius:.4f} mm. Pass 'radius' "
                    "explicitly, or move the end that is off the circle. Nothing "
                    "was drawn.",
                    code="ARC_RADIUS_UNDERDETERMINED", stage="validate",
                    data={"segment": number, "centre": centre_given,
                          "radius_from_each_end_mm": list(radii),
                          "end_gap_mm": gap,
                          "radius_used_mm": radius})
        else:
            try:
                radius = float(given_radius)
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    f"Segment {number} (arc) needs a numeric radius; got "
                    f"{raw.get('radius')!r}. Nothing was drawn.",
                    code="BAD_ARGUMENT", stage="validate") from exc
        if radius <= 0:
            raise ArgumentRejected(
                f"Segment {number} (arc) has radius {radius:g}; it has to be "
                "positive. Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate")
        direction = str(raw.get("direction") or "ccw").lower()
        if direction not in ("cw", "ccw"):
            raise ArgumentRejected(
                f"Segment {number} (arc) has direction {raw.get('direction')!r}; "
                "it is 'cw' or 'ccw' (catia_sketch_arc takes the same values). "
                "Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate")
        start_angle = raw.get("start_angle")
        end_angle = raw.get("end_angle")
        adjust: list[str] = []
        if derived_note:
            adjust.append(derived_note)
        if start_angle is not None and end_angle is not None:
            first = _on_circle(center, radius, float(start_angle))
            second = _on_circle(center, radius, float(end_angle))
        elif p1 is not None and p2 is not None:
            first = _pair(p1, f"Segment {number} (arc) needs p1 as [x, y]")
            second = _pair(p2, f"Segment {number} (arc) needs p2 as [x, y]")
            start_angle = end_angle = None
            # THE POINT GIVEN IS NOT THE POINT DRAWN. An arc is created from
            # centre + radius + angles, so CATIA starts it at the RADIAL
            # PROJECTION of p1 onto that circle. When the caller's ends are not
            # on the caller's circle, something has to give, and WHICH thing
            # gives is the whole question: the radius is what a diameter callout
            # names and what two coaxial features share, so the radius is kept
            # and the centre moves by the minimum that puts both ends on it.
            radials = (_point_gap(first, center), _point_gap(second, center))
            deviation = max(abs(radials[0] - radius), abs(radials[1] - radius))
            # A DELIBERATE SIGN FLIP, ON REQUEST (2026-12-12 nail-clipper spec).
            # Only when the ends already disagree with the centre by more than
            # this build calls rounding, so a well-formed row can never be
            # "repaired" onto a different circle by accident.
            mirror = (_centre_mirrors(center, radius, first, second)
                      if deviation > max(1e-9, 1e-9 * abs(radius)) else None)
            if mirror is not None and raw.get("repair_centre"):
                adjust.append(
                    f"arc {number}: the centre was read as "
                    f"{_fmt_point(mirror['centre'])}, i.e. the given "
                    f"{_fmt_point(center)} with its {mirror['flip']} sign flipped "
                    f"(R{radius:.6f} then passes through both ends to "
                    f"{_fmt_gap(mirror['gap_mm'])} mm) - repair_centre was asked "
                    "for. Radius, both ends and the sweep are unchanged")
                center = mirror["centre"]
                first = _project_to_circle(first, center, radius)
                second = _project_to_circle(second, center, radius)
                radials = (_point_gap(first, center), _point_gap(second, center))
                deviation = max(abs(radials[0] - radius),
                                abs(radials[1] - radius))
            # THE TOLERANCE SCALES WITH THE RADIUS. A flat 1e-9 mm asked for
            # 2.5e-11 of RELATIVE accuracy on the report's R40 arc - the edge of
            # what a double holds, so a p1/p2 computed outside CATIA failed on
            # arithmetic rather than on geometry (2026-11-21 report, P1-16: a
            # 1.4e-9 mm gap was refused, and the caller's only recourse was to
            # add digits until it passed). 1e-9 of the radius is 4e-8 mm at R40,
            # still six orders below CATIA's own 1e-3 mm modelling precision, and
            # it is the SAME rule at R6 (6e-9) - which the 2026-11-21 tangent
            # fillet case needed.
            tolerance = max(1e-9, 1e-9 * abs(radius))
            if deviation <= tolerance:
                # Both ends already lie on the circle: nothing moved and there
                # is nothing to report. Saying "rebuilt (R20 -> R20)" would be
                # noise in every well-formed call.
                pass
            elif strict_arc:
                # 2026-11-19 report, P5: the centre move is a silent edit of
                # geometry the caller gave, and 4 pairs of ear arcs moved 0.0008
                # mm each, which came back as 0.22 mm3 of volume difference
                # later. A tolerance is fine until somebody needs the geometry
                # to be the geometry they wrote - so strict mode refuses instead,
                # and says by how much and which of the two real fixes to take.
                raise ArgumentRejected(
                    f"Segment {number} (arc) is off its own circle by "
                    f"{_fmt_gap(deviation)} mm: the ends are "
                    f"{_fmt_gap(radials[0])} and {_fmt_gap(radials[1])} mm from "
                    f"the centre {_fmt_point(center)} while 'radius' says "
                    f"R{radius:.6f}. That is past the {_fmt_gap(tolerance)} mm "
                    "this build accepts as 'on the circle' (1e-9 x max(1 mm, R)), "
                    "so it is a real gap, not floating-point noise. "
                    "strict_arc=true asks for "
                    "the geometry as written, and an arc is drawn from "
                    "centre+radius+angles, so the ends have to lie on that "
                    "circle exactly. Nothing was drawn. Either\n"
                    f"  · move the ends onto R{radius:.6f} yourself (they would "
                    f"shift {_fmt_gap_signed(radials[0] - radius)} and "
                    f"{_fmt_gap_signed(radials[1] - radius)} mm along their "
                    "radii), or\n"
                    "  · pass strict_arc=false (the default) and this call moves "
                    f"the CENTRE by {_fmt_gap(deviation)} mm instead, keeping the "
                    "radius - which is what happens without strict mode."
                    + (_centre_mirror_hint(mirror, number, radius, center)
                       if mirror else ""),
                    code="ARC_ENDPOINT_OFF_CIRCLE", stage="validate",
                    modified=False,
                    next_actions=[
                        "Recompute the arc's p1/p2 from the centre and radius "
                        "you meant, so the three agree to within "
                        f"{_fmt_gap(tolerance)} mm on R{radius:.3f}, and call "
                        "again with strict_arc=true",
                        "Or drop strict_arc: the default keeps the radius and "
                        "moves the centre by the size of the endpoint error, "
                        "and says so in the reply",
                    ])
            else:
                fitted = _circle_at_radius(first, second, center, radius)
                if fitted is not None and fitted[1] <= max(
                        1e-4, ARC_CENTRE_DRIFT_LIMIT * radius):
                    # KEEP THE RADIUS, MOVE THE CENTRE (2026-11-19 report, §3.1).
                    moved_center, drift = fitted
                    _, sweep, _ = _sweep_choice(
                        math.atan2(first[1] - center[1], first[0] - center[0]),
                        math.atan2(second[1] - center[1], second[0] - center[0]),
                        direction, bool(raw.get("major", False)))
                    amplification = (1.0 / (1.0 - math.cos(sweep / 2.0))
                                     if sweep < math.pi else 1.0)
                    adjust = adjust + [
                        f"arc {number}: R{radius:.4f} is KEPT and its centre "
                        f"moved {_fmt_gap(drift)} mm to {_fmt_point(moved_center)}, "
                        f"because the ends you gave were up to "
                        f"{_fmt_gap(deviation)} mm "
                        "off that circle and an arc is drawn from "
                        "centre+radius+angles - the ends have to lie on it. "
                        "Moving the centre by the size of that error is the "
                        "smallest change that closes them"
                        + (f"; a circle fitted through the ends AND the arc's "
                           f"midpoint would have moved it {amplification:.0f}x "
                           f"further (~{_fmt_gap(amplification * deviation)} mm), "
                           "because that midpoint is computed from this radius "
                           "rather than measured" if amplification > 2 else "")
                        + "."]
                    center = moved_center
                    first = _project_to_circle(first, center, radius)
                    second = _project_to_circle(second, center, radius)
                else:
                    # THE INPUT CONTRADICTS ITSELF, AND ANSWERING WITH ONE
                    # NUMBER IS THE WORST ANSWER (2026-11-19 report, §3.2). This
                    # branch used to say "pass radius=0.1768 (what the endpoints
                    # say)", and 0.1768 was the circumradius of the three points
                    # - half the chord - i.e. the HALF CIRCLE through the two
                    # ends. Following that advice turned a 90-degree corner into
                    # a 180-degree one: from "the profile will not close" to "it
                    # closes and is the wrong shape", which is harder to find.
                    # Keep the centre or keep the radius; both are real fixes and
                    # they are different arcs, so both are named with their
                    # consequence.
                    drawn_first = _project_to_circle(first, center, radius)
                    drawn_second = _project_to_circle(second, center, radius)
                    moved = (_point_gap(first, drawn_first),
                             _point_gap(second, drawn_second))
                    chord = _point_gap(first, second)
                    if fitted is None:
                        why = (f"The two ends are {_fmt_gap(chord)} mm apart, which "
                               f"is more than the {2 * radius:.4f} mm diameter by "
                               f"more than the {CHORD_TOL:g} mm this build allows "
                               f"for coordinate rounding, so no arc of "
                               f"R{radius:.4f} can join them at all.")
                    else:
                        why = (f"Putting both ends on a R{radius:.4f} circle "
                               f"would move the centre {_fmt_gap(fitted[1])} mm "
                               f"({fitted[1] / radius:.1%} of the radius), which "
                               "is a different arc, not rounding.")
                    raise ArgumentRejected(
                        f"Segment {number} (arc) contradicts itself: its ends "
                        f"{_fmt_point(first)} and {_fmt_point(second)} are "
                        f"{_fmt_gap(radials[0])} and {_fmt_gap(radials[1])} mm from "
                        f"the centre {_fmt_point(center)}, while 'radius' says "
                        f"R{radius:.4f}. {why} Drawing it either way would be a "
                        "guess, and at R"
                        f"{radius:.4f} each end lands {_fmt_gap(moved[0])} / "
                        f"{_fmt_gap(moved[1])} mm from where it was given, which "
                        "leaves "
                        "the profile OPEN - and a pad or pocket on an open "
                        "profile builds nothing. Nothing was drawn. Two fixes, "
                        "and they are different arcs:\n"
                        f"  · keep the centre {_fmt_point(center)}: pass "
                        f"radius={max(radials):.4f}, and the arc ends exactly "
                        "where you put them;\n"
                        f"  · keep radius={radius:.4f}: move the ends "
                        f"{moved[0]:.4f} and {moved[1]:.4f} mm onto that circle, "
                        "and the corner keeps its radius and shifts slightly.\n"
                        f"R{chord / 2.0:.4f} - half the chord - is NOT one of "
                        "them: that is the half circle through the two ends, and "
                        "it would turn this corner into a 180-degree one. Every "
                        "arc of the profile is checked this way, so the message "
                        "names the first one that disagrees."
                        + (_centre_mirror_hint(mirror, number, radius, center)
                           if mirror else ""),
                        code="ARC_RADIUS_MISMATCH", stage="validate",
                        modified=False,
                        data={"segment": number,
                              "centre": list(center),
                              "radius_given_mm": radius,
                              "radius_keeping_centre_mm": max(radials),
                              "radius_from_each_end_mm": list(radials),
                              "endpoint_moves_mm": list(moved),
                              "semicircle_radius_mm": chord / 2.0,
                              "centre_move_to_keep_radius_mm": (
                                  fitted[1] if fitted else None),
                              "endpoint_1": list(first),
                              "endpoint_2": list(second)})
        else:
            raise ArgumentRejected(
                f"Segment {number} (arc) needs either start_angle and end_angle "
                "or p1 and p2. Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate")
        if _point_gap(first, second) < 1e-9:
            raise ArgumentRejected(
                f"Segment {number} (arc) starts and ends at {_fmt_point(first)} - "
                "that is a full circle, not an arc; use catia_sketch_circle. "
                "Nothing was drawn.",
                code="DEGENERATE_SEGMENT", stage="validate")
        # WHAT THE ARC WILL ACTUALLY BE, IN NUMBERS (2026-12-06 report, P0-1).
        #
        # `direction` alone cannot place an arc: when the way the caller named is
        # more than half a circle, the shared rule takes the SHORT way instead,
        # and `major=true` is the only way to say the long one was meant. That is
        # documented in this tool's schema ("a direction that would sweep more
        # than half a circle is reversed AND THE REPLY SAYS SO") - but
        # catia_sketch_profile dropped the builder's reply, so neither the
        # reversal nor the swept angle ever reached the caller. The reporter
        # drew the same six arcs as `cw` and as `ccw`, got one geometry from
        # both, and had 7 of one part's 7 outline arcs come out on the wrong side
        # of their chords: 1024 mm3 against 1512.6, and two later cuts then had
        # no material to remove.
        #
        # So the choice is computed here, from the endpoints that will be drawn,
        # and the profile echoes it per arc.
        first_angle = math.atan2(first[1] - center[1], first[0] - center[0])
        second_angle = math.atan2(second[1] - center[1], second[0] - center[0])
        chosen_start, chosen_sweep, chosen_ccw = _sweep_choice(
            first_angle, second_angle, direction,
            bool(raw.get("major", False)))
        sweep_deg = math.degrees(chosen_sweep)
        # The arc's own midpoint: the one number that says which side of the
        # chord it bulges to. Same expression _draw_arc reports on its own.
        apex = [center[0] + radius * math.cos(chosen_start + chosen_sweep / 2.0),
                center[1] + radius * math.sin(chosen_start + chosen_sweep / 2.0)]
        return {"kind": "arc", "center": center, "radius": radius,
                "start_angle": start_angle, "end_angle": end_angle,
                "direction": direction, "major": bool(raw.get("major", False)),
                "start": first, "end": second, "adjust": adjust,
                "sweep_deg": sweep_deg,
                "apex": apex,
                "chosen_ccw": chosen_ccw,
                # Asked one way, drawn the other: the short way won.
                "reversed_direction": chosen_ccw == (direction == "cw"),
                # WHETHER THE DIRECTION WAS ASKED FOR AT ALL (2026-12-11 report,
                # Q5). The default is ccw, so "not reversed" and "no direction
                # given" are different facts: a source table that gives
                # centre + ends + a dir symbol and omits `direction` was being
                # refused for a direction it never stated, while the rule it hit
                # was the one that would have drawn the short arc anyway.
                "direction_given": raw.get("direction") is not None}

    @staticmethod
    def _reversed_arcs(plan: list[dict[str, Any]]) -> list[tuple[int, dict]]:
        """Arcs whose STATED direction cannot be the one drawn.

        Split out of `_draw_profile` so the rule can be tested without CATIA, and
        so the one question it answers is written in one place:

        * `reversed_direction` - the short-arc rule drew the other way round;
        * `direction_given` - the caller actually stated a direction.

        Both are needed (2026-12-11 report, Q5). Without the first there is
        nothing to complain about; without the second the complaint is about a
        default the caller never wrote. A segment list that gives centre + ends
        and no `direction` was being refused for asking ccw, while the rule it
        hit would have drawn the short arc anyway - 5 of 18 segments in the
        report's S06, a whole profile not drawn, and the direction recomputed by
        hand to get past it.
        """
        return [
            (index, segment) for index, segment in enumerate(plan, start=1)
            if segment.get("kind") == "arc"
            and segment.get("reversed_direction")
            and segment.get("direction_given")]

    def _draw_text(self, args: dict[str, Any]) -> str:
        """Text as strokes, from a font that is in the box rather than in CATIA.

        ``Factory2D`` has no ``CreateText`` (37 members, measured on B30
        2026-11-10), so a glyph can only arrive as geometry. ``_draw_strokes``
        already takes a whole outline; what this adds is the outlines, and it is
        pure arithmetic - no COM is touched until the strokes are handed over, so
        a string with nothing drawable in it fails before anything is drawn.

        The font is single-line on purpose: a groove a fraction of a millimetre
        deep cannot resolve two walls of one stem, so an outline face would come
        out as one ragged slot. See ``catia_mcp.fonts`` for the licence text.
        """
        self._ensure_sketch_open()
        raw = args.get("text")
        if not isinstance(raw, str) or not raw.strip():
            raise ArgumentRejected(
                'catia_text_strokes needs some text, e.g. {"text": "CATIA"}. '
                "Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate",
            )
        height = float(args.get("height", 10.0))
        if height <= 0:
            raise ArgumentRejected(
                f"height must be positive; got {height:g}. It is the CAP HEIGHT "
                "in millimetres (an H), not the width of the text. Nothing was "
                "drawn.",
                code="BAD_ARGUMENT", stage="validate",
            )
        origin = args.get("origin")
        if origin is None:
            origin = [0.0, 0.0]
        if not isinstance(origin, (list, tuple)) or len(origin) != 2:
            raise ArgumentRejected(
                "origin must be an [x, y] pair in the sketch's own mm; got "
                f"{origin!r}. Nothing was drawn.",
                code="BAD_ARGUMENT", stage="validate",
            )
        spacing = args.get("spacing")
        line_spacing = args.get("line_spacing")
        # WHICH FACE WRITES IT. Hershey simplex is the face this tool was built
        # for: single-line, one stroke per stem, which is what a sub-millimetre
        # groove can resolve. It covers ASCII 32-126 and nothing else. A string
        # carrying ANY character outside that goes to a real font IN ONE PIECE -
        # mixing the two inside one string would give two cap heights and two
        # looks in one line, which is worse than either face alone.
        font_path = args.get("font_path")
        forced_outline = bool(args.get("outline"))
        wants_font = (forced_outline or bool(font_path)
                      or any(char != "\n" and not has_glyph(char)
                             for char in raw))
        if wants_font:
            result = text_to_outlines(
                raw,
                height_mm=height,
                font_path=None if font_path is None else str(font_path),
                spacing_mm=None if spacing is None else float(spacing),
                origin=(float(origin[0]), float(origin[1])),
                line_spacing_mm=(None if line_spacing is None
                                 else float(line_spacing)),
            )
            source_kind = "text-outline"
        else:
            result = text_to_strokes(
                raw,
                height_mm=height,
                spacing_mm=None if spacing is None else float(spacing),
                origin=(float(origin[0]), float(origin[1])),
                line_spacing_mm=(None if line_spacing is None
                                 else float(line_spacing)),
            )
            source_kind = "text"
        if not result.strokes:
            named = (", ".join(repr(char) for char in result.missing)
                     if result.missing else "every character")
            if wants_font:
                raise PreconditionRejected(
                    f"Not one character of {raw!r} has an outline in "
                    f"{result.source or 'the font'} ({named}). Nothing was "
                    "drawn - a placeholder box would engrave as something you "
                    "did not ask for.",
                    code="TEXT_NO_GLYPHS", stage="execute", modified=False,
                    next_actions=[
                        "Name a font that covers this script: "
                        "catia_text_strokes(font_path='C:/Windows/Fonts/"
                        "simhei.ttf')",
                        "Or build the outlines yourself and hand them to "
                        "catia_sketch_strokes",
                    ],
                )
            raise PreconditionRejected(
                f"Not one character of {raw!r} has a glyph in this font "
                f"({named}). The face is Hershey simplex: ASCII 32-126 only, no "
                "CJK and no accented letters. Nothing was drawn - a placeholder "
                "box would engrave as something you did not ask for. Available: "
                f"{font_charset()}",
                code="TEXT_NO_GLYPHS", stage="execute", modified=False,
                next_actions=[
                    "Write the text in ASCII letters, digits and punctuation",
                    "For any other script pass font_path (or nothing - a system "
                    "CJK font is found automatically) and the letters come from "
                    "that font's OUTLINES: closed contours instead of single "
                    "lines",
                ],
            )

        # THE BOX THE TEXT ACTUALLY OCCUPIES, always - not only with
        # include_points. The 2026-11-12 report had to print 36 points and take
        # min/max itself to find out that 32.6 mm of text did not fit a 32 mm
        # pocket, then re-draw the whole sketch at a smaller height. "wide" is
        # the advance, which is not where the ink is.
        box = _stroke_box(result.strokes)
        center_at = args.get("center_at")
        if center_at is not None:
            if (not isinstance(center_at, (list, tuple))
                    or len(center_at) != 2):
                raise ArgumentRejected(
                    "center_at must be an [h, v] pair in the sketch's own mm; got "
                    f"{center_at!r}. Nothing was drawn.", code="BAD_ARGUMENT",
                    stage="validate")
            want = (float(center_at[0]), float(center_at[1]))
            shift_h = want[0] - (box[0] + box[1]) / 2.0
            shift_v = want[1] - (box[2] + box[3]) / 2.0
            result.strokes = [[[point[0] + shift_h, point[1] + shift_v]
                               for point in stroke] for stroke in result.strokes]
            box = (box[0] + shift_h, box[1] + shift_h,
                   box[2] + shift_v, box[3] + shift_v)
            origin_x, origin_y = float(origin[0]) + shift_h, float(origin[1]) + shift_v
        else:
            origin_x, origin_y = float(origin[0]), float(origin[1])

        drawn = envelope_message(self._draw_strokes(
            result.strokes,
            bool(args.get("construction", False)),
            source=source_kind))
        note = (
            f"Text {raw!r}: {result.glyphs} glyph(s) in {result.lines} line(s), "
            f"{len(result.strokes)} stroke(s), {height:g} mm cap height, "
            f"{result.width_mm:.3f} mm wide, baseline at ({origin_x:g}, "
            f"{origin_y:g}) in this sketch's own mm. It occupies h "
            f"{_mm(box[0])}..{_mm(box[1])} and v {_mm(box[2])}..{_mm(box[3])} mm "
            f"(bbox {_mm(box[1] - box[0])} x {_mm(box[3] - box[2])}), centred on "
            f"({_mm((box[0] + box[1]) / 2.0)}, {_mm((box[2] + box[3]) / 2.0)})."
        )
        if result.missing:
            note += (
                f" SKIPPED {len(result.missing)} character(s) with no glyph here: "
                + ", ".join(repr(char) for char in result.missing)
                + " - ASCII 32-126 only, so the text is that much shorter and "
                "nothing was drawn in their place."
            )
        if args.get("structured"):
            payload = {
                "text": raw,
                "strokes": result.strokes,
                "bbox": {"h_min": round(box[0], 4), "h_max": round(box[1], 4),
                         "v_min": round(box[2], 4), "v_max": round(box[3], 4),
                         "width": round(box[1] - box[0], 4),
                         "height": round(box[3] - box[2], 4)},
                "center": [round((box[0] + box[1]) / 2.0, 4),
                           round((box[2] + box[3]) / 2.0, 4)],
                "baseline": [round(origin_x, 4), round(origin_y, 4)],
                "width_mm": round(result.width_mm, 4),
                "cap_height": height,
                "glyphs": result.glyphs,
                "lines": result.lines,
                "missing": list(result.missing),
                "drawn": drawn,
            }
            return success_result(
                "catia_text_strokes",
                f"Text '{raw}' converted to {len(result.strokes)} stroke(s).",
                data=payload,
                modified=bool(args.get("draw")),
            )
        if wants_font:
            closed = sum(1 for stroke in result.strokes
                         if stroke[0] == stroke[-1])
            msg = (
                note
                + f" FROM AN OUTLINE FONT ({result.source}), {closed} closed "
                "contour(s) - NOT single lines. Two consequences, both measured "
                "or argued from the geometry: each stem has two walls, so a "
                f"{0.4:g} mm groove down the middle of one would cut both - "
                "engrave the CONTOUR line, or pad/pocket the letters as a "
                "profile; and an ideograph is taller than the Latin cap height "
                "'height' means (about 1.25x, because it fills the em box), so "
                "the box above is what decides whether it fits. "
                + drawn
                + " catia_close_sketch reports this sketch as a PROFILE, not as "
                "lettering, because closed contours are what it holds."
                + _stroke_data(result.strokes,
                               bool(args.get("include_points", False)))
            )
            return success_result(
                "catia_text_strokes",
                msg,
                data={
                    "text": raw,
                    "source": result.source,
                    "closed_contours": closed,
                    "stroke_count": len(result.strokes),
                    "width_mm": round(result.width_mm, 4),
                    "missing": list(result.missing),
                    "drawn": drawn,
                },
                modified=bool(args.get("draw")),
            )
        msg = (
            note
            + " Hershey simplex, single-line: one stroke per stem, which is what a "
            "sub-millimetre groove can resolve. "
            + drawn
            + " BEFORE ENGRAVING THIS, one measured catch: projecting a glyph and "
            "then engraving the projection can refuse a parameter point. Measured "
            "on B30 2026-11-11 over 12 letters, 9 took the point and 3 ('O', '0', "
            "'D') did not - and the same 'O' passed at 57 % coverage and failed at "
            "81 %. So coverage, not the glyph, is what moves: if the engrave "
            "reports that the curve cannot carry a point, move the text so part of "
            "it runs off the face, or cut a closed letter as two open strokes. The "
            "numbers and what is NOT explained are in catia_diagnose's ceilings."
            + _stroke_data(result.strokes,
                           bool(args.get("include_points", False)))
        )
        return success_result(
            "catia_text_strokes",
            msg,
            data={
                "text": raw,
                "source": "hershey_simplex",
                "stroke_count": len(result.strokes),
                "width_mm": round(result.width_mm, 4),
                "missing": list(result.missing),
                "drawn": drawn,
            },
            modified=bool(args.get("draw")),
        )

    def _draw_rectangle(self, x1: float, y1: float, x2: float, y2: float) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory

        # Create 4 lines forming a closed rectangle
        factory.CreateLine(x1, y1, x2, y1)  # bottom
        factory.CreateLine(x2, y1, x2, y2)  # right
        factory.CreateLine(x2, y2, x1, y2)  # top
        factory.CreateLine(x1, y2, x1, y1)  # left
        for a, b in (((x1, y1), (x2, y1)), ((x2, y1), (x2, y2)),
                     ((x2, y2), (x1, y2)), ((x1, y2), (x1, y1))):
            self._note_ends(a, b)
        self._note_element("rectangle", x1=x1, y1=y1, x2=x2, y2=y2)

        msg = (
            f"Rectangle created from ({x1}, {y1}) to ({x2}, {y2}) mm "
            f"[{abs(x2-x1):.1f} x {abs(y2-y1):.1f} mm]"
        )
        return success_result(
            "catia_sketch_rectangle",
            msg,
            data={"x1": x1, "y1": y1, "x2": x2, "y2": y2, "width": abs(x2 - x1), "height": abs(y2 - y1)},
            modified=True,
        )

    def _draw_centered_rectangle(
        self, cx: float, cy: float, width: float, height: float
    ) -> str:
        hw, hh = width / 2, height / 2
        message = envelope_message(self._draw_rectangle(cx - hw, cy - hh, cx + hw, cy + hh))
        return success_result(
            "catia_sketch_centered_rectangle", message,
            data={"center": [cx, cy], "width": width, "height": height})

    #: CatConstraintType values, measured on B30 2026-11-14 with one fresh sketch
    #: per case (scripts/b30_v0427_probe_radius_clean.py): **7** makes a RADIUS on
    #: a circle and the SEMI-MAJOR on an ellipse, **19** makes the SEMI-MINOR (the
    #: only type that answered 4.5 where the major radius was 9.0). 0 made a Fix,
    #: 10 and 13 made Parallel, and everything else refused.
    #:
    #: The names these produce are CATIA's own - '半径.N' on a Chinese build - so
    #: the reply quotes the path it actually read from part.Parameters instead of
    #: constructing one from a guess.
    #: Named _CST_DIM_* on purpose: _CST_RADIUS already means 14 here (a
    #: two-element distance constraint), and a second class attribute with the
    #: same name silently replaced the first - caught by the 0.3.125 test that
    #: asserts the measured numbers, which is the only reason this did not ship
    #: as "a radius constraint that happens to be a distance".
    _CST_DIM_RADIUS = 7
    _CST_DIM_SEMI_MAJOR = 7
    _CST_DIM_SEMI_MINOR = 19

    def _drive_curve(self, curve: Any, specs: list[tuple[int, str]]) -> str:
        """Make a freshly drawn curve DRIVEN, and name the parameter that drives it.

        The 2026-11-14 report (P0-3) is why this exists, and its evidence is exact:
        7 elliptical sections, a user parameter StemLength, and
        ``catia_set_parameter`` answering "changed: 23.8 -> 30" while
        ``catia_get_inertia`` stayed at 2621.886 mm3. Nothing in the sketch was a
        DIMENSION, so there was nothing for a parameter to drive - the whole
        knowledgeware layer was wired to planes and fillet radii, which do carry
        dimensions, and to nothing else.

        A dimensional constraint is the missing link. Measured on B30 2026-11-14:
        one radius constraint on a circle put
        ``<part>\\零件几何体\\草图.1\\半径.1\\半径`` into ``catia_get_parameters``;
        driving ``Dimension.Value`` from 6 to 11 moved the pad from 1131.0 to
        3801.3 mm3 (= pi*121*10); and a formula on that path made a user parameter
        drive it (BoreR 6 -> 12 gave pi*144*10 = 4523.9 exactly).

        A constraint that cannot be added is REPORTED, not raised: the curve is
        already drawn, so the loss is a parameter, not the geometry - and
        ``catia_sketch_constraint`` can still add one later.
        """
        sketch = self._active_sketch
        if sketch is None:
            return ""
        made: list[str] = []
        failed: list[str] = []
        paths: list[str] = []
        # TWO lookups, not one: with no connection the body lookup raises, and a
        # single try would then discard the part this session already knows -
        # silently turning every parameter path into None.
        part = getattr(self, "_sketch_part", None)
        if part is None:
            try:
                part = self.conn.get_active_part()
            except Exception:  # noqa: BLE001
                part = None
        for kind, label in specs:
            try:
                constraint = sketch.Constraints.AddMonoEltCst(kind, curve)
            except Exception as error:  # noqa: BLE001 - geometry is already drawn
                failed.append(f"{label}: {str(error).splitlines()[0][:70]}")
                continue
            name = str(getattr(constraint, "Name", "") or "?")
            # GIVE IT A NAME THAT SAYS WHAT IT DRIVES. CATIA's own name is
            # '半径.5' for the semi-major and '半径.6' for the semi-minor, so on a
            # 7-section loft the numbers say nothing and the report's author had to
            # read the VALUES back to tell which was which - "从名字看不出哪个是
            # major / minor，只能靠数值大小反推" (2026-11-14 report, N10). A
            # formula bound to the wrong one is silent.
            renamed = self._rename_constraint(constraint, label)
            if renamed:
                name = renamed
            self._remember_drive(name, label)
            try:
                value = float(constraint.Dimension.Value)
                made.append(f"'{name}' = {value:g} mm ({label})")
            except Exception:  # noqa: BLE001 - a non-dimensional constraint
                made.append(f"'{name}' ({label})")
            # READ the real parameter path rather than building it: the suffix is
            # CATIA's localised name ('半径'), and whether the sketch sits under
            # the body or under a feature depends on what consumes it.
            path = self._constraint_parameter_path(
                part, name, str(getattr(sketch, "Name", "") or "") or None)
            if path:
                paths.append(path)
        if not made:
            return (" The curve is drawn, but no dimensional constraint could be "
                    "added (" + "; ".join(failed) + "), so it has no parameter "
                    "yet - catia_sketch_constraint can still add one.")
        text = (" DRIVEN: " + " and ".join(made)
                + " are now dimensional constraints on this curve.")
        if paths:
            text += (" In catia_get_parameters they are "
                     + ", ".join(f"'{path}'" for path in paths[:2])
                     + " - RE-READ that name after a feature consumes the sketch, "
                     "because the sketch then moves under the feature "
                     "('凸台.1\\草图.1\\...').")
        text += (" Change one with catia_set_constraint_value, or attach a user "
                 "parameter to that path with catia_set_formula.")
        if failed:
            text += " Not added: " + "; ".join(failed) + "."
        return text

    #: The name each drive gets, and the key `drives` carries in the reply. ASCII
    #: on purpose: CATIA's own names are localised ('半径'), and a name that
    #: depends on the installed language cannot be written into a formula portably.
    _DRIVE_NAMES = {"radius": ("Radius", "radius"),
                    "semi-major": ("MajorRadius", "major_radius"),
                    "semi-minor": ("MinorRadius", "minor_radius")}

    def _rename_constraint(self, constraint: Any, label: str) -> str | None:
        """Try to rename it; return the name it ACTUALLY has afterwards.

        Whether a Constraint's Name is writable on V5 is not assumed here - it is
        written, read back, and the read-back value is what the reply quotes. If
        the assignment is refused or ignored, CATIA's localised name stays and the
        `drives` field in catia_sketch_get_geometry is what carries the meaning
        instead (it is recorded either way).
        """
        wanted = self._DRIVE_NAMES.get(label, (None, None))[0]
        if not wanted:
            return None
        try:
            index = int(constraint.Name.rsplit(".", 1)[-1])
        except Exception:  # noqa: BLE001 - no numeric suffix: let CATIA number it
            index = 1
        target = f"{wanted}.{index}"
        try:
            constraint.Name = target
        except Exception:  # noqa: BLE001 - read-only name: kept, reported by drives
            return None
        try:
            actual = str(constraint.Name or "")
        except Exception:  # noqa: BLE001
            return None
        return actual if actual.isascii() and actual else None

    @classmethod
    def _drive_from_name(cls, name: str) -> str | None:
        """Read the meaning out of a name this tool wrote (survives a reopen)."""
        for _label, (written, drive) in cls._DRIVE_NAMES.items():
            if name.startswith(written + "."):
                return drive
        return None

    def _remember_drive(self, constraint_name: str, label: str) -> None:
        """Record which meaning this constraint's name has, for this session."""
        drive = self._DRIVE_NAMES.get(label, (None, None))[1]
        if not drive or not constraint_name or constraint_name == "?":
            return
        sketch = self._active_sketch
        key = self._sketch_key(str(getattr(sketch, "Name", ""))) if sketch else "?"
        table = getattr(self, "_constraint_drives", None)
        if table is None:
            table = self._constraint_drives = {}
        table.setdefault(key, {})[constraint_name] = drive

    @staticmethod
    def _constraint_parameter_path(part: Any, constraint_name: str,
                                   sketch_name: str | None = None) -> str | None:
        """The full parameters path of one constraint's value, read not built.

        ``sketch_name`` is what makes this answer about the RIGHT sketch. Every
        sketch in a part names its radius constraint '半径.1', so a search that
        only looks at the constraint name returns the FIRST match in the
        collection - which on the 2026-12-11 report's part was the PREVIOUS
        sketch (`M05_bodyring`) while the circle had just been drawn in
        `M05_core`: the reply published a path that drives another sketch's
        radius, and following it silently changes the wrong sketch.

        So a path that names this sketch wins; with none, the LAST match is
        returned rather than the first, because CATIA appends parameters in
        creation order and the constraint that was just added is at the end. A
        name that is still ambiguous is better than one that is confidently
        wrong, and the caller can see the sketch in the path either way.
        """
        if part is None or not constraint_name or constraint_name == "?":
            return None
        try:
            params = part.Parameters
            count = int(params.Count)
        except Exception:  # noqa: BLE001 - no Parameter collection to ask
            return None
        matches: list[str] = []
        for index in range(1, count + 1):
            try:
                full = str(params.Item(index).Name)
            except Exception:  # noqa: BLE001
                continue
            if constraint_name in full and full.count("\\") >= 3:
                # '<part>\<body>\<sketch>\<constraint>\<dimension>' - the last
                # segment is the dimension itself ('半径'), the one before it the
                # constraint. Anything shorter is the constraint's own '活动' or
                # '模式' flag, which is not a length.
                tail = full.rsplit("\\", 1)[-1]
                if tail in ("活动", "模式", "Activated", "Mode"):
                    continue
                matches.append(full)
        if not matches:
            return None
        if sketch_name:
            marker = "\\" + str(sketch_name) + "\\"
            for full in matches:
                if marker in full:
                    return full
        return matches[-1]

    #: Which of this class's tools carry a semantic check that catia_run_plan can
    #: pre-run (see planner's _semantic_problems). The 2026-11-14 report's 21-step
    #: plan died at step 10 on the major/minor rule below - after nine steps had
    #: already put geometry in the model - while dry_run had answered PLAN_VALID
    #: for that same plan. The rule is declared here, next to the tool that owns
    #: it, so it cannot drift away from what the tool actually enforces.
    PRE_CHECKS = {"catia_sketch_ellipse": "_precheck_ellipse"}

    @classmethod
    def _check_ellipse_axes(cls, major: float, minor: float) -> None:
        """The two rules that make an ellipse an ellipse.

        Shared by catia_sketch_ellipse and by the planner's pre-run, because a
        dry run that answers PLAN_VALID for a plan the tool will refuse is worse
        than no dry run at all - that is exactly what the report hit.
        """
        if major <= 0 or minor <= 0:
            raise ArgumentOutOfRange(
                f"major and minor have to be positive radii in mm; got {major:g} "
                f"and {minor:g}. An ellipse with a zero radius is a line.",
                code="RADIUS_OUT_OF_RANGE", stage="validate")
        if major < minor:
            raise ArgumentRejected(
                f"major ({major:g}) is shorter than minor ({minor:g}); 'major' is "
                "the LONG semi-axis and it sets the direction of the ellipse. Pass "
                f"major={minor:g}, minor={major:g} if that is what you meant.",
                code="BAD_ARGUMENT", stage="validate")

    def _precheck_ellipse(self, args: dict[str, Any]) -> None:
        """Refuse what catia_sketch_ellipse would refuse, without drawing it.

        Returns None when the arguments are usable. Raises the tool's own
        CodedError otherwise, so the dry run reports the same code the real call
        would - a check that invents a new code is a check a caller cannot branch
        on. Missing or non-numeric axes are LEFT to the schema: those are already
        refused before a plan starts, and saying it twice reads as two faults.
        """
        try:
            major = float(args.get("major"))
            minor = float(args.get("minor"))
        except (TypeError, ValueError):
            return
        self._check_ellipse_axes(major, minor)
        if args.get("angle") is not None:
            try:
                float(args.get("angle"))
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'angle' has to be a number of degrees; got "
                    f"{args.get('angle')!r}.", code="BAD_ARGUMENT",
                    stage="validate") from error

    def _draw_circle(self, cx: float, cy: float, radius: float,
                     driven: bool = True) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        curve = factory.CreateClosedCircle(cx, cy, radius)
        import math
        self._profile_closed_curves = getattr(
            self, "_profile_closed_curves", 0) + 1
        self._note_element("circle", cx=cx, cy=cy, radius=radius,
                           sweep_rad=2 * math.pi)
        note = (self._drive_curve(curve, [(self._CST_DIM_RADIUS, "radius")])
                if driven else "")
        msg = f"Circle created at ({cx}, {cy}) with radius {radius} mm{note}"
        return success_result(
            "catia_sketch_circle",
            msg,
            data={"center": [cx, cy], "radius": radius},
            modified=True,
        )

    def _draw_ellipse(self, cx: float, cy: float, major: float, minor: float,
                      angle: float, construction: bool,
                      driven: bool = True) -> str:
        """A full ellipse: ``CreateClosedEllipse`` with the major axis direction.

        Why it is worth a tool: the 2026-11-11 report approximated a slanted handle
        hole with 28 straight segments, so the hole wall was 28 flats and the
        screenshots showed the facets. ``Factory2D`` has both
        ``CreateClosedEllipse(iCenterX, iCenterY, iMajorX, iMajorY, iMajorRadius,
        iMinorRadius)`` and ``CreateEllipse`` with start/end parameters - the
        argument ``(iMajorX, iMajorY)`` is the DIRECTION of the major axis, which is
        why an angle becomes ``(cos, sin)`` rather than being ignored.
        """
        self._ensure_sketch_open()
        try:
            cx, cy = float(cx), float(cy)
            major, minor = float(major), float(minor)
            angle = float(angle or 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"cx, cy, major, minor and angle have to be numbers; got "
                f"{cx!r}, {cy!r}, {major!r}, {minor!r}, {angle!r}.",
                code="BAD_ARGUMENT", stage="validate") from error
        self._check_ellipse_axes(major, minor)

        import math

        factory = self._active_factory
        radians = math.radians(angle)
        ux, uy = math.cos(radians), math.sin(radians)
        curve = factory.CreateClosedEllipse(cx, cy, ux, uy, major, minor)
        if construction:
            try:
                curve.Construction = True
            except Exception:  # noqa: BLE001 - drawn solid is better than nothing
                pass
        self._profile_closed_curves = getattr(
            self, "_profile_closed_curves", 0) + (0 if construction else 1)
        # Arc length of an ellipse is not elementary; the note keeps the axes so a
        # later caller can re-derive it instead of trusting a rounded number.
        self._note_element("ellipse", cx=cx, cy=cy, major=major, minor=minor,
                           angle=angle, construction=construction)
        where = " as construction geometry" if construction else ""
        note = ""
        if driven and not construction:
            note = self._drive_curve(
                curve, [(self._CST_DIM_SEMI_MAJOR, "semi-major"),
                        (self._CST_DIM_SEMI_MINOR, "semi-minor")])
        elif driven:
            note = (" Construction geometry carries no dimension here, so this "
                    "ellipse is not driven.")
        msg = (f"Ellipse created at ({cx:g}, {cy:g}){where}: semi-major {major:g} mm "
               f"along {angle:g} deg from +X, semi-minor {minor:g} mm. One curve, "
               "not a polyline - a hole cut from it has one smooth wall."
               + note)
        return success_result(
            "catia_sketch_ellipse",
            msg,
            data={"center": [cx, cy], "major": major, "minor": minor, "angle_deg": angle},
            modified=True,
        )

    def _draw_arc(
        self, cx: float, cy: float, radius: float,
        start_angle: float | None = None, end_angle: float | None = None,
        p1: list[float] | None = None, p2: list[float] | None = None,
        direction: str = "ccw", major: bool = False,
    ) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        import math
        # Factory2D has no CreateArc in CATIA V5 (field-verified against the
        # R20 API reference). An arc is an open circle: CreateCircle takes
        # optional start/end parameters in radians that leave it open.
        notes: list[str] = []
        angle_form = False
        if p1 is not None or p2 is not None:
            if p1 is None or p2 is None:
                raise ArgumentRejected(
                    "catia_sketch_arc needs BOTH p1 and p2 (the two endpoints), "
                    "or start_angle and end_angle. Got only one endpoint."
                )
            a1 = math.atan2(float(p1[1]) - cy, float(p1[0]) - cx)
            a2 = math.atan2(float(p2[1]) - cy, float(p2[0]) - cx)
            # How far each given point is from the circle it is supposed to sit
            # on. A reverse-engineered point list rounds to 0.001 mm, so a
            # radius that does not match its endpoints by more than a few
            # microns is a data error, not noise - and it is invisible once the
            # arc is drawn, because the endpoints move onto the circle.
            off = max(
                abs(math.hypot(float(p1[0]) - cx, float(p1[1]) - cy) - radius),
                abs(math.hypot(float(p2[0]) - cx, float(p2[1]) - cy) - radius),
            )
            if off > 1e-3:
                notes.append(
                    f" WARNING: the endpoints are up to {off:.4f} mm off the "
                    f"R{radius} circle; the arc was drawn on the circle, so its "
                    "ends moved by that much. Check the centre/radius against the "
                    "point pair - this is how a profile ends up with a gap."
                )
            # How far it is to walk counter-clockwise from p1 to p2. Zero means
            # the two points are the same point on the circle, which is a
            # degenerate arc, not a full circle: CreateCircle is the tool for
            # that, and a shaft built on a 0-degree arc fails with "UpdateObject
            # 失败" three steps later (one of the three causes in the 2026-11-01
            # report, §补充 4).
            ccw = (a2 - a1) % (2 * math.pi)
            if ccw < 1e-9:
                raise ArgumentRejected(
                    f"catia_sketch_arc got two endpoints at the same angle "
                    f"({math.degrees(a1):.4f} deg) on the R{radius} circle around "
                    f"({cx}, {cy}), so the arc would sweep nothing. Use "
                    "catia_sketch_circle for a full circle, or move one endpoint.",
                    code="DEGENERATE_ARC")
            # `direction` picks which of the two ways round; `major` says whether
            # a sweep past half a circle is what the caller meant. It defaults to
            # no, because it almost never is: reported 2026-11-01, an arc whose
            # endpoints were 4.39 degrees apart answered "355.6117 degrees
            # counter-clockwise" (1608 mm) and the shaft built on it failed with
            # a bare "UpdateObject 失败" - the caller had said "ccw" without
            # meaning "the long way round", which is what ccw means when the two
            # points are 4 degrees apart.
            chosen_ccw = direction != "cw"
            raw_sweep = ccw if chosen_ccw else (2 * math.pi - ccw)
            # The rule itself lives in _sweep_choice: _plan_segment needs the
            # same answer to find an arc's MIDPOINT (its circle is rebuilt
            # through the two endpoints and that point), and two copies of a
            # short-way rule is exactly how the angle form and the point form
            # drifted apart in the first place.
            start_rad, sweep_rad, chosen_ccw = _sweep_choice(a1, a2, direction, major)
            end_rad = start_rad + sweep_rad
            flipped = ((not major)
                       and raw_sweep > math.pi + DIRECTION_WINS_TOL)
            start_angle = math.degrees(start_rad)
            end_angle = math.degrees(end_rad)
            if flipped:
                notes.append(
                    f" Took the SHORT way round ({math.degrees(sweep_rad):.4f} "
                    f"deg): going {direction} from p1 to p2 the long way is "
                    f"{360 - math.degrees(sweep_rad):.4f} deg. Pass major=true if "
                    "that arc really is more than half a circle.")
            elif abs(sweep_rad - math.pi) <= DIRECTION_WINS_TOL:
                # NEAR-HALF (2026-12-13 report, P0-2). The band is
                # DIRECTION_WINS_TOL, not HALF_CIRCLE_TOL: 6-decimal endpoints
                # put a "half circle" up to 0.006 deg off pi, and the reply has
                # to say which half was drawn for all of that band, or the
                # caller reads "179.9323 deg minor arc" and thinks it was
                # answered. The sweep printed here is the one drawn, not a
                # rounded pi - it ends on the other endpoint.
                notes.append(
                    f" HALF CIRCLE: the two ends are {math.degrees(sweep_rad):.4f} "
                    "deg apart, within half a degree of 180, so the short-arc "
                    "rule has nothing to choose and `direction` decided WHICH "
                    f"half: this is the "
                    f"{'counter-clockwise' if chosen_ccw else 'clockwise'} one "
                    f"from p1 to p2, bulging to "
                    f"{_fmt_point((cx + radius * math.cos(start_rad + sweep_rad / 2), cy + radius * math.sin(start_rad + sweep_rad / 2)))}"
                    ". Pass major=true for the other half.")
        elif start_angle is not None and end_angle is not None:
            start_rad = math.radians(start_angle)
            end_rad = math.radians(end_angle)
            # THE ANGLE FORM USED TO IGNORE direction AND major (0.3.93). The
            # points form has chosen the short way round since 0.3.45, but this
            # branch handed the pair straight to CreateCircle, whose only
            # requirement is start < end - so (90, 0) silently became the 270
            # degree arc instead of the 90 degree one, and `major` changed
            # nothing. Reported 2026-11-10: "I ask for 90 degrees and keep
            # getting 270". Same rule as the points form, and it says so.
            first_rad, second_rad = start_rad, end_rad
            span = (second_rad - first_rad) % (2 * math.pi)
            if span < 1e-9:
                raise ArgumentRejected(
                    f"catia_sketch_arc got start_angle {start_angle:g} and "
                    f"end_angle {end_angle:g}, which are the same point on the "
                    "circle, so the arc would sweep nothing. Use "
                    "catia_sketch_circle for a full circle.",
                    code="DEGENERATE_ARC")
            # ONE RULE, NOT TWO (2026-11-23). This branch carried its own copy of
            # the short-way rule, and the copy is where the 180-degree flip went
            # wrong on the point form - the same expression, one tolerance apart.
            # Both forms now call _sweep_choice, so a half circle is a half
            # circle from either way of naming it.
            raw_sweep = span if direction != "cw" else (2 * math.pi - span)
            start_rad, sweep, ccw_wanted = _sweep_choice(
                first_rad, second_rad, direction, major)
            end_rad = start_rad + sweep
            if not major and raw_sweep > math.pi + DIRECTION_WINS_TOL:
                notes.append(
                    f" Took the SHORT way round ({math.degrees(sweep):.4f} deg) "
                    f"between {start_angle:g} and {end_angle:g} deg: walking "
                    f"{direction} from the first angle to the second is "
                    f"{360 - math.degrees(sweep):.4f} deg. Pass major=true if that "
                    "arc really is more than half a circle.")
            elif abs(sweep - math.pi) <= DIRECTION_WINS_TOL:
                # Same near-half band as the points form: 6-decimal angles put a
                # "half circle" up to 0.006 deg off pi, and the reply must name
                # the half for the whole band (2026-12-13 report, P0-2).
                notes.append(
                    f" HALF CIRCLE: the two angles are {math.degrees(sweep):.4f} "
                    "deg apart, within half a degree of 180, so `direction` "
                    "decided WHICH half: this is the "
                    f"{'counter-clockwise' if ccw_wanted else 'clockwise'} one, "
                    "bulging to "
                    f"{_fmt_point((cx + radius * math.cos(start_rad + sweep / 2), cy + radius * math.sin(start_rad + sweep / 2)))}"
                    ". The other direction gives the other half.")
            # THE REPLY DESCRIBED A PAIR THAT IS NOT AN ARC (0.3.95). It said
            # "from 90 deg to 0 deg - swept 90 counter-clockwise", and 90 -> 0
            # is clockwise; the two clauses contradicted each other in the same
            # sentence, while the geometry was right (reported 2026-11-10, P2-1).
            # The direction now comes from the arc that was actually drawn.
            angle_form = True
            angle_direction = ("counter-clockwise" if ccw_wanted else "clockwise")
            angle_from, angle_to = start_angle, end_angle
        else:
            raise ArgumentRejected(
                "catia_sketch_arc needs either start_angle and end_angle, or p1 "
                "and p2."
            )

        # CreateCircle requires endParam strictly greater than startParam;
        # normalize sweeps that wrap past 0 degrees.
        while end_rad <= start_rad:
            end_rad += 2 * math.pi
        factory.CreateCircle(cx, cy, radius, start_rad, end_rad)
        sweep = math.degrees(end_rad - start_rad)
        swept = (f"{sweep:.0f}deg MAJOR arc (more than a half circle)"
                 if sweep > 180.5 else
                 "180deg half circle" if abs(sweep - 180) <= 0.5 else
                 "minor arc")
        # CATIA stores an arc as a start angle plus a counter-clockwise sweep, so
        # a clockwise request is written as the SAME points in the reverse order.
        # The reply used to describe the stored form only ("from -105.1 to -68.8,
        # swept 36.3 counter-clockwise") and then add a bracket apologising for
        # it, which reads as "the endpoints were swapped" to anything that
        # stitches a profile by order (reported 2026-11-06, P3-7). Say both.
        if angle_form:
            span = (f"from {angle_from:g}° {angle_direction} to {angle_to:g}°")
        elif direction == "cw" and p1 is not None:
            span = (f"from p1 ({p1[0]:g}, {p1[1]:g}) to p2 ({p2[0]:g}, {p2[1]:g}), "
                    f"which is clockwise from p1 to p2, {abs(sweep):.4f}° (stored "
                    f"as {end_angle:.4f}° -> {start_angle:.4f}°, swept "
                    f"{abs(sweep):.4f}° counter-clockwise - the same arc)")
        else:
            span = (f"from {start_angle:.4f}° to {end_angle:.4f}° - swept "
                    f"{sweep:.4f}° counter-clockwise")
        # Remember the arc's own ends, computed from the numbers we were given.
        # Automation cannot read a Point2D's coordinates back on this build
        # (GetCoordinates needs a by-ref array it never fills), so this is the
        # only place the exact endpoint survives - and it is the number that
        # explains a pad failure caused by a 3.5 um gap.
        #
        # BEFORE the return, and that is the fix: these two calls used to sit
        # AFTER it, so they had not run once since they were written. An arc
        # therefore entered no drawing record at all - its ends were missing from
        # the endpoint pairing (a six-arc outline paired only its lines), the
        # profile echo counted 0 arcs, and the rebuild path had nothing to
        # replay. Found while fixing the spline ends the 2026-11-08 report called
        # missing (P1-1); same class, one function away, and no test looked.
        self._note_ends(
            (cx + radius * math.cos(start_rad), cy + radius * math.sin(start_rad)),
            (cx + radius * math.cos(end_rad), cy + radius * math.sin(end_rad)),
        )
        self._note_element("arc", cx=cx, cy=cy, radius=radius,
                           start_rad=start_rad, sweep_rad=end_rad - start_rad)
        # THE MIDPOINT, ALWAYS (2026-11-23 report, P0-1 suggestion 3). A swept
        # angle of 180 says nothing about WHICH semicircle was drawn, and the
        # report's reader had no way to tell from the reply - it took a volume
        # comparison of the finished part to find three caps inside out. The
        # point halfway round is the one number that answers "which side does
        # this bulge to", and it is already computed here.
        middle = (cx + radius * math.cos(start_rad + (end_rad - start_rad) / 2),
                  cy + radius * math.sin(start_rad + (end_rad - start_rad) / 2))
        msg = (
            f"Arc created at ({cx}, {cy}), radius={radius} mm, "
            f"{span} ({swept}), arc length "
            f"{radius * math.radians(abs(sweep)):.4f} mm, bulge apex "
            f"{_fmt_point(middle)}"
            + "".join(notes)
        )
        return success_result(
            "catia_sketch_arc",
            msg,
            data={"center": [cx, cy], "radius": radius, "sweep_deg": sweep},
            modified=True,
        )

    def _draw_spline(self, points: list[list[float]] | None = None,
                     closed: bool = False, control_points: Any = None,
                     degree: Any = None, knots: Any = None,
                     weights: Any = None, samples: Any = None,
                     tolerance: Any = None,
                     echo_points: bool = True,
                     structured: bool = False,
                     max_segment_mm: Any = None) -> Any:
        if control_points is not None:
            if points:
                # THE MISTAKE THIS PARAMETER EXISTS TO PREVENT, and it is not
                # silent: 2026-11-17 report, P06 4 control points used as
                # interpolation points gave +0.9105 % volume and P05 +4.20 %,
                # against -0.00105 % / -0.00027 % for sampled points of the same
                # curves. Accepting both would leave the caller believing the
                # numbers he passed are the curve he asked for.
                raise ArgumentRejected(
                    "Both 'points' and 'control_points' were given. They are "
                    "different things: 'points' are interpolated THROUGH, "
                    "'control_points' define a B-spline that the curve only "
                    "approaches. Passing control points as 'points' is the "
                    "documented failure mode - measured 2026-11-17, a 3-point "
                    "quadratic Beziers' control point sat 7.37 mm off the curve, "
                    "and the two P05 lobes came out +4.20 % in volume. Pass "
                    "'control_points' (with 'degree' / 'knots') and let this "
                    "tool sample the curve, or pass 'points' alone. Nothing was "
                    "created.",
                    code="CONTROL_POINTS_AND_POINTS", stage="validate",
                    modified=False)
            return self._draw_control_spline(control_points, degree, knots,
                                             weights, samples, tolerance, closed,
                                             structured)
        if not points:
            raise ArgumentRejected(
                "catia_sketch_spline needs 'points' (interpolation points) or "
                "'control_points' (a B-spline definition). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        self._ensure_sketch_open()
        factory = self._active_factory

        # DENSIFY BEFORE DRAWING (2026-12-11 report, P1-3). CATIA interpolates
        # through the points it is given and decides everything BETWEEN them
        # itself: an 11-point section from a spec table came out at 99.796 mm2
        # against 91.60 mm2 for the same points under a natural cubic spline, a
        # +10.9 % volume error on the part - with 12 faces / 30 edges / 20
        # vertices all correct, so no topology check could see it. Sampling the
        # curve the caller means every max_segment_mm and drawing THAT took the
        # same part to -0.211 % / +0.091 % in the report's own run.
        densify_note = ""
        if max_segment_mm is not None:
            try:
                dense = interpolate.densify(points, float(max_segment_mm))
            except interpolate.InterpolationRefused as refusal:
                raise ArgumentRejected(
                    f"catia_sketch_spline(max_segment_mm=...) refused before "
                    f"drawing anything: {refusal}",
                    code=refusal.code, stage="validate", modified=False) from refusal
            points = [[float(x), float(y)] for x, y in dense["points"]]
            densify_note = (
                f" DENSIFIED: {dense['input_points']} interpolation point(s) -> "
                f"{dense['output_points']} along the natural cubic spline through "
                f"them, {dense['chord_mm']:.4f} mm of chord at "
                f"{dense['spacing_mm']:.4f} mm spacing, so CATIA is no longer free "
                "to choose the shape between your points.")

        # Closing the spline by appending a LINE back to the start produces two
        # entities, and a multi-entity outline cannot be used as a loft section
        # (CATIA accepts it in AddSectionToLoft and then fails at update). A
        # closed spline has to repeat its first point instead, so the result is
        # one continuous curve.
        control = [list(p) for p in points]
        if closed and len(control) >= 3:
            control.append(list(control[0]))
        # Factory2D.CreateSpline expects an array of 2D points.
        spline_pts = [factory.CreatePoint(p[0], p[1]) for p in control]
        spline = factory.CreateSpline(spline_pts)

        import math
        # Over the CONTROL list, so a closed spline includes its closing segment:
        # counting only the points that were passed in made a 4-sided closed
        # spline report three sides (18 mm instead of 24 mm, reported 2026-11-09).
        chord = sum(math.hypot(control[i + 1][0] - control[i][0],
                               control[i + 1][1] - control[i][1])
                    for i in range(len(control) - 1))
        # The control points themselves, not just how many there were. Without
        # them a spline is the ONE closed profile the rebuild path cannot replay -
        # and since 0.3.77 makes "one closed spline" the shape a loft section has
        # to be, the most common pad/pocket mistake (wrong direction) cost the
        # caller the whole section: CATIA takes the sketch with the rollback and
        # nothing could put it back (reported 2026-11-08, M3).
        self._note_element("spline", points=len(points), chord=chord,
                           pts=[[float(p[0]), float(p[1])] for p in points],
                           closed=bool(closed))
        # The two ends of the curve, for the endpoint pairing at close time. They
        # were never recorded, so a profile made of one spline plus lines was
        # paired only among the LINES: the spline's own ends stayed unmatched and
        # catia_close_sketch called a closed outline open, with a 29 mm "gap"
        # between two points that were the same numbers (reported 2026-11-08,
        # P1-1: "structured=true 的 breaks[] 恰恰是最可信的判据"). A closed
        # spline repeats its first point, so both ends are the same coordinate
        # and pair with each other - which is also correct: it has no free end.
        if closed and len(control) > len(points):
            self._profile_closed_curves = getattr(
                self, "_profile_closed_curves", 0) + 1
        self._note_ends((float(control[0][0]), float(control[0][1])),
                        (float(control[-1][0]), float(control[-1][1])))
        pts_str = (", ".join(f"({p[0]}, {p[1]})" for p in points)
                   if echo_points else "")
        closed_note = ""
        if densify_note:
            closed_note += densify_note
        if closed and len(control) > len(points):
            closed_note = (
                " (closed into a single curve by repeating the first point - this is "
                "NOT a periodic spline: the tangent does not match across the seam, "
                "so the curve can overshoot at the closure, and a project + split + "
                "thick_surface chain built on it can leave a zero-volume sliver that "
                "both bounding-box routes will then measure. Reported 2026-10-29, §8: "
                "an 81-point aerofoil closed this way left a 12.75 mm degenerate edge "
                "beyond every source surface, with the solid volume correct to "
                "+0.085 %. If the envelope is part of the specification, measure it "
                "after the solid exists, not before.)"
                " WHY THERE IS NO periodic OPTION HERE: the sketch spline object "
                "('Spline2D', 46 members on B30) exposes IsPeriodic / Period / "
                "Continuity as READ-ONLY and has no SetClosing, so a sketch spline "
                "cannot be closed any other way (measured 2026-11-10). "
                "catia_gsd_spline(closed=true) CAN: HybridShapeSpline.SetClosing(1) "
                "closes a 3D spline properly - 61.2161 mm open vs 77.8649 mm closed "
                "on four 20x15 rectangle corners - so use that when the curve has to "
                "be genuinely closed (a sweep guide, a loft section)."
            )
        # THE POINTS STAY, and nothing said so: CreateSpline takes point OBJECTS,
        # so every control point is also a sketch element. Measured on B30
        # 2026-11-15 - a 4-point closed spline leaves 5 point elements (the repeat
        # included) beside the spline, and GeometricElements has no Remove
        # ('<unknown>.Remove'), so they cannot be swept up afterwards. They are
        # not profile geometry: catia_sketch_get_geometry collapses them and pad /
        # loft read the one curve. A 110-point import therefore shows 113
        # elements, which looked like a bug in the first 0.3.135 acceptance run.
        self._last_spline_points = len(control)
        # The Spline2D itself, for callers that need to MEASURE the curve rather
        # than read its description: a point's distance to a Spline2D inside a
        # sketch is a real measurable (B30 2026-11-15), and it is the only way to
        # say how far a converted outline strayed from the polyline it replaced.
        self._last_drawn_spline = spline
        # The point-element paragraph is dropped when the caller is a tool that
        # will write its own summary: 0.3.146's control-point path puts its two
        # error numbers FIRST, because run_plan truncates a step's result and the
        # 2026-11-18 report found the numbers cut off exactly there (R2).
        note = "" if not echo_points else (
            f" The sketch also holds {len(control)} point element(s) "
            "(点.N): CATIA's 2D spline is DEFINED through point objects, so "
            "they are part of the sketch and the collection has no Remove "
            "(measured 2026-11-15). They are not profile geometry - "
            "catia_sketch_get_geometry collapses them, and pad / loft read "
            "the one curve.")
        return (f"Spline created through {len(points)} points"
                + (f": {pts_str}" if echo_points else "")
                + closed_note + note)

    def _draw_control_spline(self, control: Any, degree: Any, knots: Any,
                             weights: Any, samples: Any, tolerance: Any,
                             closed: bool, structured: bool = False) -> Any:
        """A control-point B-spline, drawn as the interpolating spline CATIA takes.

        WHY IT IS SAMPLED AND NOT HANDED OVER: measured on B30 2026-11-18 (probe
        v0454), the sketch spline object ('Spline2D', 46 members) answers nothing
        about degree, knots or control points, `Factory2D.CreateSpline` takes
        point objects to pass THROUGH, and no other sketch-spline constructor
        exists. So the exact curve is evaluated here and the sketch spline is
        drawn through its samples - and the reply carries BOTH errors, because
        they are not the same number:

          * the sampling error (exact curve to the sample polyline) - arithmetic,
          * the drawn error (exact curve to the curve CATIA actually drew) -
            measured in the session, point by point.

        A reply that printed the first as if it were the second would be the
        proxy-quantity mistake of 0.3.141.
        """
        try:
            points, degree = nurbs.check_control_points(control, degree)
        except ArgumentRejected as error:
            # nurbs refuses in the same envelope, but a caller has to be told
            # that nothing was created - the refusal happens before the sketch
            # is touched, and "invalid arguments" alone does not say that.
            raise ArgumentRejected(
                f"{error}. Nothing was created.", code=error.code,
                stage="validate", modified=False) from error
        except ValueError as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False) from error
        if closed:
            # A B-spline closes by repeating its first control point as the last
            # one, which keeps the parameterisation honest. Repeating the first
            # SAMPLE would close a different curve: the seam tangent is then the
            # interpolation's, not the B-spline's.
            raise ArgumentRejected(
                "closed=true cannot be combined with 'control_points'. A closed "
                "B-spline is made by repeating the first control point as the "
                "last one (and using knots that keep the ends clamped), so the "
                "seam is part of the definition instead of being drawn across "
                "it afterwards. Draw it that way, or drop 'control_points' and "
                "pass an explicit closed outline. Nothing was created.",
                code="CLOSED_CONTROL_SPLINE", stage="validate", modified=False)
        try:
            knot_vector = (nurbs.check_knots(knots, len(points), degree) if knots
                           else nurbs.clamped_knots(len(points), degree))
        except ArgumentRejected as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.", code=error.code,
                stage="validate", modified=False) from error
        except (ValueError, TypeError) as error:
            raise ArgumentRejected(
                f"{error}. Nothing was created.",
                code="BAD_KNOTS", stage="validate", modified=False) from error
        weight_list = None
        if weights is not None:
            try:
                weight_list = [float(value) for value in weights]
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'weights' is not a list of numbers: {weights!r}. Nothing "
                    "was created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False) from error
            if len(weight_list) != len(points):
                raise ArgumentRejected(
                    f"'weights' has {len(weight_list)} value(s) for "
                    f"{len(points)} control point(s); one per control point is "
                    "required. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if any(value <= 0 for value in weight_list):
                raise ArgumentRejected(
                    "'weights' must all be positive - a zero or negative weight "
                    f"is not a rational curve ({weight_list}). Nothing was "
                    "created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False)

        goal = DEFAULT_SAMPLING_TOLERANCE_MM if tolerance is None else float(tolerance)
        if samples is not None:
            try:
                per_span = int(samples)
            except (TypeError, ValueError) as error:
                raise ArgumentRejected(
                    f"'samples' is {samples!r}, which is not an integer count of "
                    "intervals per span. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate",
                    modified=False) from error
            if per_span < 1:
                raise ArgumentRejected(
                    "'samples' is the number of intervals PER SPAN and must be at "
                    f"least 1, got {per_span}. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            deviation = nurbs.polyline_deviation(points, degree, knot_vector,
                                                 weight_list, per_span)
            # No cap was applied: the count is the caller's, so when the
            # tolerance is missed, that count is what missed it.
            fit = {"per_span": per_span, "deviation_mm": deviation,
                   "tolerance_mm": goal, "met": deviation <= goal,
                   "capped": False}
        else:
            fit = nurbs.fit_samples(points, degree, knot_vector, weight_list,
                                    tolerance=goal, limit=MAX_SAMPLES_PER_SPAN)

        sample_points = nurbs.sample(points, degree, knot_vector, weight_list,
                                     fit["per_span"])
        text = self._draw_spline([list(point) for point in sample_points], False,
                                 echo_points=False)

        # Check points BETWEEN the samples: on them the drawn curve and the exact
        # curve coincide by construction (the spline passes through every
        # sample), so a reading taken at a sample would be 0.0000 mm whatever the
        # shape of the drawn curve.
        check_curves: list[tuple[float, float]] = []
        segments = nurbs.spans(len(points), degree) * int(fit["per_span"])
        low, high = knot_vector[degree], knot_vector[len(points)]
        stride = max(1, segments // 16)
        for index in range(0, segments, stride):
            u = low + (high - low) * (index + 0.5) / segments
            check_curves.append(nurbs.evaluate(points, degree, u, knot_vector,
                                               weight_list))
        measured = self._measure_drawn_curve(check_curves)

        spans_count = nurbs.spans(len(points), degree)
        # THE NUMBERS COME FIRST. A plan truncates a step's result at 600 chars,
        # and the 2026-11-18 acceptance report found exactly the two new error
        # numbers cut off there (R2): the readout that makes this tool worth
        # using was the part nobody could see from a plan.
        if measured["max_mm"] is None:
            drawn_head = ("and the curve CATIA drew could not be measured here, "
                          "so no bound is claimed for it")
            drawn_tail = (f" THE DRAWN CURVE could not be measured ("
                          + (measured["why"] or "no reason given")
                          + "); the number above is the sampling error only.")
        else:
            drawn_head = (f"the curve CATIA drew stays within "
                          f"{measured['max_mm']:.4f} mm of it over "
                          f"{measured['checked']} check point(s)")
            drawn_tail = (f" MEASURED ON THE CURVE THAT WAS ACTUALLY DRAWN: "
                          f"{measured['checked']} point(s) between the samples, "
                          f"worst {measured['max_mm']:.4f} mm"
                          + (f" ({measured['failed']} reading(s) failed)" if
                             measured["failed"] else "") + ".")
        head = (f" {spans_count} span(s), degree {degree}, {len(points)} control "
                f"point(s); drawn as ONE spline through {len(sample_points)} "
                f"sample point(s), which stay in the sketch as point elements. "
                f"Sampling error {fit['deviation_mm']:.4f} mm; {drawn_head}.")
        detail = (f" Knots {','.join(f'{value:g}' for value in knot_vector)}"
                  + (" (rational: weights given)" if weight_list else "") + "."
                  + ("" if fit["met"] else
                     (f" The {fit['tolerance_mm']:g} mm tolerance was NOT met: the "
                      f"automatic count stops at {MAX_SAMPLES_PER_SPAN} per span, "
                      "so pass a larger 'samples' and read the reply again."
                      if fit["capped"] else
                      f" The {fit['tolerance_mm']:g} mm tolerance was NOT met by "
                      f"the {fit['per_span']} sample(s) per span this call was "
                      "given - nothing capped it, so ask for more if it "
                      "matters.")))
        # What a finer curve would cost, in the unit the caller pays in: point
        # elements that cannot be removed. Only when it would buy anything.
        finer = nurbs.fit_samples(points, degree, knot_vector, weight_list,
                                  tolerance=goal / 4, limit=256)
        cost = ""
        if finer["per_span"] > fit["per_span"]:
            cost = (f" A {goal / 4:g} mm target would need "
                    f"{spans_count * int(finer['per_span']) + 1} sample point(s) "
                    f"(reaches {finer['deviation_mm']:.4f} mm) - pass "
                    f"tolerance={goal / 4:g} or "
                    f"samples={int(finer['per_span'])} if that is worth the tree.")
        message = text + head + detail + drawn_tail + cost
        if not structured:
            return message
        # THE SAME SENTENCE, PLUS THE NUMBERS AS NUMBERS. The 2026-11-18 report
        # asked for this twice (R2, P3): a gate cannot read "0.0335 mm" out of a
        # sentence without parsing prose, and a number it cannot read is a number
        # it will re-derive - possibly from the wrong one of the two errors.
        return operation_result(
            tool="catia_sketch_spline",
            ok=True,
            code="SPLINE_CREATED",
            message=message,
            modified=True,
            data={
                "mode": "control_points",
                "control_points": len(points),
                "degree": degree,
                "spans": spans_count,
                "knots": [round(float(value), 6) for value in knot_vector],
                "rational": bool(weight_list),
                "sample_points_written": len(sample_points),
                "sampling_error_mm": round(float(fit["deviation_mm"]), 6),
                "sampling_tolerance_mm": goal,
                "sampling_tolerance_met": bool(fit["met"]),
                # WHY it was not met, when it was not. `false` above is a fact
                # about the polyline that was written; on its own it reads as
                # "this curve cannot be drawn to 0.03 mm", which is not what a
                # capped fit measured (2026-11-18 report, P4).
                "sampling_limited_by": _limited_by(fit),
                "drawn_error_mm": (None if measured["max_mm"] is None else
                                   round(float(measured["max_mm"]), 6)),
                "drawn_error_state": ("measured" if measured["max_mm"] is not None
                                      else "unverified"),
                "drawn_error_checked_points": measured["checked"],
                "drawn_error_rejected_mm": measured.get("rejected_mm"),
                "drawn_error_reason": measured["why"] or None,
            },
        )

    def _measure_drawn_curve(self, checks: list[tuple[float, float]]) -> dict[str, Any]:
        """How far the spline this session just drew is from the exact curve.

        ``checks`` are (x, y) in SKETCH coordinates. Each one becomes a real 3D
        point in the body, is measured against the sketch spline itself (not the
        sketch: a sketch's point elements are closer to any point than the curve
        is, and would answer instead), and is deleted again. ``InWorkObject`` is
        put back where it was - inserting a hybrid shape moves it, and the next
        Part Design feature then fails at construction (0.3.120).
        """
        out: dict[str, Any] = {"checked": 0, "max_mm": None, "failed": 0,
                               "why": ""}
        spline = getattr(self, "_last_drawn_spline", None)
        placement = getattr(self, "_last_placement", None)
        part = getattr(self, "_sketch_part", None)
        if spline is None or part is None:
            out["why"] = "the spline object is not reachable from this session"
            return out
        if placement is None:
            out["why"] = ("this sketch's frame is not known (a sketch on a face, "
                          "or on a plane built outside this session)")
            return out
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            spline_ref = part.CreateReferenceFromObject(spline)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
            return out
        try:
            body = self.conn.get_active_part_body()
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
            return out
        factory = part.HybridShapeFactory
        previous = None
        try:
            previous = part.InWorkObject
        except Exception:  # noqa: BLE001 - no InWorkObject to restore
            previous = None
        made: list[Any] = []
        readings: list[float] = []
        places: list[list[float]] = []
        try:
            part.InWorkObject = body
            for x, y in checks:
                where = point_world(placement, x, y)
                if where is None:
                    continue
                point = factory.AddNewPointCoord(float(where[0]), float(where[1]),
                                                 float(where[2]))
                body.InsertHybridShape(point)
                part.UpdateObject(point)
                made.append(point)
                places.append([float(c) for c in where])
                readings.append(float(spa.GetMeasurable(
                    part.CreateReferenceFromObject(point)).GetMinimumDistance(spline_ref)))
        except Exception as error:  # noqa: BLE001 - reported, not raised
            out["why"] = str(error).splitlines()[0][:120]
        finally:
            failed = 0
            for point in made:
                try:
                    selection = self.conn.hso
                    selection.Clear()
                    selection.Add(point)
                    selection.Delete()
                except Exception:  # noqa: BLE001 - a probe left in the tree
                    failed += 1
            try:
                selection = self.conn.hso
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass
            if previous is not None:
                try:
                    part.InWorkObject = previous
                except Exception:  # noqa: BLE001 - left on the body
                    pass
            out["failed"] = failed
        if readings:
            out["checked"] = len(readings)
            span = 0.0
            if len(places) > 1:
                span = max(
                    sum((b[i] - a[i]) ** 2 for i in range(3)) ** 0.5
                    for a in places for b in places)
            # NOT `if readings:` for the value: a perfect curve measures 0.0000,
            # and a truth test would report "not measured" for the best possible
            # answer (the `float(x or -1)` family).
            worst = max(readings)
            # A DEVIATION CANNOT BE BIGGER THAN THE CURVE. The check points span
            # ``span`` mm; a reading larger than that is not a distance from a
            # curve to a point on it, it is a distance to somewhere else - the
            # 2026-11-18 report (P0) got 99 900 mm for a 100 mm radius because the
            # probe points had been mapped with an unnormalised frame. Publishing
            # that as an error bound is worse than publishing nothing: a gate
            # built on it either rejects a correct curve or accepts a wrong one.
            # So the number is replaced by the reason, and the guard is a
            # measurement (the spread of the probes), not a threshold on trust.
            if worst > span > 0:
                out["max_mm"] = None
                out["rejected_mm"] = worst
                out["why"] = (
                    f"the worst reading was {worst:.4f} mm, but the {len(readings)} "
                    f"check point(s) themselves only span {span:.4f} mm - a point "
                    "on the curve cannot be farther away than that, so the probe "
                    "points are not in this sketch's frame and the number is not a "
                    "deviation")
            else:
                out["max_mm"] = worst
        elif not out["why"]:
            out["why"] = "the sketch's frame maps none of the check points"
        return out

    def _draw_point(self, x: float, y: float, construction: bool = False) -> str:
        self._ensure_sketch_open()
        factory = self._active_factory
        point = factory.CreatePoint(x, y)
        self._note_element("point", x=x, y=y)
        # CreatePoint makes a CONSTRUCTION point, and user patterns
        # (AddFeatureToLocatePositions) ignore construction geometry - so the
        # default here is real geometry, field-validated on V5R20. The caller can
        # ask for construction, which is what a locator or axis aid usually wants.
        try:
            point.Construction = bool(construction)
        except Exception:
            pass
        kind = "Construction point" if construction else "Point"
        return success_result(
            "catia_sketch_point",
            f"{kind} created at ({x}, {y}) mm",
            data={"x": x, "y": y, "construction": bool(construction)},
            modified=True,
        )

    # CatConstraintType values from the R20 automation reference
    # (MecModInterfaces, enum CatConstraintType): Reference=0, Distance=1,
    # On=2, Concentricity=3, Tangency=4, Length=5, Angle=6, PlanarAngle=7,
    # Parallelism=8, AxisParallelism=9, Horizontality=10, Perpendicularity=11,
    # AxisPerpendicularity=12, Verticality=13, Radius=14, Symmetry=15.
    _CST_REFERENCE = 0
    _CST_DISTANCE = 1
    _CST_ON = 2
    _CST_TANGENCY = 4
    _CST_LENGTH = 5
    _CST_ANGLE = 6
    _CST_PARALLELISM = 8
    _CST_HORIZONTALITY = 10
    _CST_PERPENDICULARITY = 11
    _CST_VERTICALITY = 13
    _CST_RADIUS = 14

    def _add_constraint(self, args: dict[str, Any]) -> str:
        self._ensure_sketch_open()
        sketch = self._active_sketch
        constraint_type = args["type"]
        value = args.get("value")
        idx1 = args.get("geometry_index_1")
        idx2 = args.get("geometry_index_2")

        constraints = sketch.Constraints
        geom = sketch.GeometricElements
        part = self.conn.get_active_part()

        # AddMonoEltCst/AddBiEltCst take Reference arguments; passing raw
        # geometry elements raises DISP_E_TYPEMISMATCH (field-verified).
        def _ref(index: int, label: str) -> Any:
            if index < 1 or index > geom.Count:
                raise ArgumentOutOfRange(
                    f"{label} is {index}, but this sketch has {geom.Count} "
                    "element(s). Use catia_sketch_get_geometry - it lists the real "
                    "indices."
                )
            element = geom.Item(index)
            if self._is_absolute_axis(element, index):
                # Constraining the absolute axis fails with CATIA's bare
                # "AddMonoEltCst failed" - a message that names neither the axis
                # nor the index. The delete path has refused index 1 for a while;
                # this one did not, so "my first line" (which is index 2) looked
                # broken (measured on B30 2026-11-05: '绝对轴' at 1, '直线.1' at 2).
                raise ArgumentRejected(
                    f"{label} is {index}, which is the sketch's ABSOLUTE AXIS "
                    f"('{element.Name}'), not geometry you drew. The first element "
                    "you draw is index 2. Use the index from "
                    "catia_sketch_get_geometry, where that entry is marked "
                    "absolute_axis: true."
                )
            return part.CreateReferenceFromObject(element)

        # Dimensional constraints (need a geometry reference + value)
        if constraint_type in ("distance", "radius", "angle"):
            if value is None:
                raise ArgumentRejected(f"Constraint type '{constraint_type}' requires a 'value' parameter.")
            if idx1 is None:
                raise ArgumentRejected(f"Constraint type '{constraint_type}' requires 'geometry_index_1'.")

            if constraint_type == "distance" and idx2 is not None:
                cst = constraints.AddBiEltCst(
                    self._CST_DISTANCE,
                    _ref(idx1, "geometry_index_1"),
                    _ref(idx2, "geometry_index_2"))
            elif constraint_type == "distance":
                # A single-element distance is a length dimension in CATIA.
                cst = constraints.AddMonoEltCst(
                    self._CST_LENGTH, _ref(idx1, "geometry_index_1"))
            elif constraint_type == "radius":
                cst = constraints.AddMonoEltCst(
                    self._CST_RADIUS, _ref(idx1, "geometry_index_1"))
            else:  # angle
                if idx2 is None:
                    raise ArgumentRejected("Angle constraint requires 'geometry_index_2'.")
                cst = constraints.AddBiEltCst(
                    self._CST_ANGLE,
                    _ref(idx1, "geometry_index_1"),
                    _ref(idx2, "geometry_index_2"))
            cst.Dimension.Value = value

            unit = "deg" if constraint_type == "angle" else "mm"
            msg = f"{constraint_type.capitalize()} constraint '{cst.Name}' added: {value} {unit}"
            return success_result(
                "catia_sketch_constraint",
                msg,
                data={"name": str(cst.Name), "type": constraint_type, "value": value, "unit": unit},
                modified=True,
            )

        # Geometric constraints (no value needed)
        cst_type_map = {
            "coincidence": self._CST_ON,
            "tangent": self._CST_TANGENCY,
            "perpendicular": self._CST_PERPENDICULARITY,
            "parallel": self._CST_PARALLELISM,
            "horizontal": self._CST_HORIZONTALITY,
            "vertical": self._CST_VERTICALITY,
            "fix": self._CST_REFERENCE,
        }

        cst_code = cst_type_map.get(constraint_type)
        if cst_code is None:
            raise ArgumentRejected(f"Unknown constraint type: {constraint_type}")

        if constraint_type in ("horizontal", "vertical", "fix"):
            if idx1 is None:
                raise ArgumentRejected(f"Constraint '{constraint_type}' requires 'geometry_index_1'.")
            cst = constraints.AddMonoEltCst(
                cst_code, _ref(idx1, "geometry_index_1"))
        else:
            if idx1 is None or idx2 is None:
                raise ArgumentRejected(
                    f"Constraint '{constraint_type}' requires both 'geometry_index_1' and 'geometry_index_2'."
                )
            cst = constraints.AddBiEltCst(
                cst_code,
                _ref(idx1, "geometry_index_1"),
                _ref(idx2, "geometry_index_2"))

        return success_result(
            "catia_sketch_constraint",
            f"{constraint_type.capitalize()} constraint '{cst.Name}' added",
            data={"name": str(cst.Name), "type": constraint_type},
            modified=True,
        )

    def _locate_sketch(self, sketch_name: str | None) -> tuple[Any, str]:
        """(sketch, how-it-was-found) for the read/edit tools.

        Three sources, in order: the name given, the sketch currently open in the
        editor, the last sketch this session created. The old code only knew the
        open one, so a closed sketch - which is every sketch a feature has
        consumed - answered "No active sketch. Use catia_create_sketch first" and
        there was no way back (reported 2026-10-24).
        """
        body = self.conn.get_active_part_body()
        if sketch_name:
            try:
                return body.Sketches.Item(sketch_name), "by name"
            except Exception:
                # A sketch this server rebuilt answers to the name the caller used
                # before the rollback. Part Design resolved that (0.3.31) and the
                # read/edit tools did not, so the same live sketch was readable by
                # catia_pad and unknown to catia_sketch_get_geometry - which is
                # exactly the tool a caller reaches for after a rollback
                # (reported 2026-10-27).
                alias = self._sketch_alias(sketch_name)
                if alias is not None:
                    try:
                        # `alias` is the name it was rebuilt AS; the caller asked
                        # for `sketch_name`. Printing the target twice answered
                        # "by alias '草图.4'" to a request for 草图.3, which reads
                        # as "found 草图.4 by the alias 草图.4" (reported
                        # 2026-11-08, M5).
                        return (body.Sketches.Item(alias),
                                f"by alias '{sketch_name}' -> '{alias}'")
                    except Exception:  # noqa: BLE001 - fall through to the error
                        pass
                names = self._sketch_names(body)
                hint = ""
                if alias:
                    hint = (f" '{sketch_name}' was re-created as '{alias}', which "
                            "is no longer in the tree either.")
                raise CodedError(
                    f"No sketch named '{sketch_name}' in the active body. "
                    f"Sketches: {names or 'none'}.{hint}",
                    code="SKETCH_NOT_FOUND",
                    modified=False,
                    next_actions=[
                        "Use one of the names in 'Sketches', or call "
                        "catia_list_features to see them with their aliases; "
                        "nothing was created or edited by this call"
                    ], stage="validate",
                ) from None
        if self._active_sketch is not None:
            return self._active_sketch, "open in the editor"
        remembered = getattr(self.conn, "last_sketch", None)
        if remembered is not None:
            try:
                _ = remembered.Name
                return remembered, "last sketch created in this session"
            except Exception:
                self.conn.last_sketch = None
        names = self._sketch_names(body)
        raise PreconditionRejected(
            "No sketch is open and none was created in this session, so there is "
            "nothing to default to. Pass sketch_name explicitly. Sketches in the "
            f"active body: {names or 'none'}."
        )

    def _sketch_alias(self, sketch_name: str) -> str | None:
        """What this sketch name was re-created as, from the connection's table."""
        resolve = getattr(self.conn, "sketch_alias", None)
        return resolve(sketch_name) if resolve is not None else None

    def _sketch_names(self, body: Any) -> str:
        """The live sketches, with every alias that still resolves to each."""
        try:
            finder = getattr(self.conn, "sketch_aliases_of", None)
            names: list[str] = []
            for i in range(1, body.Sketches.Count + 1):
                live = str(body.Sketches.Item(i).Name)
                olds = finder(live) if finder is not None else []
                names.append(f"{live} (alias: {', '.join(olds)})" if olds else live)
            return ", ".join(names)
        except Exception:  # noqa: BLE001 - a listing must not mask the error
            return ""

    @staticmethod
    def _is_absolute_axis(element: Any, index: int) -> bool:
        """True for the sketch's absolute axis, which sits at item 1.

        Measured on B30 2026-11-05: ``GeometricElements`` reads item 1 =
        '绝对轴', item 2 = the first line drawn, item 3 = the second. It is the
        sketch's reference frame, not profile geometry - constraining it fails
        and deleting it breaks the sketch - so every caller-facing index has to
        make that visible. Both the name and the position are checked; either
        alone is an assumption about the build's language or its ordering.
        """
        name = str(getattr(element, "Name", ""))
        if "绝对轴" in name or "AbsoluteAxis" in name:
            return True
        return index == 1

    @staticmethod
    def _curve_dimensions(sketch: Any) -> dict[str, dict[str, float]]:
        """Every readable dimension of every curve in a sketch, by element name."""
        out: dict[str, dict[str, float]] = {}
        try:
            geometry = sketch.GeometricElements
            count = int(geometry.Count)
        except Exception:  # noqa: BLE001 - an unreadable sketch is not an error here
            return out
        for index in range(1, count + 1):
            try:
                element = geometry.Item(index)
            except Exception:  # noqa: BLE001
                continue
            name = str(getattr(element, "Name", index))
            values: dict[str, float] = {}
            for attribute, key in (("Radius", "radius_mm"),
                                   ("MajorRadius", "major_radius_mm"),
                                   ("MinorRadius", "minor_radius_mm")):
                try:
                    values[key] = round(float(getattr(element, attribute)), 6)
                except Exception:  # noqa: BLE001
                    continue
            if values:
                out[name] = values
        return out

    def _set_constraint_value(self, sketch_name: Any, constraint: Any,
                              value: Any) -> str:
        """Change one sketch constraint's value - the tool the report asked for.

        The 2026-11-14 report (P0-2) put it exactly: "发现某个截面尺寸抄错了，
        不能改约束，只能删草图重建". A sketch dimension is a Constraint with a
        Dimension, and that Dimension's Value is writable - measured on B30
        2026-11-14, 6 -> 11 mm moved the circle and the pad from 1131.0 to
        3801.3 mm3. What was missing was a way in.

        The reply reports what MOVED, not just what was written: a constraint can
        drive something other than the radius you had in mind, and "Value := 11"
        on its own would not tell you that the geometry ignored it.
        """
        sketch, how = self._locate_sketch(sketch_name)
        constraints = sketch.Constraints
        count = int(constraints.Count)
        target = None
        if isinstance(constraint, bool):
            constraint = str(constraint)
        if isinstance(constraint, int):
            if not 1 <= constraint <= count:
                raise ArgumentOutOfRange(
                    f"constraint index {constraint} is outside 1..{count} on "
                    f"'{sketch.Name}'. Nothing was changed.",
                    code="CONSTRAINT_INDEX", stage="validate")
            target = constraints.Item(constraint)
        else:
            wanted = str(constraint or "").strip()
            names = []
            for index in range(1, count + 1):
                candidate = constraints.Item(index)
                name = str(getattr(candidate, "Name", "?"))
                names.append(name)
                if name == wanted:
                    target = candidate
                    break
            if target is None:
                raise ArgumentRejected(
                    f"no constraint called '{wanted}' on '{sketch.Name}'"
                    + (f". It has: {', '.join(names[:10])}" if names else
                       ", and it has no constraints at all")
                    + ". Nothing was changed.", code="CONSTRAINT_NOT_FOUND",
                    stage="validate")
        name = str(getattr(target, "Name", "?"))
        try:
            old = float(target.Dimension.Value)
            new = float(value)
        except Exception as error:  # noqa: BLE001 - a Fix has no Dimension
            raise PreconditionRejected(
                f"constraint '{name}' carries no numeric dimension, so there is no "
                "value to set. A Fix, Parallel or Vertical has no length - list the "
                "ones that do with catia_sketch_get_geometry, which marks the rest "
                "'non_dimensional'. Nothing was changed.",
                code="NOT_A_DIMENSION", stage="validate") from error
        if abs(new - old) < 1e-9:
            msg = (f"Constraint '{name}' on '{sketch.Name}' already reads {old:g}; "
                   "nothing was changed.")
            return success_result(
                "catia_set_constraint_value",
                msg,
                data={"name": str(name), "sketch_name": str(sketch.Name), "old_value": old, "value": new, "changed": False},
                modified=False,
            )
        before = self._curve_dimensions(sketch)
        try:
            target.Dimension.Value = new
        except Exception as error:  # noqa: BLE001 - reported with the value
            raise CodedError(
                f"CATIA refused to set constraint '{name}' to {new:g} mm "
                f"({str(error).splitlines()[0][:120]}). It reads {old:g} before and "
                "after. A driven constraint (one with a formula on it) cannot be "
                "edited directly - change the user parameter, or remove the "
                "relation with catia_delete_relation first.",
                code="CONSTRAINT_VALUE_REFUSED", stage="execute") from error
        update_note = ""
        try:
            self.conn.get_active_part().Update()
        except Exception as error:  # noqa: BLE001 - reported, not fatal
            update_note = (" The part did NOT update afterwards ("
                           + str(error).splitlines()[0][:100]
                           + "), so the sketch reads the new value but the solid "
                           "has not been rebuilt.")
        after = self._curve_dimensions(sketch)
        moved = []
        for element_name, values in after.items():
            previous = before.get(element_name) or {}
            for key, current in values.items():
                was = previous.get(key)
                if was is not None and abs(was - current) > 1e-9:
                    moved.append(f"{element_name} {key[:-3]} {was:g} -> {current:g}")
        self.conn.refresh_display()
        if moved:
            msg = (f"Constraint '{name}' on '{sketch.Name}': {old:g} -> {new:g} mm. "
                   "The geometry moved with it: " + "; ".join(moved[:4]) + "."
                   + update_note)
            return success_result(
                "catia_set_constraint_value",
                msg,
                data={"name": str(name), "sketch_name": str(sketch.Name), "old_value": old, "value": new, "changed": True, "moved": list(moved)},
                modified=True,
            )
        msg = (f"Constraint '{name}' on '{sketch.Name}': {old:g} -> {new:g} mm, but "
               "no curve dimension in this sketch changed - this constraint drives "
               "something other than a radius or a semi-axis (a length between two "
               "points, an angle). Check where it acts with catia_sketch_get_geometry."
               + update_note)
        return success_result(
            "catia_set_constraint_value",
            msg,
            data={"name": str(name), "sketch_name": str(sketch.Name), "old_value": old, "value": new, "changed": True, "moved": []},
            modified=True,
        )

    def _get_geometry(self, sketch_name: str | None = None,
                      hide_construction: bool = True) -> str:
        """List a sketch's elements, open or closed.

        A CATIA Point2D answers no X/Y (GetCoordinates needs a by-ref array it
        never fills), so the coordinates here come from THIS SESSION's record of
        what the drawing tools were given - and they are attached to the live
        ELEMENT, not left in a separate block: without the link, "index 3 is the
        line from (10,0) to (20,0)" was unanswerable even when both halves were
        in the same reply (reported 2026-11-22, P2-9: the note said a line is
        known "by its index and its neighbours, not by its coordinates" while
        `drawn_this_session` carried exactly those coordinates).

        What the link cannot do is survive a sketch this session did not draw:
        reopened from disk, or drawn by another client, there is no record and
        the element carries no `drawn` - which is said per element, not hidden.
        """
        sketch, how = self._locate_sketch(sketch_name)
        geom = sketch.GeometricElements

        # Live index -> the draw that produced it. ``_span`` is [first, last]
        # inclusive, maintained by catia_sketch_delete_element, so a rectangle
        # (ONE draw, four elements) answers all four indices with its corners.
        drawn_entries = self._drawn.get(self._sketch_key(str(sketch.Name))) or []

        def drawn_for(index: int) -> dict[str, Any] | None:
            for entry in drawn_entries:
                span = entry.get("_span")
                if (isinstance(span, list) and len(span) == 2
                        and int(span[0]) <= index <= int(span[1])):
                    return {key: value for key, value in entry.items()
                            if key != "_span"}
            return None

        elements: list[dict[str, Any]] = []
        construction_count = 0
        for i in range(1, geom.Count + 1):
            elem = geom.Item(i)
            info: dict[str, Any] = {
                "index": i,
                "name": str(elem.Name),
                "absolute_axis": self._is_absolute_axis(elem, i),
            }
            try:
                info["type"] = str(elem.GeometricType)
            except Exception:
                pass
            # What was DRAWN here, in the coordinates it was drawn with. This is
            # the only answer to "which line is this" on this build.
            drawn_here = drawn_for(i)
            if drawn_here is not None:
                info["drawn"] = drawn_here
            # THE CURVES ANSWER their own dimensions, even though a Point2D does
            # not answer its coordinates. Measured on B30 2026-11-14: 圆.1.Radius
            # = 6.0, 椭圆.1.MajorRadius = 9.0 and MinorRadius = 4.5. The old note
            # here said "coordinates are NOT returned" and was read - reasonably -
            # as "a sketch cannot be checked", which cost the 2026-11-14 report a
            # whole verification loop.
            for attribute, key in (("Radius", "radius_mm"),
                                   ("MajorRadius", "major_radius_mm"),
                                   ("MinorRadius", "minor_radius_mm")):
                try:
                    info[key] = round(float(getattr(elem, attribute)), 6)
                except Exception:  # noqa: BLE001 - not every curve has every one
                    continue
            is_construction = False
            try:
                is_construction = bool(elem.Construction)
            except Exception:
                pass
            info["construction"] = is_construction
            if is_construction:
                construction_count += 1
                if hide_construction:
                    continue
            elements.append(info)

        # A sketch reopened and edited can enumerate fewer elements right after
        # the rebuild than this session drew into it (reported 2026-10-24: 14
        # drawn, 13 listed). The live enumeration is the truth for indices, so
        # the drawn record travels beside it under its own key rather than being
        # spliced in and shifting indices.

        # The constraints are the other half of "what is this sketch": a curve's
        # own MajorRadius says what it IS, a semi-axis constraint says whether a
        # parameter can CHANGE it.
        constraint_list: list[dict[str, Any]] = []
        drives = getattr(self, "_constraint_drives", {}).get(
            self._sketch_key(str(sketch.Name)), {})
        try:
            constraints = sketch.Constraints
            for index in range(1, int(constraints.Count) + 1):
                constraint = constraints.Item(index)
                entry: dict[str, Any] = {
                    "index": index,
                    "name": str(getattr(constraint, "Name", "?")),
                }
                try:
                    entry["value_mm"] = round(float(constraint.Dimension.Value), 6)
                except Exception:  # noqa: BLE001 - Fix/Parallel carry no value
                    entry["non_dimensional"] = True
                # WHICH semi-axis is this? A name alone cannot answer it: CATIA
                # calls both '半径.N', so a formula attached to the wrong one moves
                # the short axis where the long one was meant (2026-11-14 report,
                # N10). Recorded when the constraint was created in this session;
                # after a reopen the rename (if V5 allowed it) is what says it.
                drive = drives.get(entry["name"]) or self._drive_from_name(
                    entry["name"])
                if drive:
                    entry["drives"] = drive
                constraint_list.append(entry)
        except Exception:  # noqa: BLE001 - not being able to list them is not fatal
            constraint_list = []

        payload: dict[str, Any] = {
            "sketch": str(sketch.Name),
            "document": str(getattr(self.conn.active_document, "Name", "")),
            "found": how,
            "count": len(elements),
            "construction_collapsed": construction_count if hide_construction else 0,
            "elements": elements,
            "constraints": constraint_list,
            "note": (
                "A CURVE'S DIMENSION IS READABLE: radius_mm on a circle, "
                "major_radius_mm / minor_radius_mm on an ellipse (measured on B30 "
                "2026-11-14). CATIA cannot read a Point2D's X/Y back on this build, "
                "so the COORDINATES come from this session's record: every element "
                "this session drew carries 'drawn' = the values the drawing tool was "
                "given (a line: x1,y1,x2,y2; a rectangle: its two corners, shared by "
                "all four of its elements). An element with NO 'drawn' came from a "
                "sketch this session drew nothing into under that name (a fresh "
                "process, another client), and then it is known by its index and its "
                "neighbours only. The record is keyed by DOCUMENT NAME + SKETCH "
                "NAME, not by the document object: it therefore survives a close "
                "and reopen of the same name inside one server process (it still "
                "describes what was drawn, not what the file now holds), and it is "
                "absent in a fresh process, for a sketch another client drew, or "
                "after a rename. 'drawn' is what was PASSED IN, not what CATIA "
                "solved to: a constraint that moved a point changes the geometry, "
                "not this record. "
                "drives names what a dimensional constraint moves - 'radius', "
                "'major_radius' or 'minor_radius' - because CATIA calls both "
                "semi-axes '\u534a\u5f84.N' and a formula attached to the wrong one "
                "moves the short axis where the long one was meant. "
                "absolute_axis: true marks the sketch's own reference frame at "
                "index 1 - it is not geometry you drew, and the first element you "
                "draw is index 2; constraints and deletes refuse that index."
            ),
        }
        drawn = self._drawn.get(self._sketch_key(str(sketch.Name)))
        if drawn:
            payload["drawn_this_session"] = drawn
            # WHICH FILE, not just which key (2026-12-04 report, P3-1). Two open
            # documents can have the same Name, and then the key cannot tell them
            # apart - the reporter opened build\P03.CATPart and
            # build\v174\P03.CATPart, both with a sketch called Profile, and the
            # reply named the document but not the file, so "whose coordinates are
            # these" was unanswerable. The record now carries the path it was made
            # in; say it, and say when it is not this sketch's document.
            recorded_path = (self._outline_record(
                self._sketch_key(str(sketch.Name))) or {}).get("document_path")
            here: str | None = None
            try:
                here = str(self.conn.active_document.FullName)
            except Exception:  # noqa: BLE001 - unsaved document
                here = None
            if recorded_path:
                payload["drawn_from_path"] = recorded_path
                if here and here.casefold() != str(recorded_path).casefold():
                    payload["drawn_from_another_document"] = True
                    payload["drawn_this_session_note"] = (
                        "These coordinates were recorded in "
                        f"'{recorded_path}', but the sketch this reply read is in "
                        f"'{here}'. The record is keyed by document NAME + sketch "
                        "name, so two open documents with the same name share one "
                        "record - treat 'drawn_this_session' as describing the "
                        "other file, not this one.")
            # Say WHICH sketch this record belongs to. The record is keyed by
            # document::name, so when two sketches share a name it describes
            # whichever was drawn last - and the reply then presented one
            # sketch's profile next to another sketch's geometry ("drawn_this_
            # session 8 points" beside a 4-line rectangle, reported 2026-11-08,
            # N2). The key cannot tell them apart; naming it lets the caller see
            # that the record is shared instead of believing it belongs here.
            payload["drawn_this_session_key"] = self._sketch_key(str(sketch.Name))
            duplicates = sum(
                1 for name in self._all_sketch_names(self.conn.get_active_part())
                if name == str(sketch.Name))
            if duplicates > 1:
                same_name_note = (
                    f" {duplicates} sketches in this part are called "
                    f"'{sketch.Name}', and this session's drawing record is keyed "
                    "by that name - so 'drawn_this_session' may describe a "
                    "different sketch with the same name. The geometry above was "
                    "read from THIS sketch; the record was not. Rename one of them "
                    "(catia_list_features now reports the conflict).")
                payload["drawn_this_session_note"] = (
                    payload.get("drawn_this_session_note", "") + same_name_note)
        return success_result(
            "catia_sketch_get_geometry",
            f"Sketch '{payload.get('sketch', '?')}': {payload.get('count', len(elements))} element(s).",
            data=payload,
            modified=False,
        )

    def _edit_sketch(self, sketch_name: str | None = None) -> str:
        """Reopen a closed sketch for editing; later draws append to it."""
        self.conn.ensure_connected()
        sketch, how = self._locate_sketch(sketch_name)
        name = str(sketch.Name)
        try:
            factory = sketch.OpenEdition()
        except Exception as exc:  # noqa: BLE001 - reported with context
            raise RuntimeError(
                f"CATIA refused to reopen sketch '{name}' ({how}): {exc}. The "
                "sketch may be consumed by a feature that is currently in error - "
                "fix or delete that feature first."
            ) from exc
        self._active_sketch = sketch
        self._active_factory = factory
        self._sketch_part = self.conn.get_active_part()
        self.conn.last_sketch = sketch
        self._profile_ends = []
        # Reopening a sketch wipes the coordinates (CATIA cannot read them back),
        # so the closed-curve count goes with them - a circle drawn from here on
        # is the only thing this session can vouch for.
        self._profile_closed_curves = 0
        try:
            self._last_geom_count = int(sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001 - spans are then simply unknown
            self._last_geom_count = None
        count = 0
        try:
            count = sketch.GeometricElements.Count
        except Exception:
            pass
        msg = (
            f"Sketch '{name}' reopened for editing ({how}) - it holds {count} "
            "element(s), and geometry added now is appended to it. Call "
            "catia_close_sketch when done."
        )
        return success_result(
            "catia_sketch_edit",
            msg,
            data={"sketch_name": str(name), "elements": count},
            modified=False,
        )

    def _delete_element(self, index: int, sketch_name: str | None = None,
                        recompute: bool = True) -> str:
        """Delete one geometric element from a sketch, keeping everything else."""
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        # Volume before the delete, so the reply can show what the profile change
        # actually cost downstream. Without it the caller has to call get_inertia
        # again to know whether anything moved (reported 2026-10-24: 10681.4 ->
        # 10053.1 was left for them to find).
        before = self._solid_volume(part)
        sketch, how = self._locate_sketch(sketch_name)
        name = str(sketch.Name)
        was_open = self._active_sketch is sketch
        if not was_open:
            sketch.OpenEdition()
        total_before = 0
        try:
            geom = sketch.GeometricElements
            total_before = geom.Count
            if index < 1 or index > geom.Count:
                raise ArgumentOutOfRange(
                    f"Element index {index} is out of range: sketch '{name}' has "
                    f"{geom.Count} element(s). Use catia_sketch_get_geometry."
                )
            axis_element = geom.Item(index)
            if self._is_absolute_axis(axis_element, index):
                raise ArgumentRejected(
                    "Element 1 is the sketch's absolute axis, not a profile "
                    "element - deleting it would break the sketch. Pick another "
                    "index from catia_sketch_get_geometry."
                )
            element_name = str(axis_element.Name)
            sel = self.conn.hso
            try:
                sel.Clear()
                sel.Add(geom.Item(index))
                sel.Delete()
            finally:
                try:
                    sel.Clear()
                except Exception:
                    pass
            left = sketch.GeometricElements.Count
            # The record has to follow the delete, or a copy reproduces geometry
            # the sketch no longer has (measured 2026-11-09: two lines, delete the
            # second, the record still held both and the copy's outline was twice
            # the source's - the shape of the "2 spline(s)" report).
            record_note = self._forget_deleted_element(name, index)
            self._last_geom_count = left
        finally:
            record_note = locals().get("record_note", "")
            if not was_open:
                try:
                    sketch.CloseEdition()
                except Exception:  # noqa: BLE001 - best effort
                    pass
        rebuild_error = None
        stale_note = ""
        try:
            part.UpdateObject(sketch)
            # UpdateObject(sketch) rebuilds the sketch, not the features built on
            # it: the reporter's pad stayed at the old volume while this reply
            # claimed the profile had been rebuilt (2026-10-24). A full part
            # update is what makes the claim true.
            #
            # BUT ONLY WHEN THE CALLER ASKED FOR IT (2026-12-13 report, P1-3).
            # Deleting one arc from a consumed profile cannot rebuild the pad, so
            # the full update FAILED and the reply then offered the advice that
            # ended in a cascade: delete the failed pad, which took the sketch
            # with it. `recompute=False` leaves the sketch rebuilt and the
            # features stale, which is exactly the state a caller wants halfway
            # through repairing a profile.
            if recompute:
                part.Update()
            else:
                stale_note = (
                    " The SKETCH was rebuilt; the features built on it were NOT "
                    "recomputed (recompute=false), so they are stale - the volume "
                    "above is the state before this edit. Finish the profile and "
                    "call catia_update_part once.")
        except Exception as exc:  # noqa: BLE001 - the delete itself worked
            rebuild_error = str(exc).splitlines()[0][:140]
        self.conn.refresh_display()
        # Reopen the edition session and leave it open - on BOTH paths. Deleting
        # three elements in a row meant three catia_sketch_edit calls (reported
        # 2026-10-25); and after a failed rebuild the caller needs the sketch
        # open more than ever, to put back what the pad cannot live without.
        reopened = False
        try:
            self._active_factory = sketch.OpenEdition()
            self._active_sketch = sketch
            self._sketch_part = part
            self.conn.last_sketch = sketch
            reopened = True
        except Exception:  # noqa: BLE001 - the delete stands either way
            self._active_sketch = None
            self._active_factory = None
        if rebuild_error is not None:
            msg = (
                f"Deleted element {index} ('{element_name}') from sketch '{name}', "
                f"{total_before} -> {left} element(s), but the rebuild afterwards "
                f"failed ({rebuild_error}) - features built on this sketch may be "
                "in error."
                + (" The sketch is still open, so you can append the replacement "
                   "geometry directly." if reopened else
                   " Call catia_sketch_edit to repair it.")
                + record_note
            )
            return success_result(
                "catia_sketch_delete_element",
                msg,
                data={"sketch_name": str(name), "deleted_index": index, "deleted_name": str(element_name), "elements_before": total_before, "elements_after": left, "rebuild_error": str(rebuild_error)},
                modified=True,
                warnings=[f"Rebuild failed after deleting element {index}: {rebuild_error}"],
            )
        after = self._solid_volume(part)
        change = ""
        if before is not None and after is not None:
            change = (f" Volume {before:.4f} -> {after:.4f} mm3 "
                      f"(delta {after - before:+.4f}).")
        msg = (
            f"Deleted element {index} ('{element_name}') from sketch '{name}': "
            f"{total_before} -> {left} element(s). "
            + ("Features that consume this sketch were rebuilt with the new "
               "profile." if recompute else
               "Features that consume this sketch were NOT rebuilt.")
            + change + stale_note
            + (" The sketch is still open for editing, so the next draw appends "
               "to it; call catia_close_sketch before building a feature."
               if reopened else
               " The sketch was closed afterwards; call catia_sketch_edit to "
               "continue drawing.")
            + (" Every element AFTER the deleted one moved down by one, so "
               "re-read catia_sketch_get_geometry before deleting another - an "
               "index reused from before this call removes the wrong curve."
               if left else "")
            + record_note
        )
        return success_result(
            "catia_sketch_delete_element",
            msg,
            data={
                "sketch_name": str(name),
                "deleted_index": index,
                "deleted_name": str(element_name),
                "elements_before": total_before,
                "elements_after": left,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
            },
            modified=True,
        )

    @staticmethod
    def _solid_volume(part: Any) -> float | None:
        """Main-body volume in mm3, or None when it cannot be read."""
        try:
            body = part.MainBody
            if body.Shapes.Count == 0:
                return 0.0
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            return measurable.Volume * 1e9
        except Exception:  # noqa: BLE001 - the delta is a courtesy, not the result
            return None
