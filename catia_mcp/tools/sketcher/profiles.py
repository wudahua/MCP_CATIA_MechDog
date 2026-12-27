"""Line, rectangle, polyline profile, offset, and text-stroke drawing methods."""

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
from catia_mcp.tools.sketcher.helpers import (
    DEFAULT_SAMPLING_TOLERANCE_MM,
    MAX_SAMPLES_PER_SPAN,
    _limited_by,
    _pair,
    _on_circle,
    _point_gap,
    CENTRE_MIRROR_TOL_MM,
    _centre_mirrors,
    _centre_mirror_hint,
    _seam_report,
    HALF_CIRCLE_TOL,
    DIRECTION_WINS_TOL,
    _sweep_choice,
    ARC_CENTRE_DRIFT_LIMIT,
    ARC_RADIUS_SPLIT_REL,
    ARC_RADIUS_SPLIT_ABS,
    CHORD_TOL,
    _circle_at_radius,
    _project_to_circle,
    _fmt_coord,
    _fmt_point,
    _fmt_gap,
    _fmt_gap_signed,
    _mm,
    _stroke_box,
    _stroke_data,
    _vector_text,
    PLANE_MAP,
)


class SketcherProfilesMixin:
    """Line, rectangle, polyline profile, offset, and text-stroke drawing methods."""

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

    def _draw_gear(self, args: dict[str, Any]) -> str:
        """Draw a closed CCW involute spur gear contour (plus optional bore) in the active sketch."""
        from catia_mcp.gear_math import involute_spur_gear_points

        self._ensure_sketch_open()
        module_mm = float(args["module_mm"])
        teeth = int(args["teeth"])
        pressure_angle_deg = float(args.get("pressure_angle_deg", 20.0))
        profile_shift = float(args.get("profile_shift", 0.0))
        backlash_mm = float(args.get("backlash_mm", 0.0))
        cx = float(args.get("cx", 0.0))
        cy = float(args.get("cy", 0.0))
        rotation_deg = float(args.get("rotation_deg", 0.0))
        flank_samples = int(args.get("flank_samples", 5))
        addendum_factor = float(args.get("addendum_factor", 1.0))
        dedendum_factor = float(args.get("dedendum_factor", 1.25))
        bore_d = args.get("bore_diameter_mm")

        try:
            pts, geom = involute_spur_gear_points(
                module_mm,
                teeth,
                pressure_angle_deg=pressure_angle_deg,
                profile_shift=profile_shift,
                backlash_mm=backlash_mm,
                cx=cx,
                cy=cy,
                rotation_deg=rotation_deg,
                flank_samples=flank_samples,
                addendum_factor=addendum_factor,
                dedendum_factor=dedendum_factor,
            )
        except ValueError as exc:
            raise ArgumentRejected(str(exc), code="BAD_ARGUMENT", stage="validate") from exc
        bore_r: float | None = None
        if bore_d is not None:
            bore_r = float(bore_d) * 0.5
            if bore_r <= 0.0 or bore_r >= float(geom["root_radius_mm"]) - 0.1:
                raise ArgumentRejected(
                    f"bore_diameter_mm ({bore_d}) must be > 0 and leave material inside "
                    f"root diameter {geom['root_diameter_mm']:.3f} mm."
                )

        factory = self._active_factory
        n = len(pts)
        for i in range(n):
            a = pts[i]
            b = pts[(i + 1) % n]
            factory.CreateLine(a[0], a[1], b[0], b[1])
            self._note_ends(a, b)
            self._note_element("line", x1=a[0], y1=a[1], x2=b[0], y2=b[1])

        net_area = float(geom["area_mm2"])
        if bore_r is not None:
            factory.CreateClosedCircle(cx, cy, bore_r)
            self._note_element("circle", cx=cx, cy=cy, radius=bore_r,
                               sweep_rad=2.0 * math.pi)
            net_area -= math.pi * bore_r * bore_r

        geom_out = {
            k: v
            for k, v in geom.items()
            if k not in ("half_tooth_angle_rad", "inv_alpha_rad")
        }
        geom_out["center"] = [cx, cy]
        geom_out["rotation_deg"] = rotation_deg
        geom_out["flank_samples"] = flank_samples
        geom_out["bore_diameter_mm"] = float(bore_d) if bore_d is not None else None
        geom_out["net_area_mm2"] = round(net_area, 4)

        msg = (
            f"Involute spur gear drawn: m={module_mm}, z={teeth}, "
            f"alpha={pressure_angle_deg} deg (pitch D={geom_out['pitch_diameter_mm']:.3f}, "
            f"tip D={geom_out['tip_diameter_mm']:.3f}, root D={geom_out['root_diameter_mm']:.3f} mm, "
            f"{n} segments, area={geom_out['net_area_mm2']:.2f} mm2)"
        )
        return success_result("catia_sketch_gear", msg, data=geom_out, modified=True)
