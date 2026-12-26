"""Pure-math helpers, formatting, arc-sweep logic, and constants for Sketcher."""

from __future__ import annotations

import json
import math
from typing import Any, Sequence

from catia_mcp import interpolate, nurbs
from catia_mcp import offset as offset_geometry
from catia_mcp.connection import CATIAConnection
from catia_mcp.fonts import has_glyph, text_to_outlines, text_to_strokes
from catia_mcp.fonts import supported as font_charset
from catia_mcp.geometry2d import crossings, describe, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    envelope_message,
    operation_result,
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

