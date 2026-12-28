"""Sketch-based Part Design features: pad, pocket, shaft, groove, and rollback helpers."""

from __future__ import annotations

import fnmatch
import json
import math
import re
import time
from typing import Any

from catia_mcp import sketch_frames
from catia_mcp.connection import CATIAConnection
from catia_mcp.geometry2d import JUNCTION_TOL, free_ends_with_gaps, segments_of
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    FeatureRejected,
    PreconditionRejected,
    operation_result,
    success_result,
)
from catia_mcp.sketch_frames import BASES, frame_of, point_world
from catia_mcp.topo_search import (
    edge_fingerprint,
    face_keys,
    nls_features,
    nls_of,
    search_topology,
    topology_cells,
    topology_reference,
    topology_references,
)
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.tools.part_design.helpers import (
    _EDGE_ANCHOR_PROPERTIES,
    _SKETCH_BASES,
    _ProbePoints,
    _describe_axes,
    _in_plane_distance,
    _material_names,
    _removed_centroid,
    _sketch_frame,
    _sketch_point_world,
)


class PartDesignSketchFeaturesMixin:
    def _prepare_body(self, part: Any) -> Any:
        """Put the solid body back in work and return it.

        Every Part Design factory (AddNewPocket / AddNewFillet / ...) acts on
        the in-work object. GSD calls leave it pointing at the geometrical set
        (``GSD_Set``), and then those factories fail with a bare
        "method failed" COM error that says nothing about the cause - it looks
        like a bad sketch or a bad edge. Field-confirmed on V5-6R2020 B30,
        2026-10-22: after catia_gsd_close_surface, pocket/fillet/chamfer all
        failed until InWorkObject was set back to the body by hand.
        """
        body = self.conn.get_active_part_body()
        try:
            if part.InWorkObject.Name != body.Name:
                part.InWorkObject = body
        except Exception:
            part.InWorkObject = body
        # Rebuild before touching topology: a body whose last feature was added
        # in this same call still hands out stale edge references, and
        # AddNewSolidEdgeFilletWithConstantRadius then fails with a bare
        # "method failed" instead of anything useful. Field-confirmed on
        # V5-6R2020 B30: the identical fillet call succeeds once part.Update()
        # has run.
        try:
            part.Update()
        except Exception:
            pass
        return body

    def _sketch_open_ends(self, name: str, tol: float | None = None
                          ) -> tuple[list[dict[str, Any]], int]:
        """Free ends of one sketch, from the drawing record; ``(ends, segments)``.

        ``([], 0)`` means "nothing was recorded" - a sketch reopened from disk,
        or one filled by something other than this server - which is NOT the same
        as a closed sketch, so the caller must not read it as a clean bill.

        Each end carries the distance to the nearest other end (see
        ``geometry2d.free_ends_with_gaps``): the 2026-11-23 report (P1-2) was
        shown two coordinates that printed the same at four decimals and had no
        way to tell a rounding from a blunder.
        """
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - no document, no record
            return [], 0
        record = outlines.get(f"{document}::{name}")
        if not record:
            return [], 0
        segments = segments_of(record.get("elements") or [])
        joined = JUNCTION_TOL if tol is None else float(tol)
        return free_ends_with_gaps(segments, joined), len(segments)

    def _refuse_open_curves(self, sketch: Any, allow: bool,
                            tol: float | None = None) -> None:
        """Refuse a pad/pocket whose sketch holds an open curve, BEFORE CATIA runs.

        The 2026-11-13 report (P0) lost a whole retry loop to this: its sketch held
        one closed region plus the two open splines that divide it into three, and
        the pocket answered NO_MATERIAL - after CATIA had already been asked, and
        in their case with the sketch gone.

        Measured on B30 2026-11-13, four documents, one variable each
        (scripts/b30_v0419_probe_multiregion.py): a circle alone on the top face
        cuts 603.2 mm3, and the SAME circle with an open spline through it, an open
        spline inside it, or an open line through it removes 0 mm3 in all three.
        So the cause is the open curve itself, not the division and not the spline
        - one open curve anywhere makes the whole profile unusable.

        Why refuse instead of letting CATIA answer: the failure costs a rollback and
        a feature node, and it says "removed no material", which points at the
        direction. This says which two points are free and what to do.

        ``allow=True`` is the escape hatch, and it exists on purpose: a rule that
        can only ever say no is worse than CATIA's own answer when the record is
        wrong about the sketch. See the argument's description.

        AND THE THRESHOLD HAS TO MATCH THE RECORD'S PRECISION (2026-11-23 report,
        P1-2). It was 1e-6, finer than the gap an arc leaves when its ends are the
        radial projections CATIA actually drew - so every profile mixing
        `catia_sketch_arc` with `catia_sketch_profile` was refused, and the caller
        had to pass allow_open_curves=true (i.e. disable the guard) to build a
        sketch that was fine. `JUNCTION_TOL` is 1e-3 mm, and the reply prints the
        measured distance, so a 9e-7 gap and a 0.0009 gap no longer read alike.
        """
        if allow:
            return
        name = str(getattr(sketch, "Name", "") or "")
        # the 1-arg call shape is preserved when no tolerance was given: a
        # test double of _sketch_open_ends may take only the name
        if tol is None:
            ends, segments = self._sketch_open_ends(name)
        else:
            ends, segments = self._sketch_open_ends(name, tol)
        if not ends:
            return
        joined_tol = JUNCTION_TOL if tol is None else float(tol)
        listed = ", ".join(
            f"({entry['point'][0]:.4f}, {entry['point'][1]:.4f})"
            + ("" if entry["nearest_mm"] is None
               else f" whose nearest other end is {entry['nearest_mm']:.3e} mm "
                    "away"
                    + (f" ('{entry['nearest_label']}')"
                       if entry["nearest_label"] else ""))
            for entry in ends[:6])
        more = "" if len(ends) <= 6 else f", and {len(ends) - 6} more"
        widest = max((entry["nearest_mm"] or 0.0) for entry in ends)
        raise PreconditionRejected(
            f"'{name}' holds {len(ends)} free endpoint(s) - {listed}{more} - so it "
            "is not a closed contour, and a pad or pocket on it removes NOTHING. "
            "Measured on B30 2026-11-13 with one change per document: a circle "
            "alone cut 603.2 mm3, and the same circle with ONE open spline through "
            "it, one open spline inside it, or one open line through it removed "
            "0 mm3 in all three. The open curve is the cause - it does not have to "
            "divide anything, and it does not have to be a spline. "
            f"A gap of {joined_tol:g} mm or less counts as JOINED here, so these "
            f"{len(ends)} are wider than that (widest {widest:.3e} mm). Under "
            "1e-4 mm the gap is the rounding of the coordinates the sketch was "
            "drawn from, and nothing needs doing; from 0.01 mm up it is a real gap "
            "and the two ends have to meet. "
            + ("The widest gap here is small enough to be coordinate rounding: "
               f"pass open_tolerance_mm={max(widest * 2, 0.002):g} to treat it as "
               "joined and let CATIA try the profile (a 0.0002 mm gap was closed "
               "by CATIA at update by itself, measured 2026-12-16), or "
               "allow_open_curves=true to skip this guard outright. "
               if widest <= 0.01 else "")
            +
            f"Nothing was built and nothing was rolled back ({segments} segment(s) "
            "checked, from the coordinates this session gave the sketch tools).",
            code="SKETCH_HAS_OPEN_CURVES", stage="validate", modified=False,
            data={"sketch": name, "free_ends": len(ends),
                  "widest_gap_mm": widest, "joined_below_mm": joined_tol,
                  "ends": ends[:20]},
            next_actions=[
                "Put the open curve(s) in their OWN sketch: they are boundaries or "
                "guides, and pad/pocket never needed them. Draw the closed region "
                "alone, close it, and cut that",
                "SEVERAL CLOSED REGIONS ARE NOT THE PROBLEM - one sketch holding "
                "two closed circles cut 785.3982 mm3 in ONE pocket on B30 "
                "2026-12-04 (exactly two D10 x 5 holes, two cylindrical r=5 faces, "
                "one 凹槽.1 in the tree), so putting each closed region in its own "
                "sketch is NOT needed. Splitting is only for the case above, where "
                "the regions are separated by OPEN curves",
                "If the open curve is a construction element, draw it with "
                "construction=true: construction geometry is never part of the "
                "profile and is not counted here",
                "Only if you believe this sketch really is closed, pass "
                "allow_open_curves=true to send it to CATIA anyway",
            ])

    @staticmethod
    def _open_tolerance(args: dict[str, Any]) -> float | None:
        """`open_tolerance_mm` -> the joined-gap threshold, or None for default."""
        raw = args.get("open_tolerance_mm")
        if raw is None:
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"open_tolerance_mm={raw!r} is not a number (it is a gap width "
                "in mm). Nothing was built.", code="BAD_ARGUMENT",
                stage="validate") from None
        if value <= 0:
            raise ArgumentRejected(
                "open_tolerance_mm must be > 0 mm; omit it for the default 0.001. "
                "Nothing was built.", code="BAD_ARGUMENT", stage="validate")
        return value

    @staticmethod
    def _pad_extents(args: dict[str, Any]
                     ) -> tuple[bool, float, float, float | None, str, bool]:
        """Validate the extent arguments BEFORE CATIA is touched.

        Two reasons this is separate. A caller that asked for both forms at once
        gets the answer without a document being opened ("a writer rejected on
        its arguments is not told to inspect the model" - test_route_matrix), and
        the two-sided form is the one that has to be checked for arithmetic a pad
        cannot express (a zero extent, a negative length).

        Returns ``(two_sided, first_side, second_side, height, direction,
        symmetric)``.
        """
        height = args.get("height")
        limit1 = args.get("limit1")
        limit2 = args.get("limit2")
        direction = args.get("direction", "normal")
        symmetric = bool(args.get("symmetric", False)) or direction == "both"
        through_all = bool(args.get("through_all"))

        # through_all AND limit_mode ARE ANSWERED IN ONE PLACE (0.3.180):
        # ``_pad``, where the model can be read and the target face found. What
        # this layer still has to do is refuse TWO ANSWERS TO ONE QUESTION - a
        # height beside a mode, or a two-sided extent beside a mode that stops on
        # a face - because that is arithmetic, not a document.
        limit_mode = str(args.get("limit_mode") or "blind").strip().lower()
        if limit_mode not in ("blind", "up_to_next", "up_to_plane"):
            raise ArgumentRejected(
                f"limit_mode='{args.get('limit_mode')}' is not a mode this pad "
                "has. The three are 'blind' (use height/limit1/limit2), "
                "'up_to_next' (stop on the first face met - measured on B30 "
                "2026-12-11) and 'up_to_plane' (stop on a datum plane given as "
                "limit_plane). Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False,
                data={"limit_mode": args.get("limit_mode"),
                      "modes": ["blind", "up_to_next", "up_to_plane"],
                      "not_available": {
                          "up_to_last": "LimitMode=2 answered the same 2021.0331 "
                                        "mm3 as up_to_next on an R20 cylinder",
                          "up_thru_next": "LimitMode=5 answered 2021.0331 too - "
                                          "nothing goes through a wall",
                          "up_to_surface": "LimitMode=4 takes a face reference "
                                           "and then fails the update"}},
                next_actions=["Pass limit_mode='up_to_next' (or through_all=true) "
                              "to stop on the first face met",
                              "Pass height= to stop at a distance you measured - "
                              "the exact answer when the far side steps"])
        if through_all or limit_mode != "blind":
            if through_all and limit_mode not in ("blind", "up_to_next"):
                raise ArgumentRejected(
                    "through_all=true means limit_mode='up_to_next', and "
                    f"limit_mode='{limit_mode}' says where else to stop. Pass one "
                    "of them. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if height is not None or limit1 is not None or limit2 is not None:
                raise ArgumentRejected(
                    f"limit_mode='{limit_mode}' already says where the pad stops, "
                    "and height/limit1/limit2 say how far it runs - passing both "
                    "is two answers to one question. Nothing was created. Drop "
                    "the number: the mode ends the pad on a face, and that "
                    "distance is then a MEASUREMENT the reply reports.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if symmetric:
                raise ArgumentRejected(
                    f"limit_mode='{limit_mode}' stops on ONE face in one "
                    "direction; symmetric='both' would need a face on each side. "
                    "Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            if limit_mode == "up_to_plane" and not args.get("limit_plane"):
                raise ArgumentRejected(
                    "limit_mode='up_to_plane' needs 'limit_plane' ('xy', 'yz' or "
                    "'zx'): that is the datum plane the pad stops on. Nothing was "
                    "created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            return (False, 0.0, 0.0, None, str(direction).strip().lower(), False)

        # TWO EXTENTS ON ONE FEATURE (2026-11-19 report, P1-1). `height` is the
        # one-sided form; limit1/limit2 say "this far one way, that far the
        # other". Accepting both forms at once would be two ways to say the same
        # thing with different answers, so the combination is refused.
        two_sided = limit1 is not None or limit2 is not None
        if not two_sided:
            if height is None:
                raise ArgumentRejected(
                    "catia_pad needs an extent: 'height' for one side, or "
                    "'limit1'/'limit2' for two different ones. Nothing was "
                    "created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False)
            return False, 0.0, 0.0, float(height), direction, symmetric
        if height is not None:
            raise ArgumentRejected(
                "'height' is the ONE-sided form and 'limit1'/'limit2' are the "
                "two-sided form - pass one or the other. height=H means the "
                "pad runs H on one side; limit1=A, limit2=B means it runs A "
                "toward the normal and B the other way, in ONE feature. "
                "Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if symmetric:
            raise ArgumentRejected(
                "symmetric=true already means 'the same extent both ways'; "
                "with limit1/limit2 the two extents are given explicitly, so "
                "one of the two is redundant. Pass limit1=limit2=H/2 for a "
                "symmetric pad, or drop symmetric. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        try:
            first_side = float(limit1 if limit1 is not None else 0.0)
            second_side = float(limit2 if limit2 is not None else 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"limit1={limit1!r} / limit2={limit2!r} are not numbers; both "
                "are lengths in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from error
        if first_side < 0 or second_side < 0:
            raise ArgumentRejected(
                f"limit1={first_side:g} / limit2={second_side:g}: both are "
                "LENGTHS, so neither can be negative - use 'direction' to say "
                "which side limit1 counts on. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if first_side <= 0 and second_side <= 0:
            raise ArgumentRejected(
                "limit1 and limit2 are both 0, so the pad would have no "
                "extent. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if first_side <= 0:
            # Only limit2 was given: put the material on the first limit and flip
            # the pair, because a Sweep's first limit is the one CATIA builds
            # from the profile plane.
            first_side, second_side = second_side, 0.0
            direction = "reverse"
        # NOTE: 'reverse' does NOT swap the two magnitudes. Measured on B30
        # 2026-11-19: limit1=4, limit2=1 with DirectionOrientation=1 gave
        # z -4.000..+1.000 - the orientation flips the PAIR about the sketch
        # plane, so limit1 keeps its magnitude and changes side. Swapping first
        # and then flipping (which this did in its first version) cancels out and
        # hands back the request the caller did not make: z -1..+4.
        return True, first_side, second_side, None, direction, symmetric

    # ── through_all for a pad: measured, then refused with the number ───
    #
    # A pad has no "up to last" on this build (measured B30 2026-12-06:
    # FirstLimit.LimitMode = 2 builds no material at any dimension and reads back
    # 2). The height, however, is a NUMBER, and the body's far side is a
    # MEASURABLE: the plane-gap route in the measurement module answers the exact
    # extreme along an axis at 1e-6 mm (a 30x30x10 plate: 10.000000, and the same
    # profile padded 10 mm added +1000.0000 mm3 exactly).
    #
    # The keyword is NOT enabled on top of that measurement, and the reason is
    # measured too: 0.3.179 first shipped it as "pad the measured distance" with a
    # post-build extent check, and that check cannot fire - the pad ends ON the
    # measured extreme by construction, so the extent never grows. The case it was
    # supposed to catch is the body whose far side STEPS: the profile sits over a
    # 5 mm face while another region reaches 15 mm, a 15 mm pad ends in air, and
    # the extent still reads 15. Local-face verification does not exist on this
    # build, so the measured number is reported beside the refusal instead of
    # being used to build a shape that may be a rod.

    @staticmethod
    def _through_all_spans(sign: float, plane_mm: float, low_mm: float,
                           high_mm: float) -> dict[str, float]:
        """Distances from the sketch plane to the body along +N and -N.

        Every quantity is a projection on the sketch normal, so the two sides are
        comparable and the sign of N stops mattering once this returns: a sketch
        whose normal points -Z measures the same body as one whose normal points
        +Z.

        ``far_mm``/``near_mm`` are those projections (not coordinates), which is
        what makes the overshoot check afterwards a plain subtraction.
        """
        n_low = sign * low_mm
        n_high = sign * high_mm
        n_plane = sign * plane_mm
        n_near, n_far = min(n_low, n_high), max(n_low, n_high)
        return {"plane_mm": plane_mm, "n_plane": n_plane,
                "n_near": n_near, "n_far": n_far,
                "plus": n_far - n_plane, "minus": n_plane - n_near,
                "far_coord": high_mm if sign >= 0 else low_mm,
                "near_coord": low_mm if sign >= 0 else high_mm}

    def _pad_through_all(self, part: Any, body: Any, sketch: Any,
                         direction: str) -> tuple[float, dict[str, Any]]:
        """The height through_all means, measured along the sketch's normal.

        Refuses in three places, each for a measured reason rather than a policy:
        an empty body has no far side; a sketch whose normal is not axis-aligned
        cannot be measured by this build (the exact extremes are read along x/y/z
        only); and a side that holds no material has no far face at all - which is
        exactly the 2026-12-06 report's 200 mm rod, a boss extruded upward with
        air above it, where the caller had guessed a length because the source
        table said "through_all" and nothing stopped it.
        """
        from catia_mcp.tools.measurement import MeasurementTools  # noqa: PLC0415

        if int(getattr(body.Shapes, "Count", 0) or 0) == 0:
            raise ArgumentRejected(
                "through_all needs a body to reach the far side of, and this "
                "body holds no solid yet: the pad would be the first feature, so "
                "'as far as the material goes' has no answer. Nothing was "
                "created. Give height= for a first pad.",
                code="THROUGH_ALL_NO_BODY", stage="validate", modified=False,
                next_actions=["Pass height=<mm> for the first pad, then use "
                              "through_all on a body that exists"])

        axes = self._sketch_axes(sketch)
        normal = None
        origin = None
        if axes:
            origin, hdir, vdir = axes
            normal = [hdir[1] * vdir[2] - hdir[2] * vdir[1],
                      hdir[2] * vdir[0] - hdir[0] * vdir[2],
                      hdir[0] * vdir[1] - hdir[1] * vdir[0]]
            length = math.sqrt(sum(value * value for value in normal))
            normal = [value / length for value in normal] if length else None
        if normal is None or origin is None:
            raise ArgumentRejected(
                "through_all cannot be measured on this sketch: its own axis "
                "system could not be read (Sketch.GetAbsoluteAxisData goes "
                "through the CATScript route and answered nothing), so there is "
                "no normal to measure along. Nothing was created. Give height= "
                "explicitly - catia_get_extreme_point gives the exact extent "
                "along x, y or z for that number.",
                code="THROUGH_ALL_NO_PLANE", stage="validate", modified=False)

        index = max(range(3), key=lambda position: abs(normal[position]))
        off_axis = max(abs(normal[position]) for position in range(3)
                       if position != index)
        if off_axis > 1e-6:
            raise ArgumentRejected(
                f"through_all is measured along x, y or z on this build, and this "
                f"sketch's normal is ({normal[0]:.6f}, {normal[1]:.6f}, "
                f"{normal[2]:.6f}) - not axis-aligned. Nothing was created. Give "
                "height= explicitly: the exact extent to reach is then "
                "catia_get_extreme_point(axis='+x' / '+y' / '+z') minus the "
                "sketch's own coordinate, or measure the local face with "
                "catia_measure_distance.",
                code="THROUGH_ALL_OFF_AXIS", stage="validate", modified=False,
                data={"normal": [round(value, 9) for value in normal]})

        letter = "xyz"[index]
        sign = 1.0 if normal[index] >= 0 else -1.0
        plane_mm = float(origin[index])
        spa = part.Parent.GetWorkbench("SPAWorkbench")
        body_ref = part.CreateReferenceFromObject(body)
        ruler = MeasurementTools(self.conn)
        try:
            low = ruler._extreme_along(part, spa, body_ref, f"-{letter}", 0.001)
            high = ruler._extreme_along(part, spa, body_ref, f"+{letter}", 0.001)
        except Exception as error:  # noqa: BLE001 - reported, never guessed
            raise CodedError(
                "through_all could not measure this body's extent along "
                f"{letter}, so no height was invented. Nothing was created. "
                f"CATIA answered: {str(error).splitlines()[0][:200]}",
                code="THROUGH_ALL_UNMEASURED", stage="execute", modified=False,
                next_actions=[
                    "Give height= explicitly (catia_get_bounding_box gives a mesh "
                    "box, 0.5-1.5 % short on curved faces)",
                    "The exact route is the same one catia_get_extreme_point uses; "
                    "that tool reports the same refusal with its own diagnosis",
                ]) from error
        low_mm = low.get("extreme_mm")
        high_mm = high.get("extreme_mm")
        if low_mm is None or high_mm is None:
            raise CodedError(
                f"through_all read an empty extent along {letter} "
                f"(low={low_mm!r}, high={high_mm!r}), so it has no distance to "
                "report. Nothing was created.",
                code="THROUGH_ALL_UNMEASURED", stage="execute", modified=False)
        spans = self._through_all_spans(sign, plane_mm, float(low_mm),
                                       float(high_mm))
        wanted = spans["plus"] if direction == "normal" else spans["minus"]
        if wanted <= 1e-4:
            other_side = spans["minus"] if direction == "normal" else spans["plus"]
            # A distance this small is not a wall: it is the far face at the
            # sketch plane, i.e. nothing on that side at all. Reported with both
            # numbers rather than clamped to zero, because the reader's question
            # is "which way is the material".
            raise CodedError(
                f"through_all has no far side in the {direction} direction: the "
                f"body starts {wanted:.6f} mm from this sketch's plane along it "
                f"({letter}={plane_mm:.6f}, body {letter} "
                f"{float(low_mm):.6f}..{float(high_mm):.6f} mm), and "
                f"{other_side:.6f} mm the other way. Nothing was created - a pad "
                "here would run into air, which is how the 2026-12-06 report's "
                "'boss / through_all' became a 200 mm rod (3631 mm3 against the "
                "part's 1228)."
                + (" The material is on the other side: direction='reverse' "
                   f"reaches {other_side:.6f} mm."
                   if other_side > 1e-4 else
                   " The sketch plane is outside the body on both sides - put it "
                   "on the material."),
                code="THROUGH_ALL_NO_MATERIAL", stage="execute", modified=False,
                data={"axis": letter, "plane_mm": round(plane_mm, 6),
                      "low_mm": round(float(low_mm), 6),
                      "high_mm": round(float(high_mm), 6),
                      "plus_mm": round(spans["plus"], 6),
                      "minus_mm": round(spans["minus"], 6),
                      "direction": direction},
                next_actions=[
                    "Give height= explicitly when the far face is not the body's "
                    "extent (the source table's length, if it has one)",
                    "Or flip the sketch plane / the direction so the pad meets "
                    "material",
                ])
        measurement = {
            "axis": letter, "plane_mm": round(plane_mm, 6),
            "low_mm": round(float(low_mm), 6), "high_mm": round(float(high_mm), 6),
            "spans": spans, "sign": sign, "direction": direction,
            "height": wanted,
            # The projection the pad has to STOP at: the far extreme on the side
            # it runs toward. Read again after the build, this is the overshoot
            # check - a pad that pushed past it ended in air.
            "far": spans["n_far"] if direction == "normal" else spans["n_near"],
            "far_coord_for_side": (spans["far_coord"]
                                   if direction == "normal" else spans["near_coord"]),
        }
        return wanted, measurement

    #: The dimension handed to AddNewPad for a pad whose extent is a LIMIT MODE.
    #: AddNewPad takes a length and this build has no "no dimension" form, so the
    #: node is born 1 mm long and LimitMode is written BEFORE the first update -
    #: measured on B30 2026-12-11: a pad created at 1 mm and then switched to
    #: LimitMode 1 answered 2021.0331 mm3, the trimmed prism, with no 1 mm stub
    #: left in it. The reply reports the distance the face gave it, so this
    #: placeholder never reaches the caller as a dimension.
    UP_TO_DIMENSION_MM = 1.0

    def _pad_up_to_plane(self, plane_key: Any, sketch: Any,
                         direction: str) -> dict[str, Any]:
        """Resolve limit_mode='up_to_plane' into a plane reference.

        Measured on B30 2026-12-11: `Limit.LimitingElement` is the member that
        holds the target (`Support` does not exist on this build, and the type
        library agrees - PartTypeLib.tlb's Limit is LimitMode / Dimension /
        LimitingElement). Written with an origin plane and LimitMode=3, a pad from
        z=40 stopped exactly on PlaneXY: +3000.0000 mm3 through a 30x30x10 plate
        that ends at z=10, i.e. the plane, not the body, is what it obeyed.

        The one thing this cannot do is stop on a face the caller names: the same
        property accepted a cylindrical face reference and then FAILED the update
        (2021.0331 never happened), so `up_to_surface` is not offered.
        """
        key = str(plane_key or "").strip().lower()
        axis_letter = {"xy": "z", "yz": "x", "zx": "y"}.get(key)
        if axis_letter is None:
            raise ArgumentRejected(
                f"limit_plane='{plane_key}' is not a datum plane; the three are "
                "'xy' (normal z), 'yz' (normal x) and 'zx' (normal y). Nothing "
                "was created.", code="BAD_ARGUMENT", stage="validate",
                modified=False)

        axes = self._sketch_axes(sketch)
        normal = None
        origin = None
        if axes:
            origin, hdir, vdir = axes
            normal = [hdir[1] * vdir[2] - hdir[2] * vdir[1],
                      hdir[2] * vdir[0] - hdir[0] * vdir[2],
                      hdir[0] * vdir[1] - hdir[1] * vdir[0]]
            length = math.sqrt(sum(value * value for value in normal))
            normal = [value / length for value in normal] if length else None
        if normal is None or origin is None:
            raise ArgumentRejected(
                "limit_mode='up_to_plane' needs the sketch's own normal, and this "
                "sketch's axis system could not be read (Sketch."
                "GetAbsoluteAxisData answered nothing). Nothing was created. "
                "Give height= the measured distance instead.",
                code="UP_TO_PLANE_NO_AXIS", stage="validate", modified=False)
        index = max(range(3), key=lambda position: abs(normal[position]))
        off_axis = max(abs(normal[position]) for position in range(3)
                       if position != index)
        if "xyz"[index] != axis_letter or off_axis > 1e-6:
            raise ArgumentRejected(
                f"limit_mode='up_to_plane', limit_plane='{key}' cannot work on "
                f"this sketch: Plane{key.upper()} is the {axis_letter}=0 plane and "
                f"this sketch's normal is ({normal[0]:.6f}, {normal[1]:.6f}, "
                f"{normal[2]:.6f}), so the pad runs PARALLEL to the plane it is "
                "meant to stop on and would never meet it. Nothing was created. "
                f"Use limit_plane='{'zxy'[index]}' (the plane whose normal is this "
                "sketch's normal), or pass height= explicitly.",
                code="UP_TO_PLANE_PARALLEL", stage="validate", modified=False,
                data={"normal": [round(value, 9) for value in normal],
                      "limit_plane": key})

        part = self.conn.get_active_part()
        planes = self.conn.get_origin_elements()
        plane = planes.get(key)
        if plane is None:
            raise CodedError(
                f"limit_mode='up_to_plane' could not find Plane{key.upper()} among "
                "the part's origin elements, so no reference could be made. "
                "Nothing was created.",
                code="UP_TO_PLANE_MISSING", stage="execute", modified=False)
        sketch_mm = float(origin[index])
        return {"mode": "up_to_plane", "plane": key, "axis": axis_letter,
                "plane_ref": part.CreateReferenceFromObject(plane),
                "distance": abs(sketch_mm), "sketch_mm": sketch_mm,
                "direction": direction}

    def _up_to_note(self, sketch: Any, up_to: dict[str, Any],
                    added: float) -> str:
        """What the mode did, in the numbers that make it checkable."""
        if up_to["mode"] == "up_to_next":
            measured = up_to["measurement"]
            text = (
                f" The pad grew toward the material and ended on the first face it "
                f"met: it could reach at most {float(up_to['distance']):.6f} mm "
                f"(the body's {measured['axis']} far extreme at "
                f"{float(measured['far_coord_for_side']):.6f} from this sketch's "
                f"plane at {float(measured['plane_mm']):.6f}). This is ONE face, not "
                "CATIA's up-to-last: measured on B30 2026-12-11, LimitMode 1, 2 and "
                "5 all stopped at the same face (2021.0331 mm3 on an R20 cylinder, "
                "where passing through would have added 5978.9669).")
        else:
            text = (
                f" The pad stops on Plane{str(up_to['plane']).upper()} "
                f"({up_to['axis']}=0, this sketch is at "
                f"{float(up_to['sketch_mm']):.6f}): it crosses whatever is in the "
                "way, so this is a plane, not a body - a face is limit_mode="
                "'up_to_next' or a measured height=.")
        if up_to["mode"] == "up_to_next":
            parsed = self._recorded_profile(sketch)
            if parsed is not None and parsed[0] > 0:
                reached = added / parsed[0]
                text += (
                    f" Added {added:.1f} mm3 over {parsed[0]:.3f} mm2 of profile, "
                    f"i.e. the pad travelled {reached:.6f} mm of the "
                    f"{float(up_to['distance']):.6f} mm it was allowed: less means "
                    "the face it stopped on is nearer than the far extreme, which "
                    "is what a curved or stepped face does to the prism.")
        return text

    def _up_to_rejected(self, part: Any, body: Any, pad: Any, sketch: Any,
                        up_to: dict[str, Any], insert: Any, update_error: Any,
                        before: float | None, after: float | None,
                        requested_name: Any) -> None:
        """A mode that stopped on nothing: take the node out and say where it looked."""
        sketch_name = getattr(sketch, "Name", None)
        gone = self._remove_feature(part, pad, body)
        survived = self._sketch_present(part, sketch)
        recovery, sketch_usable = self._recover_lost_sketch(
            part, body, sketch_name, survived, requested=requested_name)
        stayed = (f"Volume stayed {before:.1f} mm3." if before is not None
                  else "The volume could not be measured.")
        if up_to["mode"] == "up_to_next":
            measured = up_to["measurement"]
            where = (
                f"The body's {measured['axis']} extent is "
                f"{float(measured['low_mm']):.6f}..{float(measured['high_mm']):.6f} "
                f"and this sketch's plane sits at "
                f"{float(measured['plane_mm']):.6f}, so the {up_to['direction']} "
                f"side had {float(up_to['distance']):.6f} mm of material in front of "
                "it - the pre-check passed and the pad still added nothing.")
            causes = (
                " Two things do this: the profile does not overlap the material it "
                "is pointed at (a sketch whose outline sits BESIDE the body rather "
                "than in front of it), or the profile is not closed - "
                "catia_close_sketch reports every endpoint and gap it can see.")
        else:
            where = (
                f"Plane{str(up_to['plane']).upper()} is {float(up_to['distance']):.6f}"
                f" mm from this sketch's plane, so the pad had somewhere to end.")
            causes = (
                " The usual cause is the profile: an open outline, or one that "
                "crosses itself, builds no material whatever the limit - "
                "catia_close_sketch names the gap.")
        raise FeatureRejected(
            f"catia_pad(limit_mode='{up_to['mode']}') built no material and was "
            "rolled back"
            + ("" if gone else " (the dead feature could NOT be deleted - close the "
                               "document without saving)")
            + f". {stayed} {where}{causes}"
            + (f" Original error: {update_error}" if update_error else ""),
            rolled_back=gone,
            next_actions=(
                ["Draw the sketch again before retrying: CATIA took it with the "
                 "rollback and it could not be rebuilt from its record"]
                if not sketch_usable else
                ["Check that the profile covers material on the side it is "
                 "pointed at - catia_list_faces shows the body's faces, and "
                 "catia_measure_distance reads the one in front of the sketch",
                 "height= is always available and needs no face to stop on"]
            ),
            code="UP_TO_NO_MATERIAL",
            data={"limit_mode": up_to["mode"],
                  "direction": up_to.get("direction")},
        )

    # ── building a feature at a chosen place in the history ─────────────
    #
    # The 2026-11-23 report's P1-4 wanted ONE feature moved out of 15. There is
    # no reorder on this build (0.3.163 measured every interface), but there IS
    # an insertion point, and this server was the thing standing in front of it:
    # `_prepare_body` puts `Part.InWorkObject` back on the body before every
    # factory call - deliberately, because a GSD call leaves it on the geometrical
    # set - so every feature this server ever built went to the end of the tree.
    #
    # Measured on B30 2026-11-23 (scripts/b30_v0499_reorder_probe4.py): with the
    # in-work object left on the FIRST feature, a raw AddNewPocket landed at
    # index 2 of 3 - [凸台.1, 凹槽.2, 凹槽.1]. So CATIA inserts; this server only
    # has to stop re-pointing the in-work object and then tell the truth about
    # what an insertion costs.
    #
    # Two facts separate "placed" from "silently inert":
    #
    #   1. `UpdateObject(new)` does NOT rebuild a feature that is not last. Same
    #      probe: the volume stayed 87738.0533 after UpdateObject and became
    #      85476.1066 only after a full `part.Update()`. Every insertion path
    #      therefore rebuilds the whole part, and pays for it.
    #   2. That rebuild recomputes every feature AFTER the insertion point, and
    #      any one of them can fail - a fillet whose edge got shorter, a pocket
    #      whose support face moved. A feature left failing poisons every later
    #      update (0.3.7's lesson), so an insertion that breaks the tail is taken
    #      back out and the reply says which elements are still bad.

    def _body_feature_names(self, body: Any) -> list[str]:
        """The body's solid features, in BUILD ORDER."""
        try:
            shapes = body.Shapes
            return [str(shapes.Item(i).Name) for i in range(1, shapes.Count + 1)]
        except Exception:  # noqa: BLE001 - the caller reports the empty list
            return []

    def _insert_plan(self, part: Any, body: Any, name: Any) -> dict[str, Any] | None:
        """Where the new feature must go: ``{target, name, index, downstream}``.

        ``None`` means the caller did not ask for a position. Everything that can
        be checked from the tree is checked here, BEFORE the factory runs, so an
        impossible insertion point costs no feature node and no rebuild.
        """
        if not name:
            return None
        wanted = str(name)
        shapes = []
        try:
            collection = body.Shapes
            shapes = [collection.Item(i) for i in range(1, collection.Count + 1)]
        except Exception:  # noqa: BLE001 - reported as "no features"
            shapes = []
        names = [str(getattr(shape, "Name", "")) for shape in shapes]
        if wanted in names:
            index = names.index(wanted)
            return {"target": shapes[index], "name": wanted, "index": index,
                    "downstream": names[index + 1:]}
        # Not here. Say WHERE it is if it is in another body - "not found" about a
        # name that exists three bodies over is the kind of true-but-useless
        # answer the 2026-11-23 report kept having to work around.
        elsewhere: list[str] = []
        try:
            for b in range(1, part.Bodies.Count + 1):
                other = part.Bodies.Item(b)
                if str(other.Name) == str(body.Name):
                    continue
                try:
                    rows = [str(other.Shapes.Item(i).Name)
                            for i in range(1, other.Shapes.Count + 1)]
                except Exception:  # noqa: BLE001 - a body with no solid
                    rows = []
                if wanted in rows:
                    elsewhere.append(str(other.Name))
        except Exception:  # noqa: BLE001 - the refusal below still stands
            elsewhere = []
        listing = ", ".join(f"{label} ({i + 1})" for i, label in enumerate(names))
        raise ArgumentRejected(
            f"'{wanted}' is not a feature of '{body.Name}', so there is nothing to "
            "insert after."
            + (f" It IS a feature of {', '.join(repr(x) for x in elsewhere)} - an "
               "insertion point has to be in the body being built"
               if elsewhere else "")
            + f" That body's features, in build order: "
            + (listing or "none - it has no solid feature yet") + ". "
            "insert_after names a SOLID feature (catia_list_features lists them "
            "with their positions); a sketch, a geometrical set or a body is not "
            "an insertion point. Nothing was created and nothing was measured.",
            code="FEATURE_NOT_FOUND",
            next_actions=[
                "catia_list_features shows every feature of the active body in "
                "build order, with the name to pass here",
                "Omit insert_after to append at the end - that is what every call "
                "did before 0.3.164",
                "catia_set_active_body if the feature you meant belongs to another "
                "body: an insertion point cannot cross bodies",
            ],
            data={"insert_after": wanted, "body": str(body.Name),
                  "features": names, "found_in": elsewhere})

    def _update_placed(self, part: Any, feature: Any,
                       insert: dict[str, Any] | None) -> Exception | None:
        """Rebuild, the whole part when the feature was inserted.

        ``UpdateObject`` is right for a feature at the end - it is the only thing
        that has to be rebuilt - and silently wrong for one in the middle: the
        node updates, the volume does NOT move until the features after it are
        recomputed, and the caller then reads "this feature added nothing" about a
        feature that is perfectly fine. Measured on B30 2026-11-23.
        """
        if insert is None:
            return self._try_update(part, feature)
        try:
            part.Update()
            return None
        except Exception as exc:  # noqa: BLE001 - the caller measures, then rolls back
            return exc

    def _verify_insertion(self, part: Any, body: Any, created: list[Any],
                          insert: dict[str, Any]) -> str:
        """Check the new feature(s) really landed where they were asked for.

        ``created`` is one feature, or the pair a mid-plane cut builds. The claim
        being tested is positional, so it is tested against the tree and not
        against the volume: a feature can add exactly the right material and sit
        at the end of the history.

        Raises ``INSERT_POSITION_WRONG`` when the tree disagrees. The geometry is
        LEFT IN PLACE in that case: it is the material the caller asked for, and
        deleting a good solid because a sentence would otherwise be false is the
        worse of the two answers - so ``modified`` is true and the reply says
        where it actually landed.
        """
        names = self._body_feature_names(body)
        expected = [str(getattr(feature, "Name", "")) for feature in created]
        start = insert["index"] + 1
        window = names[start:start + len(expected)]
        if window == expected:
            try:
                part.InWorkObject = body
            except Exception:  # noqa: BLE001 - _prepare_body re-points it anyway
                pass
            tail = names[start + len(expected):]
            where = (f"position {start + 1} of {len(names)}"
                     if len(expected) == 1 else
                     f"positions {start + 1}-{start + len(expected)} of {len(names)}")
            return (
                f" Placed at {where}, directly after '{insert['name']}' as asked. "
                f"The {len(tail)} feature(s) built after it ("
                + (", ".join(tail) if tail else "none") + ") were REBUILT by a full "
                "part.Update() - that is what an insertion costs, and it is why "
                "UpdateObject alone is not enough here.")
        raise CodedError(
            f"The feature was built but NOT where it was asked for, so this call "
            f"is a failure and the solid was left in place rather than deleted. "
            f"Asked to insert after '{insert['name']}' (position "
            f"{insert['index'] + 1}), which puts "
            + ("it" if len(expected) == 1 else "them")
            + f" at {'position' if len(expected) == 1 else 'positions'} "
            f"{start + 1}"
            + ("" if len(expected) == 1 else f"-{start + len(expected)}")
            + f". The tree reads: {', '.join(names) or 'no features'}. The "
            "material is the material you asked for - only its place in the "
            "history is wrong, and the features that consume it were rebuilt "
            "against the old order.",
            code="INSERT_POSITION_WRONG", stage="execute", modified=True,
            next_actions=[
                "catia_list_features shows the actual order; the feature is in the "
                "tree and can be deleted with catia_delete_feature",
                "Rebuild from the insertion point if the order matters: this build "
                "cannot move a feature (catia_reorder_feature explains what was "
                "measured)",
            ],
            data={"insert_after": insert["name"], "wanted_position": start + 1,
                  "created": expected, "order": names})

    def _insert_rejected(self, part: Any, body: Any, feature: Any, sketch: Any,
                         insert: dict[str, Any], update_error: Any,
                         before: float | None, after: float | None) -> None:
        """An insertion that did not work: take it out, say what is left broken.

        Three things have to be established, and each one changes the sentence:

        * did the new feature come back out (``_remove_feature``);
        * does the part update again afterwards, and to the volume it had - an
          insertion that leaves the tail in error is a broken document, not a
          failed call;
        * if it still does not update, WHICH element fails, because the caller
          cannot bisect a 15-feature tree by hand.
        """
        name = str(getattr(feature, "Name", ""))
        sketch_name = getattr(sketch, "Name", None)
        gone = self._remove_feature(part, feature, body)
        rebuilt = True
        rebuild_error = None
        try:
            part.Update()
        except Exception as exc:  # noqa: BLE001 - reported below
            rebuilt = False
            rebuild_error = exc
        now = self._body_volume_mm3(part, body)
        restored = (rebuilt and before is not None and now is not None
                    and abs(now - before) <= 1e-6 * max(1.0, abs(before)))
        culprits = _pkg_pd_pkg().failing_elements(part) if not rebuilt else []
        survived = self._sketch_present(part, sketch) if sketch is not None else True
        recovery, _usable = self._recover_lost_sketch(
            part, body, sketch_name, survived,
            requested=getattr(sketch, "Name", None))
        tail = insert["downstream"]
        measured = (f"Volume {before:.4f} -> {after:.4f} mm3 was measured"
                    if before is not None and after is not None else
                    "The volume could not be measured")
        message = (
            f"Inserting '{name}' after '{insert['name']}' failed, so it was "
            + ("removed again" if gone else
               "left in the tree (it could NOT be removed - close the document "
               "without saving)")
            + ". An insertion is not one feature being built: it rebuilds every "
            f"feature after '{insert['name']}' - here "
            f"{len(tail)} of them ({', '.join(tail) or 'none'}), by a full "
            "part.Update(). " + measured + "."
            + ("" if before is None or after is None else
               (" The feature was not the problem: it moved nothing, which is "
                "what a refused rebuild looks like from the volume."
                if abs(after - before) <= 1e-6 else ""))
            + (f" After taking it out the part updates again and the volume is "
               f"{now:.4f} mm3, so the document is as it was."
               if restored else
               " THE PART IS STILL IN ERROR: the insertion was undone but the "
               "rebuild after it failed"
               + (f" at {describe(culprits)}" if culprits else
                  " and no single element reproduces it, so it is a relation "
                  "between features")
               + f" ({rebuild_error}). Build nothing else until that is cleared: "
               "every later update stops there. catia_update_part names it again.")
            + recovery)
        raise FeatureRejected(
            message,
            rolled_back=bool(gone and restored),
            modified=not restored,
            code="INSERTION_REJECTED",
            next_actions=[
                "catia_list_features shows the current order, and catia_update_part "
                "names the element that fails to rebuild",
                "Insert after a LATER feature, or omit insert_after to append at "
                "the end: the further back the insertion point, the fewer features "
                "have to be rebuilt",
                "If the new feature itself is the problem (it moved no material "
                "even at the end of the tree), fix its sketch or extent first - "
                "the ordinary pad/pocket causes are listed by a call without "
                "insert_after",
            ],
            data={"insert_after": insert["name"],
                  "position": insert["index"] + 1,
                  "downstream": tail,
                  "volume_before_mm3": before,
                  "volume_after_mm3": after,
                  "volume_restored_mm3": now,
                  "still_failing": culprits})

    def _pad(self, args: dict[str, Any]) -> str:
        # through_all CARRIES NO NUMBER, AND THIS BUILD HAS NO UP-TO-LAST FOR A
        # PAD (measured B30 2026-12-06: LimitMode=2 builds no material at any
        # dimension, and reads back 2, so CATIA took the setting and did nothing).
        # 0.3.178 refused the keyword for that reason; 0.3.179 answers it the only
        # way left - measure the distance to the far face and pass THAT as the
        # height. The measurement is the same plane-gap route
        # catia_get_extreme_point uses, so it is 1e-6 mm rather than a guess, and
        # the reply prints the number and where it came from.
        through_all = bool(args.get("through_all"))
        two_sided, first_side, second_side, height, direction, symmetric = \
            self._pad_extents(args)
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        insert = self._insert_plan(part, body, args.get("insert_after"))
        append_note = ""
        if insert is not None and not insert["downstream"]:
            append_note = (f" insert_after='{insert['name']}' is already the LAST "
                           "feature of this body, so the new feature would land at "
                           "the end anyway - this was an ordinary append.")
            insert = None
        if insert is not None:
            part.InWorkObject = insert["target"]

        sketch = self._get_last_sketch(args.get("sketch_name"))
        # The name the CALLER used, which after a rebuild is not the sketch's
        # name in the tree (草图.2 resolving to 草图.3). The failure below has to
        # answer in the caller's vocabulary.
        requested_name = args.get("sketch_name")
        # Checked before the factory is touched: an open curve makes the pad
        # remove nothing, and CATIA's own sentence about that points at the
        # direction instead of at the sketch.
        self._refuse_open_curves(sketch, bool(args.get("allow_open_curves", False)),
                                 self._open_tolerance(args))

        # WHERE THE PAD STOPS, INSTEAD OF HOW FAR IT RUNS (0.3.180).
        #
        # 0.3.179 refused through_all and measured the distance for the caller,
        # because the only probe behind that refusal had the pad pointed at AIR
        # (its 200 mm rod). The 2026-12-11 report supplied the missing cell: a pad
        # in air pointing at a CURVED face. Measured on B30 2026-12-11, a 10x10
        # profile 40 mm off an R20 cylinder, one document per mode:
        #   LimitMode 0 (blind)        +100.0000   (the 1 mm dimension)
        #   LimitMode 1 (up_to_next)   +2021.0331  the prism TRIMMED by the
        #                                          cylinder (analytic 2021.0337)
        #   LimitMode 2 (up_to_last)   +2021.0331  the same - not 5978.9669
        #   LimitMode 5 (up_thru_next) +2021.0331  the same
        # and the same sketch 40 mm the other way round (material behind it)
        # still answered 2021.0331: the mode goes to the FACE, not to the
        # direction sign. So "up to next" is real here, "up to last / through"
        # is not, and a face reference for up_to_surface (LimitMode=4) is taken
        # and then fails the update. LimitMode=3 with a datum plane in
        # Limit.LimitingElement DOES work: a pad from z=40 to PlaneXY added
        # exactly +3000.0000, through a plate that ends at z=10.
        limit_mode = str(args.get("limit_mode") or "blind").strip().lower()
        if through_all:
            limit_mode = "up_to_next"
        up_to: dict[str, Any] | None = None
        if limit_mode == "up_to_next":
            # The side is the model's to decide, so the model is asked first:
            # _pad_through_all refuses when the requested side holds no material
            # and prints both distances (the 200 mm rod, caught before anything
            # is built). Its distance is the prism's upper bound - a pad cannot
            # reach further than the body's far extreme.
            distance, measurement = self._pad_through_all(
                part, body, sketch, direction)
            up_to = {"mode": "up_to_next", "distance": distance,
                     "measurement": measurement, "plane_ref": None,
                     "direction": direction}
        elif limit_mode == "up_to_plane":
            up_to = self._pad_up_to_plane(args.get("limit_plane"), sketch,
                                          direction)
        # CATIA's IsSymmetric is a *mirrored extent*: each side gets the full
        # dimension, so the solid comes out 2x thick. Measured on V5-6R2020 B30
        # (r=10 pad, height=10 -> y -10..+10, 6283.19 mm3). The documented
        # contract here is "total = height", so halve the dimension we hand to
        # CATIA. This bit the drone motor disc: a 31.75 mm disc became 63.5 mm,
        # and the blind hole then fell entirely inside the material and was
        # rejected as an enclosed void.
        # Measured BEFORE the factory call: the moment a feature exists but has
        # not been updated, the body's measurable can fail, which left `before`
        # as None and the failure message then died formatting it ("unsupported
        # format string passed to NoneType") instead of naming the open profile.
        before, volume_note = self._volume_probe(part, body)
        if before is None and self._body_is_empty(body):
            # The very first pad: an empty body has volume 0 by definition, and
            # its measurable cannot answer. Reporting that as "unverified" would
            # make every new part look doubtful.
            before, volume_note = 0.0, None

        if two_sided:
            pad = sf.AddNewPad(sketch, first_side)
            if second_side > 0:
                # Limit 2 is the same Prism feature's other extent - measured on
                # B30 2026-11-19: 20x10 profile, limit1=5, limit2=3 answered
                # z -3.000..+5.000 and 1600 mm3 (200 x 8), i.e. limit2 sweeps
                # AGAINST the first limit, which is the SolidWorks "blind 57.5
                # one way, 4.5 the other" shape in one feature.
                pad.SecondLimit.Dimension.Value = second_side
            if direction == "reverse":
                pad.DirectionOrientation = 1
        elif up_to is not None:
            # A blind node first, because AddNewPad wants a dimension, and the
            # mode is written on it BEFORE the first update, so CATIA never
            # builds the 1 mm stub. 1.0 mm is a placeholder, not a length: the
            # reply reports the distance the face actually ended it at.
            pad = sf.AddNewPad(sketch, self.UP_TO_DIMENSION_MM)
            if direction == "reverse":
                pad.DirectionOrientation = 1
            pad.FirstLimit.LimitMode = (3 if up_to["mode"] == "up_to_plane" else 1)
            if up_to["mode"] == "up_to_plane":
                pad.FirstLimit.LimitingElement = up_to["plane_ref"]
        else:
            pad = sf.AddNewPad(sketch, height / 2.0 if symmetric else height)

        if symmetric:
            pad.IsSymmetric = True
        elif direction == "reverse":
            pad.DirectionOrientation = 1  # catReverse

        update_error = self._update_placed(part, pad, insert)
        after, took = self._settle(part, body, before, expect="add")

        # The same node, flipped, instead of a second throwaway pad. Measured
        # 2026-10-26: the throwaway probe was built from a sketch the FAILED pad
        # had already consumed, so it answered "nothing either way" for a
        # direction that works - the caller was told the direction was not the
        # problem while `direction='reverse'` added 4 000 mm3 on the same sketch.
        # Removing that probe also took the caller's sketch with it, so the retry
        # the message discouraged could not even run.
        flipped = False
        if up_to is not None and took is False:
            # NOT FLIPPED: the mode ignores the direction sign (measured - the
            # same 2021.0331 both ways round), so flipping is not the question.
            # "Nothing grew" has its own answer for a mode that stops on a face.
            self._up_to_rejected(part, body, pad, sketch, up_to, insert,
                                 update_error, before, after, requested_name)
        # NOT FLIPPED when the two extents were given: 'limit1 one way, limit2
        # the other' is an explicit statement about both sides, and swapping them
        # would silently hand back the mirror image of what was asked for.
        auto_flip = bool(args.get("auto_flip", True))
        if auto_flip and took is False and up_to is None and not symmetric and not two_sided:
            pad.DirectionOrientation = 0 if direction == "reverse" else 1
            # _update_placed, not _try_update: when the pad was INSERTED, its
            # effect only exists after the whole part has been rebuilt, so the
            # single-node update would read as "no material either way" and roll
            # back a pad that is fine.
            flip_error = self._update_placed(part, pad, insert)
            after, retook = self._settle(part, body, before, expect="add")
            if retook:
                flipped = True
                took = True
                update_error = flip_error or update_error
                direction = "normal" if direction == "reverse" else "reverse"
            else:
                # Air both ways. Put the requested orientation back so the tree
                # would say what was asked for, then roll the node back below.
                pad.DirectionOrientation = 1 if direction == "reverse" else 0
                self._update_placed(part, pad, insert)
                after = self._body_volume_mm3(part, body)
                took = False

        allow_zero_delta = bool(args.get("allow_zero_delta", False))
        zero_material_delta = False
        if (
            took is False
            and allow_zero_delta
            and update_error is None
            and before is not None
            and before > 0.0
        ):
            # Buried boss on existing solid (e.g. CrossCAD-IR SW-08 F6):
            # update succeeded cleanly with zero net volume change.
            took = True
            zero_material_delta = True

        if took is False:
            if insert is not None:
                # An insertion that grew nothing is a different failure from a
                # pad that grew nothing at the END: the features after it were
                # rebuilt against the new node, and one of them may be what broke.
                # _insert_rejected takes the node out, rebuilds, and says whether
                # the part is whole again - which is the fact that decides whether
                # the caller may build anything else.
                self._insert_rejected(part, body, pad, sketch, insert,
                                      update_error, before, after)
            # Nothing grew either way: drop the dead node so the document stays
            # usable. This is the case that used to poison the whole part - a pad
            # on an open profile left '凸台.N' behind and every later update
            # failed. Only the pad is removed ... and CATIA takes the sketch with
            # it, because the sketch is consumed by the feature: measured on B30,
            # 5 of 5 such rollbacks left an empty body, and the message claimed
            # the opposite (reported 2026-10-27). The sketch is read back after
            # the delete and the sentence follows what is actually there.
            sketch_name = getattr(sketch, "Name", None)
            # _remove_feature also puts the body back in work: deleting a feature
            # leaves InWorkObject on whatever CATIA picks - on B32 it was the
            # sketch's datum plane (reported 2026-10-26), and the very next Part
            # Design call then fails with a bare "method failed" that reads like a
            # bad sketch.
            gone = self._remove_feature(part, pad, body)
            survived = self._sketch_present(part, sketch)
            stayed = (f"Volume stayed {before:.1f} mm3." if before is not None
                      else f"The volume could not be measured ({volume_note}).")
            recovery, sketch_usable = self._recover_lost_sketch(
                part, body, sketch_name, survived, requested=requested_name)
            raise FeatureRejected(
                "CATIA built no material for this pad in EITHER direction, so it "
                "was rolled back"
                + ("" if gone else " (the dead feature could NOT be deleted - "
                                   "close the document without saving)")
                + "."
                + f" {stayed} Both directions were MEASURED, not assumed: the same "
                "pad node was flipped and re-updated, and neither orientation grew "
                "the body."
                + recovery
                + self._overlapping_loops_note(sketch, sketch_name)
                + " Four things do this:\n"
                "  · the sketch plane sits ON the material boundary and the sweep "
                "runs INTO the body, so the whole sweep is absorbed - move the "
                "sketch's offset so the sweep starts outside the material, or "
                "extend the profile through it;\n"
                "  · the profile lies entirely inside existing material, with air "
                "on neither side;\n"
                "  · the profile is open (a 0.0035 mm gap is enough) - "
                "catia_close_sketch reports every endpoint and gap it can see;\n"
                "  · the outline self-intersects, or is several overlapping closed "
                "loops (catia_sketch_rectangle already draws a complete rectangle, "
                "so calling it twice draws two).\n"
                "Retrying the SAME call changes none of these; changing the offset "
                "or the profile does."
                + (f" Original error: {update_error}" if update_error else ""),
                rolled_back=gone,
                # The generic "fix the argument and retry" is wrong here: the
                # retry IS the call that failed. Say what the four causes above
                # imply (reported 2026-10-28, where the envelope contradicted the
                # message this very reply already contained).
                next_actions=(
                    ["Draw the sketch again before retrying: CATIA took it with the "
                     "rollback and it could not be rebuilt from its record - its "
                     "old definition is echoed in the message above"]
                    if not sketch_usable else
                    ["Change the sketch's offset or profile, then retry: both "
                     "directions were measured and neither grew the body, so the "
                     "same call builds nothing again"
                     + ("; the sketch was rebuilt, so the name still resolves"
                        if sketch_name and not survived else "")]
                ),
            )

        self.conn.refresh_display()
        if up_to is not None:
            span = ("to the first face met" if up_to["mode"] == "up_to_next"
                    else f"to Plane{str(up_to['plane']).upper()}")
        elif two_sided:
            span = (f"{first_side:.3f} mm one way + {second_side:.3f} mm the "
                    f"other (total {first_side + second_side:.3f} mm)")
        else:
            span = ("total %.3f mm, %0.3f each side" % (height, height / 2.0)
                    if symmetric else "%.3f mm" % height)
        if took is None:
            # No volume, no verdict - same rule as pocket and hole. And when CATIA
            # also raised, "no volume" plus "update failed" is not an ok:true.
            return self._unverified(
                "pad", str(pad.Name), f"{span} ({direction})",
                volume_note or "the volume came back empty", update_error,
                ["the profile is the first thing to check: catia_close_sketch "
                 "reports an open outline or a self-crossing one",
                 "a pad on a profile that crosses itself builds a broken solid "
                 "without failing - that is what makes this route look healthy "
                 "until the next feature"])
        note = ""
        gain = None
        if before is not None and after is not None:
            gain = after - before
            note = (f" Volume {before:.1f} -> {after:.1f} mm3 "
                    f"(delta {gain:+.1f}).")
            if gain > 0:
                if up_to is not None:
                    note += self._up_to_note(sketch, up_to, gain)
                else:
                    sweep = (first_side + second_side) if two_sided else height
                    note += self._pad_profile_note(sketch, sweep, gain)
        if update_error is not None:
            note += (" (CATIA raised during the update, but the solid did grow "
                     "and the feature is kept.)")
        if flipped:
            note += (" (direction auto-flipped to reach material: the requested "
                     "side was empty, and the same feature keeps the material it "
                     "was asked for on the other side)")
        if insert is not None:
            # Reads the tree back: the volume says the material is there, and only
            # the tree says WHERE in the history it went.
            note += self._verify_insertion(part, body, [pad], insert)
        pad_warnings: list[str] = []
        if zero_material_delta:
            note += " (zero_material_delta: valid buried pad kept inside existing solid)"
            pad_warnings.append("zero_material_delta")
        msg = (f"Pad created: {span} ({direction}). Feature: '{pad.Name}'"
               f"{note}{append_note}")
        return success_result(
            "catia_pad",
            msg,
            data={
                "feature_name": str(pad.Name),
                "sketch_name": str(getattr(sketch, "Name", "") or ""),
                "direction": str(direction),
                "span": span,
                "height": height,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "delta_mm3": gain,
                "delta_volume_mm3": gain,
                "flipped": bool(flipped),
                "zero_material_delta": bool(zero_material_delta),
            },
            warnings=pad_warnings,
            modified=True,
        )

    def _recorded_profile(self, sketch: Any) -> tuple[float, list[str]] | None:
        """The sketch's area from the DRAWING record, when the record can say it.

        Only rectangles and circles: an arc or a spline is stored as points, and
        an area computed from a chord would be a number nobody measured. The
        record is written by this server's own sketching tools, so a sketch drawn
        elsewhere answers None - which every caller treats as "no note" rather
        than as "zero".
        """
        try:
            name = str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - a note, not a measurement
            return None
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        total = 0.0
        shapes: list[str] = []
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "rectangle":
                width = abs(float(element.get("x2", 0.0))
                            - float(element.get("x1", 0.0)))
                depth = abs(float(element.get("y2", 0.0))
                            - float(element.get("y1", 0.0)))
                if width <= 0 or depth <= 0:
                    return None
                total += width * depth
                shapes.append(f"{width:g} x {depth:g}")
            elif kind == "circle":
                radius = float(element.get("radius", 0.0) or 0.0)
                if radius <= 0:
                    return None
                total += math.pi * radius * radius
                shapes.append(f"circle D{2 * radius:g}")
            else:
                # An arc or a spline: the record holds its points, not its area.
                return None
        if total <= 0 or not shapes:
            return None
        return total, shapes

    def _pad_profile_note(self, sketch: Any, sweep: float, added: float) -> str:
        """How much of the pad's OWN prism the body actually gained.

        A pad can add at most ``profile area x sweep``, because the prism IS the
        material it can reach - a union never invents volume outside the operand.
        Measured on B30 2026-12-03, two documents, one variable each: an 800 mm2
        profile padded 40 mm symmetric, the prism 30 mm clear of a 40x20x40 body,
        grew it by exactly +32000.0000 mm3 (100 % of the prism); the same prism
        straddling the body's own volume grew it by +16000.0000 (50 %). No
        configuration of `catia_pad` can exceed the prism, so "extra material
        outside the profile" is not a failure mode this tool has.

        The 2026-12-02 report (F-7) read its +40613.6 mm3 as +8613.6 mm3 of
        "material hanging outside the part", against an expected 32000. Its own
        numbers say otherwise: 40613.6 mm3 over a 40 mm sweep is a 1015.34 mm2
        profile, i.e. 100 % of a bigger prism - the pad was where the plane's
        -30 mm offset put it, and the 800 mm2 in the expectation was not the
        profile the sketch held. This note prints the profile's area, the prism
        and the share so that arithmetic is one glance instead of a re-measure.

        Silent unless every contour in the sketch is a rectangle or a circle
        (the only shapes whose area the drawing record holds): with an arc or a
        spline in the profile a number here would be invention. Several contours
        are summed, and the note says the sum double-counts an overlap.
        """
        parsed = self._recorded_profile(sketch)
        if parsed is None or sweep <= 0 or added <= 0:
            return ""
        total, shapes = parsed
        prism = total * sweep
        if len(shapes) == 1:
            profile = f"Profile: {shapes[0]} = {total:.3f} mm2, sweep {sweep:g} mm"
        else:
            profile = (f"Profile: {len(shapes)} contours = {total:.3f} mm2 (sum - "
                       "an overlap between them is counted twice), "
                       f"sweep {sweep:g} mm")
        share = added / prism
        note = f" {profile} -> at most {prism:.1f} mm3."
        if share > 1.02:
            return note + (
                f" The pad added {added:.1f} mm3, MORE than that, which the prism "
                "cannot hold: the drawing record and the build disagree about the "
                "profile (a sketch drawn outside this server, or contours the "
                "record does not hold), so this volume is UNVERIFIED - check it "
                "with catia_get_inertia before building on it.")
        if share >= 0.995:
            return note + (
                f" The pad added {added:.1f} mm3 = {share * 100:.0f}% of it: the "
                "WHOLE prism is new material, none of it landed inside the body "
                "that was already there. That is a boss standing on its own - legal, "
                "and if you meant it to grow out of the body, the sketch plane's "
                "offset is what put it there.")
        if share <= 0.005:
            return note + (
                f" The pad added {added:.1f} mm3, under 1% of it: the prism is "
                "almost entirely inside material that was already there.")
        return note + (
            f" The pad added {added:.1f} mm3 = {share * 100:.0f}% of it; the rest "
            "overlapped material that was already there.")

    def _volume_probe(self, part: Any, body: Any) -> tuple[float | None, str | None]:
        """Measure the body's volume in mm3, or explain why it cannot be.

        ``_body_volume_mm3`` is the terse form for callers that only need the
        number. A caller that has to tell the user "not verified" owes them the
        reason: a 2026-10-23 report got "volume verification unavailable on this
        installation" for a cut that the same installation verified fine one
        turn later, and had no way to tell whether the installation, the
        document or the solid was at fault.
        """
        try:
            doc = part.Parent
            try:
                spa = doc.GetWorkbench("SPAWorkbench")
            except AttributeError:
                spa = self.conn.app.GetWorkbench("SPAWorkbench")
        except Exception as exc:  # noqa: BLE001 - the reason is the payload
            return None, f"the SPAWorkbench (space analysis) would not open: {exc}"
        try:
            ref = part.CreateReferenceFromObject(body)
        except Exception as exc:  # noqa: BLE001
            return None, f"no reference could be made to the body: {exc}"
        try:
            volume = spa.GetMeasurable(ref).Volume
        except Exception as exc:  # noqa: BLE001
            return None, f"the measurable's Volume failed: {exc}"
        if volume is None:
            return None, "the measurable returned no volume"
        return volume * 1e9, None  # m3 -> mm3

    def _unverified(self, kind: str, feature_name: str, created: str,
                    why: str, update_error: Any,
                    next_actions: list[str]) -> str:
        """The "no volume, no verdict" sentence - or a refusal when CATIA said so.

        A reply of ``ok: true`` that also contains "UpdateObject failed" is worse
        than a failure: the 2026-11-13 report's pad answered exactly that, run_plan
        carried on for ten steps, and the first symptom showed up at
        ``catia_fillet`` as "the active body has no edges to fillet yet" - a
        sentence about the wrong feature. The root cause was one step earlier.

        So the two situations are kept apart:

        * CATIA did not raise, only the volume was unreadable -> ``UNVERIFIED``
          (the feature may well be right; saying "failed" would be a guess).
        * CATIA raised AND the volume is unreadable -> nothing supports the claim
          that material exists, so this refuses. The node stays in the tree (it
          may be the only record of what was asked for), the part is marked as in
          error for ``catia_list_bodies``, and the caller is told not to build on
          it.
        """
        if update_error is None:
            return (f"UNVERIFIED: {kind} '{feature_name}' was created: {created}. "
                    f"It could not be checked against the body volume ({why}), so "
                    "it is reported on CATIA's return alone - check the geometry "
                    "before relying on it.")
        self._note_part_error(str(update_error))
        raise FeatureRejected(
            f"CATIA failed to update the part after building this {kind} "
            f"('{feature_name}', {created}): {update_error}. The node is in the "
            f"tree but the solid was not rebuilt, and the body volume could not be "
            f"measured ({why}) - so nothing here shows that material was added or "
            "removed. Every later feature that depends on this one inherits the "
            "error, and CATIA keeps answering with the last good volume, so the "
            "next few calls can look fine. Do not build on this reply.",
            next_actions=next_actions + [
                "catia_update_part names every element that fails to update; run "
                "it now, before the next feature - it points at THIS node",
                "catia_close_sketch on the profile: an open or self-crossing "
                "outline is the usual reason a pad or pocket will not rebuild",
                "catia_delete_feature on the node if the profile is wrong, then "
                "draw the profile again - a kept node in error makes every later "
                "update fail as well",
            ], rolled_back=False, code="UPDATE_FAILED")

    def _note_part_error(self, message: str | None) -> None:
        """Remember whether the part is known to be in an update-error state.

        ``catia_list_bodies`` reads it: CATIA keeps answering with the last valid
        volume and face count while the tree is broken (2026-11-10: 168607.5 mm3
        reported twice on a part whose update had already failed).
        """
        try:
            self.conn.part_in_error = message
        except Exception:  # noqa: BLE001 - a double without the attribute
            pass

    def _body_volume_mm3(self, part: Any, body: Any) -> float | None:
        """Measure the body's solid volume in mm3, or None if unavailable."""
        return self._volume_probe(part, body)[0]

    def _body_gap_mm(self, part: Any, one: Any, other: Any) -> float | None:
        """Closest distance between two bodies in mm, or None if unmeasurable.

        Already in mm: GetCOG and GetMinimumDistance come back in the document's
        length unit while Volume and Area are MKS (field-verified 2026-10-13).
        None is not "touching" - the caller has to keep the two apart, because a
        distance that could not be read must not refuse a legitimate cut.
        """
        try:
            doc = part.Parent
            try:
                spa = doc.GetWorkbench("SPAWorkbench")
            except AttributeError:
                spa = self.conn.app.GetWorkbench("SPAWorkbench")
            return float(spa.GetMeasurable(
                part.CreateReferenceFromObject(one)).GetMinimumDistance(
                    part.CreateReferenceFromObject(other)))
        except Exception:  # noqa: BLE001 - unmeasurable is a valid answer
            return None

    @staticmethod
    def _body_is_empty(body: Any) -> bool:
        """True when the body has no solid yet - so its volume is 0, not unknown."""
        try:
            return body.Shapes.Count == 0
        except Exception:  # noqa: BLE001 - unresolved counts as "not known to be empty"
            return False

    def _pocket(self, args: dict[str, Any]) -> str:
        if args.get("limit1") is not None or args.get("limit2") is not None:
            return self._pocket_two_sided(args)
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        insert = self._insert_plan(part, body, args.get("insert_after"))
        append_note = ""
        if insert is not None and not insert["downstream"]:
            append_note = (f" insert_after='{insert['name']}' is already the LAST "
                           "feature of this body, so the new feature would land at "
                           "the end anyway - this was an ordinary append.")
            insert = None
        if insert is not None:
            part.InWorkObject = insert["target"]

        sketch = self._get_last_sketch(args.get("sketch_name"))
        requested_name = args.get("sketch_name")
        self._refuse_open_curves(sketch, bool(args.get("allow_open_curves", False)),
                                 self._open_tolerance(args))
        through_all = bool(args.get("through_all")) and "depth" not in args
        depth = args.get("depth", 0)
        reverse = args.get("direction") == "reverse"
        symmetric = bool(args.get("symmetric", False)) or args.get("direction") == "both"

        before, volume_note = self._volume_probe(part, body)

        # CATIA is not consistent between Pad and Pocket here, measured on
        # V5-6R2020 B30:
        #   Pad + IsSymmetric    -> a mirrored EXTENT, each side gets the full
        #                           dimension (r=10, height=10 -> y -10..+10).
        #   Pocket + IsSymmetric -> accepted and ignored, the cut stays one-sided.
        # Measured on the drone body: a "mid-plane cut 38.1" passed as 19.05 with
        # IsSymmetric removed 5 609.6 mm3, exactly the single-sided 19.05 figure
        # (4 x pi x 4.826^2 x 19.05 = 5 575.4), not the 11 150.9 a 38.1 cut gives.
        # So a mid-plane cut is built as two one-sided cuts, depth/2 each.
        half = depth / 2.0 if symmetric else depth
        pocket = sf.AddNewPocket(sketch, 0 if through_all else half)
        if through_all:
            # catUpToLastLimit: CATIA works out the extent itself, so the cut
            # reaches through whatever thickness the solid has.
            pocket.FirstLimit.LimitMode = 2
        # A pocket cuts on one side of the profile's support plane only, so
        # the orientation is set explicitly in both cases (field-verified:
        # the wrong side produces a tree feature that removes nothing).
        pocket.DirectionOrientation = 1 if reverse else 0
        update_error = self._update_placed(part, pocket, insert)
        after, took = self._settle(part, body, before, expect="subtract")

        explicit_direction = "direction" in args or symmetric
        auto_flip = bool(args.get("auto_flip", True))
        flipped = False
        single_sided = False
        if auto_flip and took is False and symmetric:
            # A mid-plane cut where one half is air: the primary side removed
            # nothing, but the other side has material. Honor the half that
            # exists and say so - failing the whole feature (which is what
            # happened to the reporter) leaves a 2-feature hole to patch by hand.
            pocket.DirectionOrientation = 0 if reverse else 1
            retry_error = self._update_placed(part, pocket, insert)
            after, retook = self._settle(part, body, before, expect="subtract")
            if retook:
                flipped = True
                took = True
                single_sided = True
                update_error = retry_error
        if auto_flip:
            if took is False and not symmetric and not reverse:
                # Nothing was removed on the side that was asked for. `direction:
                # "normal"` names the DEFAULT side, so it is not a pin and this
                # flips - that is what the reporter needed: measured 2026-11-07, a
                # frame sketch whose material sat on the +Y side of a plane with
                # normal -Y answered NO_MATERIAL for "normal" and cut for "reverse",
                # so the caller had to find the flip by hand. `reverse` stays
                # literal ("reverse means reverse", 0.3.5) - asking for the air side
                # is an error, and the next_actions below name the way back.
                pocket.DirectionOrientation = 0 if reverse else 1
                retry_error = self._update_placed(part, pocket, insert)
                after, retook = self._settle(part, body, before, expect="subtract")
                if retook:
                    flipped = True
                    took = True
                    update_error = retry_error
                else:
                    # Air on both sides: put the requested orientation back so the
                    # tree reflects the original intent, then roll back below.
                    pocket.DirectionOrientation = 1 if reverse else 0
                    self._update_placed(part, pocket, insert)
                    after = self._body_volume_mm3(part, body)
                    took = False

        if took is False:
            if insert is not None:
                self._insert_rejected(part, body, pocket, sketch, insert,
                                      update_error, before, after)
            # Nothing was removed. Two different stories used to be told here,
            # and one of them was a lie: UpdateObject can raise *after* the cut
            # is already in the geometry. Deciding on the volume keeps the
            # message and the model in agreement whichever way CATIA behaved.
            # THE NAME IS READ BEFORE THE ROLLBACK (2026-12-17 report, issue
            # 4). Measured on B30 2026-12-17: created with
            # catia_create_sketch(name='SK_selfx'), pocket fails, CATIA takes
            # the sketch - and the dead COM handle then answers `.Name` with
            # the auto-number it had before the rename ('草图.2'). The drawing
            # record is keyed by the name it was drawn under (doc::SK_selfx),
            # so reading the name after the delete missed it and the reply said
            # "this session holds no drawing record for it" about a sketch that
            # HAD one. The other three rollback paths (pad up-to, insert,
            # pad no-material) already read it before the delete.
            sketch_name = getattr(sketch, "Name", None)
            gone = self._remove_feature(part, pocket, body)
            survived = self._sketch_present(part, sketch)
            side = ("the requested direction" if explicit_direction
                    else "either direction")
            recovery, sketch_usable = self._recover_lost_sketch(
                part, body, sketch_name, survived, requested=requested_name)
            raise FeatureRejected(
                f"The pocket removed no material in {side}, so it was "
                + ("rolled back" if gone else
                   "left in the tree (the dead feature could NOT be deleted - "
                   "close the document without saving)")
                + f" (volume stayed {before:.1f} mm3)."
                + recovery
                + self._contour_census(sketch, sketch_name)
                + self._touching_loops_note(sketch, sketch_name)
                + self._overlapping_loops_note(sketch, sketch_name)
                + self._material_offset_hint(sketch, sketch_name)
                + " Two usual causes: the "
                "profile does not intersect the solid (a face sketch whose "
                "local coordinates do not land on the material - put the sketch "
                "on a datum plane with an offset instead), or the profile is "
                "not closed"
                # `through_all` is a different animal: CATIA works the extent
                # out itself ("up to last"), and on a sketch whose support is a
                # datum or frame plane - rather than a face of the solid - that
                # extent can come back empty while the same profile cuts fine
                # with an explicit depth (reported 2026-11-07, P4: the reporter's
                # three other through-cuts all worked once they used depth).
                # This package cannot reproduce it yet, so it says what was
                # measured and names the way out instead of blaming the profile.
                + (" A `through_all` cut lets CATIA work out its own extent, and "
                   "that is the part that can come back empty when the sketch "
                   "sits on a datum/frame plane rather than on a face of the "
                   "solid: retry the SAME profile with an explicit depth "
                   "(direction='both', depth well past the body) before "
                   "changing any geometry - that is measured to work on the "
                   "2026-11-07 case." if through_all else "")
                + (f". Original error: {update_error}" if update_error else "."),
                rolled_back=gone,
                next_actions=(
                    # A retry is only worth suggesting while there is a sketch to
                    # retry with. The report's M3 hit exactly this: the message
                    # said the sketch could not be rebuilt and the envelope still
                    # said "retry once with direction='normal'".
                    ["Draw the sketch again before retrying: CATIA took it with the "
                     "rollback and it could not be rebuilt from its record - its "
                     "old definition is echoed above"]
                    if not sketch_usable else
                    ["Retry the same profile with an explicit depth instead of "
                     "through_all - catia_pocket(depth=20000, direction='both') - "
                     "because a through_all extent can come back empty on a "
                     "datum/frame sketch while the profile itself is fine"]
                    if through_all else
                    (["Retry once with direction='normal': the profile may sit "
                      "with all its material on the other side of the sketch "
                      "plane. Measured 2026-11-07 on a frame sketch - 'reverse' "
                      "removed nothing while 'normal' cut, on the same profile"]
                     if reverse else
                     ["Change the profile or the sketch's offset so the cut meets "
                      "material, then retry: the same call removes nothing again"])
                ),
            ) from (update_error or None)

        self.conn.refresh_display()

        mirror = None
        if symmetric and not single_sided:
            # The other half of the cut. Same sketch, opposite side.
            mirror = sf.AddNewPocket(sketch, 0 if through_all else half)
            if through_all:
                # 'through all' reaches only one way from the sketch plane, so
                # a "both directions" through-cut came back at exactly half the
                # expected volume (measured 2026-10-23: Ø12.7 x 25.4 read
                # 1608.8 mm3 instead of 3217.6). Two up-to-last cuts is what
                # "through, both ways" means.
                mirror.FirstLimit.LimitMode = 2
            mirror.DirectionOrientation = 0 if reverse else 1
            self._try_update(part, mirror)
            new_after = self._body_volume_mm3(part, body)
            if (
                after is not None
                and new_after is not None
                and new_after >= after        # that side was air
            ):
                # A mid-plane cut from a face into open space removes material on
                # one side only. Keep the tree honest: drop the empty feature.
                self._remove_feature(part, mirror, body)
                mirror = None
            else:
                after = new_after

        if before is not None and after is not None:
            removed = before - after
            if removed <= 0:
                # Unreachable while _settle and this measurement agree, but a
                # race between them would otherwise report a success for a cut
                # that did nothing.
                message = (
                    f"FEATURE_NO_EFFECT: pocket '{pocket.Name}' was created in "
                    f"the tree but removed no material"
                    + (" in the requested direction" if explicit_direction
                       else " in either direction")
                    + f" (volume stayed {before:.1f} mm3). Check that the "
                    "profile intersects the solid."
                )
                return operation_result(
                    tool="catia_pocket", ok=False, code="FEATURE_NO_EFFECT",
                    message=message, modified=False,
                    data={"feature": str(pocket.Name),
                          "volume_before_mm3": before})
            flip_note = (" (the requested side had no material, so the cut was "
                         "auto-flipped - catia_pad has always behaved this way)"
                         if flipped else "")
            if single_sided:
                flip_note = (" (only one side of the sketch plane had material, so "
                             "this is a single-sided cut despite symmetric=true)")
            if update_error is not None:
                flip_note += (" (CATIA raised during the update, but the cut is "
                              "in the geometry - kept)")
            extent = self._pocket_extent(through_all, depth, symmetric)
            names = f"'{pocket.Name}'" if mirror is None else \
                f"'{pocket.Name}' + '{mirror.Name}' (two one-sided cuts)"
            # The second cost of a mid-plane cut, said where the second feature
            # appears (2026-11-21 report P1-13). It is not a guess: `mirror` only
            # exists when the OTHER side also removed material, which means the
            # sketch plane is inside the solid - and then every face the profile
            # crosses has a seam at that plane. The reported part is the evidence:
            # 37 faces against the source's 33, the extra ones arriving in pairs.
            topology_note = (
                "" if mirror is None
                else self._midplane_topology_note(mirror))
            outcome = (
                f"Pocket {names} created: {extent}{flip_note}. "
                f"Removed {removed:.1f} mm3 ({before:.1f} -> {after:.1f})."
                + topology_note
                + self._pocket_area_note(sketch, depth, through_all, symmetric,
                                         single_sided))
            if insert is not None:
                outcome += self._verify_insertion(
                    part, body, [pocket] + ([mirror] if mirror is not None else []),
                    insert)
            return success_result(
                "catia_pocket", outcome + append_note,
                data={"feature": str(pocket.Name),
                      "feature_name": str(pocket.Name),
                      "mirror": str(mirror.Name) if mirror is not None else None,
                      "volume_before_mm3": before,
                      "volume_after_mm3": after,
                      "removed_mm3": round(float(removed), 4),
                      "delta_volume_mm3": round(float(after - before), 4)})
        # No volume, no verdict: say which measurement failed rather than
        # blaming "this installation" for a cut the same session may verify on
        # the next call. A raised update next to an unreadable volume is a
        # refusal, not an ok:true - see _unverified.
        extent = self._pocket_extent(through_all, depth, symmetric)
        why = volume_note or "the volume came back empty"
        verdict = self._unverified(
            "pocket", str(pocket.Name), extent, why, update_error,
            ["catia_close_sketch on the profile: an open outline or one that "
             "crosses itself is the usual reason a cut will not rebuild",
             "a through_all cut whose sketch sits on a datum plane can come back "
             "empty while the same profile cuts with an explicit depth"])
        return success_result("catia_pocket", verdict, code="UNVERIFIED",
                              data={"feature": str(pocket.Name),
                                    "feature_name": str(pocket.Name)})

    @staticmethod
    def _midplane_topology_note(mirror: Any) -> str:
        """What the second one-sided cut can cost in FACES - measured both ways.

        The 2026-11-21 report (P1-13) counted faces as its acceptance criterion
        and got 37 where the source had 33, all of the excess arriving as
        duplicate pairs at the sketch plane. That is the report's number. What
        this build does NOT do is split on every mid-plane cut: the same window
        cut through from the mid-plane of a 100x60x20 block answered 10 faces on
        B30 2026-11-21, exactly like the one-sided cut from the top. Both
        measurements are here because a note that promises a split would be as
        wrong as one that denies it.
        """
        if mirror is None:
            return ""
        return (
            " Two one-sided cuts is what a mid-plane cut has to be on this build "
            "(Pocket + IsSymmetric is ignored), and the pair CAN cost faces: the "
            "2026-11-21 report's P01 skirt window came back with 37 faces against "
            "the source's 33, the extras arriving as duplicate pairs (28.901 and "
            "1191.621 mm2). A controlled through-cut from the mid-plane of a "
            "100x60x20 block did NOT split anything when measured here - 10 faces, "
            "the same as the one-sided cut - so the split depends on the geometry "
            "rather than on 'both' alone. If a face count is your yardstick, cut "
            "one side from an offset plane instead.")

    def _pocket_two_sided(self, args: dict[str, Any]) -> str:
        """A pocket with two different depths - one feature, two limits.

        `depth`/`through_all` and the limit pair are different forms of the same
        request, so mixing them is refused here, before CATIA is touched. The
        report that asked for this (2026-11-19, P1-1) had to build two pads for a
        SolidWorks asymmetric extrude, and the SAME report then measured the
        split's cost at zero faces - 72/191/120 both ways, because CATIA merges
        the coplanar walls. What one feature buys is a shorter tree and the
        volume, not fewer faces.
        """
        if "depth" in args or args.get("through_all"):
            raise ArgumentRejected(
                "'limit1'/'limit2' are the two-sided form and 'depth'/'through_all' "
                "are the one-sided ones - pass one form or the other. Nothing was "
                "created.", code="BAD_ARGUMENT", stage="validate", modified=False)
        try:
            first_side = float(args.get("limit1") or 0.0)
            second_side = float(args.get("limit2") or 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"limit1={args.get('limit1')!r} / limit2={args.get('limit2')!r} are "
                "not numbers; both are lengths in mm. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from error
        if first_side < 0 or second_side < 0:
            raise ArgumentRejected(
                f"limit1={first_side:g} / limit2={second_side:g}: both are LENGTHS, "
                "so neither can be negative - use 'direction' to say which side "
                "limit1 counts on. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if first_side <= 0 and second_side <= 0:
            raise ArgumentRejected(
                "limit1 and limit2 are both 0, so the cut would remove nothing. "
                "Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if args.get("symmetric") or args.get("direction") == "both":
            raise ArgumentRejected(
                "'symmetric'/'direction=\"both\"' already mean 'the same depth both "
                "ways'; with limit1/limit2 the two depths are given explicitly. "
                "Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory
        insert = self._insert_plan(part, body, args.get("insert_after"))
        append_note = ""
        if insert is not None and not insert["downstream"]:
            append_note = (f" insert_after='{insert['name']}' is already the LAST "
                           "feature of this body, so the new feature would land at "
                           "the end anyway - this was an ordinary append.")
            insert = None
        if insert is not None:
            part.InWorkObject = insert["target"]
        sketch = self._get_last_sketch(args.get("sketch_name"))
        self._refuse_open_curves(sketch, bool(args.get("allow_open_curves", False)),
                                 self._open_tolerance(args))
        reverse = args.get("direction") == "reverse"
        if reverse or first_side <= 0:
            first_side, second_side = second_side, first_side
            reverse = True

        before, volume_note = self._volume_probe(part, body)
        pocket = sf.AddNewPocket(sketch, first_side)
        if second_side > 0:
            try:
                pocket.SecondLimit.Dimension.Value = second_side
            except Exception as error:  # noqa: BLE001 - reported, not hidden
                self._remove_feature(part, pocket, body)
                raise CodedError(
                    "CATIA refused to give this Pocket a second limit "
                    f"({str(error).splitlines()[0][:120]}), so the two-sided cut "
                    "would have been silently one-sided. The feature was removed "
                    "again. Build it as two one-sided pockets instead and expect "
                    "the face the sketch plane leaves behind.",
                    code="POCKET_SECOND_LIMIT_UNSUPPORTED", stage="execute",
                    modified=False) from error
        pocket.DirectionOrientation = 1 if reverse else 0
        update_error = self._update_placed(part, pocket, insert)
        after, took = self._settle(part, body, before, expect="subtract")
        if took is False:
            if insert is not None:
                self._insert_rejected(part, body, pocket, sketch, insert,
                                      update_error, before, after)
            # the notes below are read from the record by NAME, and CATIA may
            # take the sketch with the rollback - read the name first (the
            # 2026-12-18 finding on the single-sided branch: dead handles answer
            # 草图.2, the pre-rename auto id, and every note came out empty)
            sketch_name = getattr(sketch, "Name", None)
            gone = self._remove_feature(part, pocket, body)
            stayed = (f"The volume stayed {before:.1f} mm3."
                      if before is not None else
                      f"The volume could not be measured ({volume_note}).")
            raise FeatureRejected(
                f"The two-sided pocket removed no material ({stayed}) and was "
                f"rolled back{'' if gone else ' (it could not be removed)'}."
                + self._contour_census(sketch, sketch_name)
                + self._touching_loops_note(sketch, sketch_name)
                + self._overlapping_loops_note(sketch, sketch_name)
                + self._material_offset_hint(sketch, sketch_name)
                + " Check "
                "that the profile is closed and that the cut passes through "
                "material on at least one of the two sides.",
                rolled_back=gone)
        self.conn.refresh_display()
        removed = (f"{before - after:.1f} mm3" if before is not None
                   and after is not None else "an unmeasured amount")
        placed = (self._verify_insertion(part, body, [pocket], insert)
                  if insert is not None else "")
        message = (f"Pocket created: {first_side:.3f} mm one way + "
                   f"{second_side:.3f} mm the other (total "
                   f"{first_side + second_side:.3f} mm), removed {removed}. Feature: "
                   f"'{pocket.Name}'{placed}{append_note}")
        return success_result(
            "catia_pocket",
            message,
            data={
                "feature": str(pocket.Name),
                "feature_name": str(pocket.Name),
                "limit1_mm": first_side,
                "limit2_mm": second_side,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "removed_mm3": (
                    round(float(before - after), 4)
                    if (before is not None and after is not None) else None
                ),
                "delta_volume_mm3": (
                    round(float(after - before), 4)
                    if (before is not None and after is not None) else None
                ),
            },
        )

    def _material_offset_hint(self, sketch: Any, name: str | None = None) -> str:
        """Where the material is along this sketch's normal, when a cut finds none.

        A8 (2026-12-04 report): their P11 sketched on zx (y=0) while the solid sat
        at y -15.719..-10.219, so the pocket answered NO_MATERIAL - and the reply
        listed contour coordinates but not the ONE number that fixes it. The
        sketch's own placement says which axis its normal is (the record keeps
        plane + offset), and two exact extremes along that axis say where the
        material starts.

        Cost and risk: only on the failure path, and every step is guarded - a
        hint must never turn a NO_MATERIAL into a different error. The extremes go
        through the plane-gap route in the measurement module, which REFUSES on a
        body that does not reach the datum planes; that refusal is caught here.
        """
        try:
            record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
                f"{self.conn.active_document.Name}::"
                f"{name if name is not None else getattr(sketch, 'Name', '')}")
            placement = (record or {}).get("placement") or {}
            # The record's spelling, not a guess: sketch_frames.frame_of reads
            # 'base' + 'distance' (see BASES), and a hint that reads the wrong two
            # keys silently returns "" instead of an offset.
            plane = str(placement.get("base") or "").lower()
            offset = float(placement.get("distance") or 0.0)
        except Exception:  # noqa: BLE001 - no record, no hint
            return ""
        axis = {"xy": "z", "yz": "x", "zx": "y"}.get(plane)
        if axis is None:
            return ""
        try:
            from catia_mcp.tools.measurement import MeasurementTools
            part = conn_part = self.conn.get_active_part()
            body = self._prepare_body(part) if hasattr(self, "_prepare_body") else None
            holder = body if body is not None else conn_part.MainBody
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            # 0.3.203 (2026-12-23 report B2): the reference used to be the
            # BODY, and a plane-to-body distance on this build also sees the
            # body's unconsumed sketches - the sketch on y=-60 made the
            # 'material' span read y -60.000..20.103, which turned a real
            # NO_MATERIAL into 'the plane is INSIDE the material range'.
            # The tip (last) feature carries the accumulated solid and no
            # sketch wires: measured on B30 in the 2026-12-23 glasses run,
            # body reference y +0.02..1.02 wrong, last-feature reference
            # matched the mesh (0.195 mm chord).
            reference_object = holder
            try:
                tip_shapes = holder.Shapes
                if int(tip_shapes.Count) > 0:
                    reference_object = tip_shapes.Item(int(tip_shapes.Count))
            except Exception:  # noqa: BLE001 - fall back to the body
                reference_object = holder
            reference = part.CreateReferenceFromObject(reference_object)
            ruler = MeasurementTools(self.conn)
            low = ruler._extreme_along(part, spa, reference, f"-{axis}", 0.001)
            high = ruler._extreme_along(part, spa, reference, f"+{axis}", 0.001)
        except Exception:  # noqa: BLE001 - a hint is not worth an error
            return ""
        low_mm = low.get("extreme_mm")
        high_mm = high.get("extreme_mm")
        if low_mm is None or high_mm is None:
            return ""
        where = f"the material spans {axis} {low_mm:.3f}..{high_mm:.3f} mm"
        origin = {"xy": (0.0, 0.0, offset), "yz": (offset, 0.0, 0.0),
                  "zx": (0.0, offset, 0.0)}.get(plane)
        plane_note = (
            f" Sketch plane: origin ({origin[0]:g}, {origin[1]:g}, {origin[2]:g}) "
            f"mm, H/V/normal = {axis} datum plane, normal along {axis}."
            if origin is not None else "")
        if low_mm <= offset <= high_mm:
            return (f" WHERE THE MATERIAL IS: {where} (solid envelope, tip "
                    f"feature reference).{plane_note} This sketch's plane sits "
                    f"at {axis}={offset:.3f} - INSIDE that range, so the plane is "
                    "not the problem: the profile is (closed? on the material's "
                    "side?) or the extent is (try through_all, or a depth that "
                    "reaches the far face).")
        gap = low_mm - offset if offset < low_mm else offset - high_mm
        direction = "above" if offset < low_mm else "below"
        sign = "" if offset < low_mm else "-"
        return (f" WHERE THE MATERIAL IS: {where} (solid envelope, tip feature "
                f"reference).{plane_note} This sketch's plane sits at "
                f"{axis}={offset:.3f}, which is {gap:.3f} mm {direction} the solid. "
                f"Put the sketch ON the material - offset {sign}{abs(low_mm if offset < low_mm else high_mm):.3f} "
                f"reaches the near face - or allow the cut to run both ways.")

    def _contour_census(self, sketch: Any, name: str | None = None) -> str:
        """Name every closed contour the sketch's record holds, and where it is.

        The 2026-12-02 report (F-5) lost two Ø24 holes to a `NO_MATERIAL` that
        said only "the pocket removed no material": with three circles on one
        datum plane it could not tell "0 of 3 reached the material" from "all
        three did and the extent missed", so it re-measured volumes by hand to
        find out. The record this server keeps for every sketch it draws already
        holds each contour's own coordinates - so the reply can list them.

        Only rectangles and circles get a position: the record holds an arc's
        points rather than its area, and inventing a centre for a chain of them
        would be a number the caller cannot check. What cannot be placed is
        COUNTED, not dropped, so "3 contours" never secretly means "3 of 5".
        """
        try:
            sketch_name = name if name is not None else str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - a note, not a measurement
            return ""
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{sketch_name}") or {}
        elements = record.get("elements") or []
        if not elements:
            return ""
        listed: list[str] = []
        total = 0.0
        unplaced = 0
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "rectangle":
                width = abs(float(element.get("x2", 0.0))
                            - float(element.get("x1", 0.0)))
                depth = abs(float(element.get("y2", 0.0))
                            - float(element.get("y1", 0.0)))
                area = width * depth
                if area <= 0:
                    unplaced += 1
                    continue
                centre = ((float(element.get("x1", 0.0))
                           + float(element.get("x2", 0.0))) / 2.0,
                          (float(element.get("y1", 0.0))
                           + float(element.get("y2", 0.0))) / 2.0)
                listed.append(f"{width:g} x {depth:g} at "
                              f"({centre[0]:.3f}, {centre[1]:.3f}), "
                              f"{area:.3f} mm2")
                total += area
            elif kind == "circle":
                radius = float(element.get("radius", 0.0) or 0.0)
                if radius <= 0:
                    unplaced += 1
                    continue
                listed.append(f"circle D{2 * radius:g} at "
                              f"({float(element.get('cx', 0.0)):.3f}, "
                              f"{float(element.get('cy', 0.0)):.3f}), "
                              f"{math.pi * radius * radius:.3f} mm2")
                total += math.pi * radius * radius
            else:
                unplaced += 1
        if len(listed) < 2:
            # One contour has nothing to compare itself with, and the message
            # around this note already names the profile's single cause.
            return ""
        note = (f" The sketch holds {len(listed)} closed contour(s), "
                f"{total:.3f} mm2 in total: " + "; ".join(listed)
                + " (sketch coordinates, in the sketch's own frame). A cut that "
                "removed 0 mm3 means either none of these positions reached the "
                "material, or they did and the cut's extent missed - so compare "
                "them with catia_get_bounding_box of the body, and with the face "
                "the cut was aimed at.")
        if unplaced:
            note += (f" {unplaced} further element(s) are not a rectangle or a "
                     "circle; the record holds their points but not a contour this "
                     "note can place.")
        return note

    def _overlapping_loops_note(self, sketch: Any, name: str | None = None) -> str:
        """Two closed loops that PARTIALLY overlap in one sketch - and the union route.

        2026-12-17 report, issue 6 (P2): a keyway (D12 circle overlapping a
        rectangle) in one sketch closed with a warning, then pocketed to
        NO_MATERIAL - and the pocket reply said only "check the profile is
        closed" (the census/touching notes were read off a dead handle after
        the rollback, so they came out empty too). Measured on B30 2026-12-18:
        the same pair as TWO sketches, one pocket each, removed 1500.724 mm3
        against 1500.724 mm3 analytic union - the union of two extrusions IS
        the merged opening, so no 2D boolean kernel is needed. This names the
        loops and gives that route; a single merged outline is possible but its
        crossing points have to be computed.

        A loop INSIDE another (a plate with a bore) is a hole, not an overlap,
        and returns "" - pad/pocket build it as one profile.
        """
        try:
            document = str(self.conn.active_document.Name)
        except Exception:                       # noqa: BLE001 - a note, not a measurement
            return ""
        sketch_name = name if name is not None else str(sketch.Name)
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{sketch_name}") or {}
        elements = record.get("elements") or []
        if not elements:
            return ""
        loops: list[dict[str, Any]] = []
        for element in elements:
            kind = str(element.get("kind"))
            try:
                if kind == "rectangle":
                    left, right = sorted((float(element["x1"]), float(element["x2"])))
                    bottom, top = sorted((float(element["y1"]), float(element["y2"])))
                    loops.append({"kind": "rectangle",
                                  "box": (left, bottom, right, top),
                                  "area": (right - left) * (top - bottom)})
                elif kind == "circle":
                    radius = float(element["radius"])
                    cx, cy = float(element["cx"]), float(element["cy"])
                    loops.append({"kind": "circle",
                                  "box": (cx - radius, cy - radius,
                                          cx + radius, cy + radius),
                                  "area": math.pi * radius * radius})
            except (KeyError, TypeError, ValueError):
                continue
        if len(loops) < 2:
            return ""

        def inside(inner: tuple[float, ...], outer: tuple[float, ...]) -> bool:
            return (inner[0] >= outer[0] and inner[2] <= outer[2]
                    and inner[1] >= outer[1] and inner[3] <= outer[3])

        overlapping: list[tuple[int, int]] = []
        for i in range(len(loops)):
            for j in range(i + 1, len(loops)):
                a, b = loops[i]["box"], loops[j]["box"]
                if not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]):
                    continue
                if inside(a, b) or inside(b, a):
                    continue
                overlapping.append((i, j))
        if not overlapping:
            return ""
        pairs = "; ".join(
            f"loop {i + 1} ({loops[i]['kind']}, {loops[i]['area']:.1f} mm2) overlaps "
            f"loop {j + 1} ({loops[j]['kind']}, {loops[j]['area']:.1f} mm2)"
            for i, j in overlapping[:4])
        return (
            f" OVERLAPPING LOOPS: this sketch holds {len(loops)} closed loop(s) and "
            f"{len(overlapping)} pair(s) of them partially overlap: {pairs}. Two "
            "loops that cross without one containing the other make a "
            "self-intersecting profile, so CATIA builds no cut from them in one "
            "sketch. To pocket (or pad) their UNION: draw each loop in its OWN "
            "sketch and apply the feature once per sketch - the union of the two "
            "extrusions is exactly the merged opening and needs no hand-computed "
            "outline (measured on B30 2026-12-18: a D12 circle and a 12x10 "
            "rectangle overlapping in one 50x30x15 block, one pocket per sketch, "
            "removed 1500.724 mm3 against 1500.724 mm3 analytic union). A single "
            "merged outline in one sketch also works, but its crossing points "
            "have to be computed by the caller.")

    def _touching_loops_note(self, sketch: Any, name: str | None = None) -> str:
        """Loops that MEET at a corner are not separable regions for a cut.

        2026-12-16 report, P0-3: 54 triangles drawn as 162 lines, each tri
        sharing a corner with its neighbours, pocketed to NO_MATERIAL - and the
        reply had nothing to say about it. The drawing record does: every line
        and arc carries both of its ends, so the corner positions where 3 or
        more ends meet are computed here. A profile whose loops TOUCH is not a
        set of regions CATIA can resolve, which is why one triangle pockets
        cleanly and the 54 touching ones remove nothing; the report's own
        workaround (one pocket per triangle) is the route that works.

        Only the record is read - a sketch that came from a file has none, and
        an empty record returns "" rather than a claim about the sketch.
        """
        try:
            sketch_name = name if name is not None else str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:                       # noqa: BLE001 - a note, not a measurement
            return ""
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{sketch_name}") or {}
        elements = record.get("elements") or []
        if not elements:
            return ""

        # ENDPOINTS. An arc's ends come from its centre/radius/angles (the
        # record carries start_rad + sweep_rad since 0.3.156); a rectangle
        # contributes its four sides; a circle has no vertex at all.
        def _key(x: float, y: float) -> tuple[float, float]:
            return (round(float(x), 3), round(float(y), 3))

        edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
        circles = 0
        skipped = 0
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "line":
                edges.append((_key(element.get("x1", 0.0), element.get("y1", 0.0)),
                              _key(element.get("x2", 0.0), element.get("y2", 0.0))))
            elif kind == "rectangle":
                x1, y1 = float(element.get("x1", 0.0)), float(element.get("y1", 0.0))
                x2, y2 = float(element.get("x2", 0.0)), float(element.get("y2", 0.0))
                corners = [_key(x1, y1), _key(x2, y1), _key(x2, y2), _key(x1, y2)]
                for i in range(4):
                    edges.append((corners[i], corners[(i + 1) % 4]))
            elif kind == "arc":
                try:
                    cx, cy = float(element["cx"]), float(element["cy"])
                    radius = float(element["radius"])
                    start = float(element.get("start_rad", 0.0))
                    sweep = float(element.get("sweep_rad", 0.0))
                except (KeyError, TypeError, ValueError):
                    skipped += 1
                    continue
                a1 = start
                a2 = start + sweep
                edges.append((_key(cx + radius * math.cos(a1), cy + radius * math.sin(a1)),
                              _key(cx + radius * math.cos(a2), cy + radius * math.sin(a2))))
            elif kind == "circle":
                circles += 1
            else:
                skipped += 1
        if not edges:
            return ""
        degree: dict[tuple[float, float], int] = {}
        for a, b in edges:
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
        shared = [point for point, count in degree.items() if count >= 3]
        loose = [point for point, count in degree.items() if count == 1]
        if not shared:
            return ""
        # Connected components over the same keys: one touching chain is ONE
        # component, so say "meet" rather than pretending to count loops.
        parent: dict[tuple[float, float], tuple[float, float]] = {
            point: point for point in degree}

        def find(point: tuple[float, float]) -> tuple[float, float]:
            while parent[point] != point:
                parent[point] = parent[parent[point]]
                point = parent[point]
            return point

        for a, b in edges:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb
        components = len({find(point) for point in degree})
        shown = ", ".join(f"({x:g}, {y:g})" for x, y in sorted(shared)[:4])
        note = (
            f" TOUCHING LOOPS: the sketch's drawing record has {len(edges)} line/arc "
            f"segment(s) and {len(shared)} corner position(s) where 3 or more "
            f"segment ends meet (e.g. {shown})"
            + (f", {len(loose)} loose end(s)" if loose else "")
            + f"; together they form {components} connected chain(s), not separate "
            "loops. A contour that TOUCHES another at a corner is not a region "
            "CATIA can resolve for a cut - one triangle pockets fine, fifty-four "
            "touching ones remove nothing (measured, 2026-12-16 report P0-3). "
            "Keep the loops apart, or pocket them one per sketch: 54 separate "
            "pockets is the route that worked for that report."
        )
        if circles:
            note += (f" ({circles} circle(s) in the same sketch have no vertex and "
                     "are not part of this count.)")
        if skipped:
            note += f" {skipped} element(s) were of a kind this note does not trace."
        return note

    def _pocket_area_note(self, sketch: Any, depth: float | None,
                          through_all: bool, symmetric: bool,
                          single_sided: bool) -> str:
        """The arithmetic a caller can check a cut against, when it is exact.

        A pocket's removed volume CANNOT be predicted from depth alone: depth is
        how far the cutter travels, not how thick the material is, so a 400 mm cut
        through a 40 mm wall removes a tenth of profile x 400 (measured on B30
        2026-11-08: profile 30 mm2, depth 400, one 40 mm wall -> 1200 mm3, not
        12000). What can be stated without guessing is the BOUND, and it is worth
        publishing because "the volume looks plausible while the shape is wrong"
        is a class only arithmetic catches (reported 2026-11-08, M7 - where the
        reporter's own 6000 mm3 estimate was this same product done the other way
        round).

        Silent unless the profile is ONE rectangle or ONE circle: with several
        loops, or an open outline, there is no single area and a number here
        would be invention.
        """
        try:
            name = str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - a note, not a measurement
            return ""
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        if len(elements) != 1:
            return ""
        element = elements[0]
        kind = str(element.get("kind"))
        if kind == "rectangle":
            width = abs(float(element.get("x2", 0.0)) - float(element.get("x1", 0.0)))
            height = abs(float(element.get("y2", 0.0)) - float(element.get("y1", 0.0)))
            area = width * height
            shape = f"{width:g} x {height:g}"
        elif kind == "circle":
            radius = float(element.get("radius", 0.0) or 0.0)
            area = math.pi * radius * radius
            shape = f"circle D{2 * radius:g}"
        else:
            return ""
        if area <= 0:
            return ""
        if through_all or not depth:
            return (f" Profile: {shape} = {area:.3f} mm2. The cut goes through, so "
                    "it has no fixed bound - a wall thinner than the body removes "
                    "less than profile x any distance.")
        travel = float(depth) * (2 if (symmetric and not single_sided) else 1)
        return (f" Profile: {shape} = {area:.3f} mm2, cutter travel {travel:g} mm, "
                f"so at most {area * travel:.1f} mm3 could be removed - a wall "
                "thinner than the travel removes less.")

    @staticmethod
    def _pocket_extent(through_all: bool, depth: float, symmetric: bool) -> str:
        """Describe the cut in the caller's terms, not CATIA's."""
        if through_all:
            return "through all, both directions" if symmetric else "through all"
        if symmetric:
            return "%.3f mm total, %.3f each side" % (depth, depth / 2.0)
        return f"{depth} mm deep"

    @staticmethod
    def _sketch_absolute_axis(sketch: Any) -> Any:
        """The sketch's absolute axis element.

        Always item 1 of GeometricElements. Never looked up by name: a Chinese
        build calls it '绝对轴' and Item("AbsoluteAxis") fails with E_FAIL there.
        """
        elements = sketch.GeometricElements
        try:
            return elements.Item(1)
        except Exception as exc:  # noqa: BLE001
            raise PreconditionRejected(
                "This sketch exposes no absolute axis, so it cannot be revolved. "
                "Re-create the sketch and try again."
            ) from exc

    def _revolution_axis_spec(self, part: Any, args: dict[str, Any]) -> str:
        """`axis` for a shaft/groove, or a line built from axis_point + axis_vector.

        2026-12-17 report, issue 2, suggestion 3: with a frame sketch the two
        sketch axes depend on the H/V the caller wrote, and which side of the
        axis the profile must sit on is trial and error (measured on B30: seven
        grooves at negative axial coordinates removed nothing; the same profiles
        at positive coordinates cut). An explicit point + direction takes the
        sketch frame out of the question: the line is built in the part (as
        circ_pattern builds its own axis) and returned as an element name, which
        `_revolve_axis_reference` already accepts.
        """
        point = args.get("axis_point")
        vector = args.get("axis_vector")
        if point is None and vector is None:
            return str(args.get("axis") or "horizontal")
        if point is None or vector is None:
            raise ArgumentRejected(
                "'axis_point' and 'axis_vector' go together - a point alone does "
                "not fix a line, and a direction alone has no place to stand. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        try:
            p = [float(v) for v in point]
            d = [float(v) for v in vector]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                "axis_point and axis_vector must be [x, y, z] / [dx, dy, dz] "
                "numbers. Nothing was created.", code="BAD_ARGUMENT",
                stage="validate") from None
        if len(p) != 3 or len(d) != 3:
            raise ArgumentRejected(
                "axis_point and axis_vector must each hold three numbers. "
                "Nothing was created.", code="BAD_ARGUMENT", stage="validate")
        length = math.sqrt(sum(c * c for c in d))
        if not length:
            raise ArgumentRejected(
                "axis_vector is (0, 0, 0), which is not a direction. Nothing was "
                "created.", code="BAD_ARGUMENT", stage="validate")
        scale = 60.0 / length
        hsf = part.HybridShapeFactory
        geoset = self._pattern_geoset(part)
        p1 = hsf.AddNewPointCoord(p[0] - d[0] * scale, p[1] - d[1] * scale,
                                  p[2] - d[2] * scale)
        p2 = hsf.AddNewPointCoord(p[0] + d[0] * scale, p[1] + d[1] * scale,
                                  p[2] + d[2] * scale)
        geoset.AppendHybridShape(p1)
        geoset.AppendHybridShape(p2)
        line = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(p1),
                                  part.CreateReferenceFromObject(p2))
        name = "RevolveAxis"
        try:
            suffix = 2
            while part.FindObjectByName(name) is not None:
                name = f"RevolveAxis_{suffix}"
                suffix += 1
        except Exception:                       # noqa: BLE001 - name is a courtesy
            pass
        try:
            line.Name = name
        except Exception:                       # noqa: BLE001 - default name is fine
            pass
        geoset.AppendHybridShape(line)
        part.Update()
        # creating the geoset left InWorkObject on it (field-confirmed on B30
        # 2026-12-17: AddNewGrooveFromRef answered "method failed" until the
        # solid body was put back in work) - the factory call that follows
        # needs the body in work.
        self._prepare_body(part)
        return str(getattr(line, "Name", "") or name)

    @staticmethod
    def _plane_normal_text(axes: Any) -> str:
        """'the sketch's plane normal is (nx, ny, nz)' from (origin, H, V)."""
        try:
            h = [float(v) for v in axes[1]]
            v = [float(v) for v in axes[2]]
        except (TypeError, ValueError, IndexError):
            return ""
        n = [h[1] * v[2] - h[2] * v[1],
             h[2] * v[0] - h[0] * v[2],
             h[0] * v[1] - h[1] * v[0]]
        length = math.sqrt(sum(c * c for c in n))
        if not length:
            return ""
        n = [c / length for c in n]
        return (f"the sketch's plane normal is "
                f"({n[0]:+.4f}, {n[1]:+.4f}, {n[2]:+.4f})")

    def _profile_side_note(self, sketch: Any, axis_mode: str) -> str:
        """Which side of the revolve axis the profile's coordinates sit on.

        2026-12-17 report, issue 2, suggestion 2: the reply should publish which
        side of the axis the profile is, so the caller does not have to guess by
        sign. Only for the two sketch-axis forms (with an element axis there is
        no frame relation known here); "" when there is no record.
        """
        mode = str(axis_mode or "").strip().lower()
        if mode not in ("horizontal", "vertical"):
            return ""
        try:
            name = str(sketch.Name)
            document = str(self.conn.active_document.Name)
        except Exception:                       # noqa: BLE001 - a note, not a claim
            return ""
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        if not elements:
            return ""
        us: list[float] = []
        vs: list[float] = []
        for element in elements:
            kind = str(element.get("kind"))
            try:
                if kind == "line":
                    us += [float(element.get("x1", 0.0)), float(element.get("x2", 0.0))]
                    vs += [float(element.get("y1", 0.0)), float(element.get("y2", 0.0))]
                elif kind == "rectangle":
                    us += [float(element.get("x1", 0.0)), float(element.get("x2", 0.0))]
                    vs += [float(element.get("y1", 0.0)), float(element.get("y2", 0.0))]
                elif kind == "circle":
                    cx, cy = float(element.get("cx", 0.0)), float(element.get("cy", 0.0))
                    radius = float(element.get("radius", 0.0) or 0.0)
                    us += [cx - radius, cx + radius]
                    vs += [cy - radius, cy + radius]
                elif kind == "arc":
                    cx, cy = float(element.get("cx", 0.0)), float(element.get("cy", 0.0))
                    radius = float(element.get("radius", 0.0) or 0.0)
                    us += [cx - radius, cx + radius]
                    vs += [cy - radius, cy + radius]
                elif kind == "point":
                    us.append(float(element.get("x", 0.0)))
                    vs.append(float(element.get("y", 0.0)))
                elif kind == "spline":
                    for px, py in element.get("pts") or []:
                        us.append(float(px))
                        vs.append(float(py))
            except (TypeError, ValueError):
                continue
        if not us:
            return ""
        umin, umax, vmin, vmax = min(us), max(us), min(vs), max(vs)
        if mode == "horizontal":
            lo, hi, label = vmin, vmax, "v"
            axis_text = "the horizontal axis is the line v=0"
        else:
            lo, hi, label = umin, umax, "u"
            axis_text = "the vertical axis is the line u=0"
        note = (f" In the sketch's own frame the profile spans u {umin:.3f}..{umax:.3f}, "
                f"v {vmin:.3f}..{vmax:.3f}; {axis_text}.")
        if lo > 1e-9:
            note += f" The profile lies ENTIRELY ON THE POSITIVE SIDE ({label} > 0)."
        elif hi < -1e-9:
            note += f" The profile lies ENTIRELY ON THE NEGATIVE SIDE ({label} < 0)."
        else:
            note += (" The profile CROSSES the axis (coordinates span both signs) - "
                     "a revolve of a profile that crosses its axis is "
                     "self-intersecting and removes nothing.")
        return note

    def _revolve_axis_reference(self, part: Any, sketch: Any, mode: str) -> Any:
        """Resolve the revolution axis to the Reference CATIA wants.

        'horizontal' / 'vertical' are the sketch's own absolute axes. ANYTHING
        ELSE IS AN ELEMENT NAME - a gsd_line, an edge, the axis of an earlier
        feature - and that works, measured on B30 2026-11-14. The earlier text
        here said only the sketch's own axes work, quoting a construction line
        INSIDE the sketch being refused at update. That measurement was about a
        sketch child; an element in the tree is a different thing, and it was
        never tried until a report asked for a shaft about an arbitrary axis.

        The measurement, one fresh document per cell, profile = rectangle
        u 5..15 / v 0..30 on 'zx' (area 300, centroid 15 from H and 10 from V):

            sketch horizontal                  28274.33 mm3   (2*pi*15*300)
            sketch vertical                    18849.56 mm3   (2*pi*10*300)
            gsd_line along Z through origin    28274.33 mm3   (H IS Z here)
            gsd_line along X through origin    18849.56 mm3   (V IS X here)
            gsd_line along Z at x = 60         84823.00 mm3   (2*pi*45*300)

        The last one is the cell that proves the line is honoured rather than
        ignored: no sketch axis can produce 45 mm of centroid radius.
        """
        text = str(mode or "horizontal").strip()
        lowered = text.lower()
        axis = self._sketch_absolute_axis(sketch)
        if lowered == "horizontal":
            return axis.HorizontalReference
        if lowered == "vertical":
            return axis.VerticalReference
        # An element name. Resolved through the GSD resolver because that is the
        # one that reaches into geometrical sets and understands 'Face.N' /
        # 'Edge.N'; PartDesign has no equivalent and duplicating it here would be
        # a second copy of the topology rules.
        from catia_mcp.tools.gsd import GSDTools

        try:
            return GSDTools(self.conn)._ref(text)
        except Exception as error:  # noqa: BLE001 - reworded as an axis problem
            raise ArgumentRejected(
                f"axis must be 'horizontal', 'vertical', or the name of an "
                f"element to revolve about; '{text}' is not one this part can "
                f"find ({str(error).splitlines()[0][:100]}). Nothing was "
                "created.", code="BAD_AXIS", stage="validate") from error

    @staticmethod
    def _axis_label(axis_mode: str, sketch: Any, axes: Any = None) -> str:
        """What the reply calls the axis - and it must match what was used.

        Since 0.3.188 it also says which way that axis points in PART
        coordinates, read from the sketch's own axis system. "the vertical axis
        of '草图.1'" is only a fact about the sketch: on xy that is +Y, on yz +Z,
        on zx +X. The nail-clipper file of 2026-12-12 was drawn on zx and revolved
        about the vertical, so its bore came out along X while the drawing called
        for Y - the reply said "the vertical axis of '草图.1'" and the volume,
        area and centre of gravity all matched. Naming the direction is the whole
        fix; guessing it from the plane's name is not, so `axes` must be a real
        read (:meth:`_sketch_axes`) or the direction is left out.
        """
        text = str(axis_mode or "horizontal").strip()
        if text.lower() in ("horizontal", "vertical"):
            label = f"the {text.lower()} axis of '{sketch.Name}'"
            direction = PartDesignSketchFeaturesMixin._axis_direction(text.lower(), axes)
            if direction:
                return f"{label}, {direction}"
            return label
        return f"'{text}' (an element of the tree, not a sketch axis)"

    @staticmethod
    def _axis_direction(which: str, axes: Any) -> str:
        """'in part coordinates the line through (…) along (…)', or ''."""
        try:
            origin = [float(value) for value in axes[0]]
            horizontal = [float(value) for value in axes[1]]
            vertical = [float(value) for value in axes[2]]
        except (TypeError, ValueError, IndexError, KeyError):
            return ""
        vector = vertical if which == "vertical" else horizontal
        length = math.sqrt(sum(component * component for component in vector))
        if not length:
            return ""
        vector = [component / length for component in vector]
        if len(origin) != 3 or len(vector) != 3:
            return ""
        return ("in part coordinates the line through "
                f"({origin[0]:.4f}, {origin[1]:.4f}, {origin[2]:.4f}) along "
                f"({vector[0]:+.4f}, {vector[1]:+.4f}, {vector[2]:+.4f})")



    @staticmethod
    def _revolution_angles(args: dict[str, Any]) -> tuple[float, float]:
        """``(first, second)`` sweep angles from `angle` or `angle1`/`angle2`.

        CATIA's Shaft/Groove have Angle 1 and Angle 2, and the 2026-11-19 report
        is right that a segment symmetric about the profile plane needs both.
        Measured on B30 2026-11-19: angle1=30 + angle2=30 swept 1570.7963 mm3 -
        exactly the single 60 - while the extent moved, so Angle 2 is the OTHER
        side and not a duplicate.
        """
        angle1 = args.get("angle1")
        angle2 = args.get("angle2")
        if angle1 is None:
            if angle2:
                raise ArgumentRejected(
                    f"angle2={angle2} sweeps the other side of the profile plane "
                    "and only means something with angle1. Pass angle1 as well "
                    "(the pair is CATIA's Angle 1 / Angle 2), or drop angle2 and "
                    "use 'angle' for a one-sided sweep. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
            return float(args.get("angle", 360)), 0.0
        if "angle" in args:
            # NOT a blanket refusal: `angle` carries a schema default of 360, and
            # an MCP client that fills defaults in would then make angle1
            # unusable. A value that differs from that default is a real
            # conflict; 360 is what the caller would get by saying nothing.
            try:
                one_sided = float(args["angle"])
            except (TypeError, ValueError):
                one_sided = 360.0
            if one_sided != 360.0:
                raise ArgumentRejected(
                    "'angle' is the one-sided form; 'angle1'/'angle2' give both "
                    f"sides explicitly - got angle={args['angle']} with "
                    f"angle1={angle1}. Pass one form or the other. Nothing was "
                    "created.", code="BAD_ARGUMENT", stage="validate",
                    modified=False)
        try:
            first, second = float(angle1), float(angle2 or 0.0)
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"angle1={angle1!r} / angle2={angle2!r} are not numbers; both are "
                "degrees. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate") from error
        for value in (first, second):
            if value < 0 or value > 360:
                raise ArgumentRejected(
                    f"angle1={first:g} / angle2={second:g}: each sweep is 0 to 360 "
                    "degrees, and each is measured from the profile plane toward "
                    "its own side. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate", modified=False)
        if first + second <= 0:
            raise ArgumentRejected(
                "angle1 and angle2 are both 0, so the revolution would have no "
                "extent. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        return first, second

    def _build_revolution(self, part: Any, sketch: Any, angle: float, axis_mode: str,
                         from_ref: str, label: str,
                         second_angle: float = 0.0) -> Any:
        """Create a Shaft/Groove through the ...FromRef constructor.

        AddNewShaft(sketch) looks like the obvious call and always fails at
        UpdateObject: CATIA wants the profile and the axis set explicitly on a
        feature created empty, and FirstAngle is an object with a .Value, not a
        number. Verified against V5-6R2020 B30; see FORK.md.

        ``second_angle`` is Angle 2 - the sweep on the other side of the profile
        plane (2026-11-19 report, P1-2). Measured on B30 2026-11-19 on the same
        profile: 60/0 and 30/30 both gave 1570.7963 mm3, but the axial extent ran
        5.000..20.000 for the first and 8.660..17.320 for the second, which is
        what "symmetric about the profile plane" has to look like.
        """
        factory = part.ShapeFactory
        feature = getattr(factory, from_ref)(part.CreateReferenceFromName(""))
        feature.FirstAngle.Value = angle
        if second_angle:
            feature.SecondAngle.Value = second_angle
        feature.SetProfileElement(part.CreateReferenceFromObject(sketch))
        feature.RevoluteAxis = self._revolve_axis_reference(part, sketch, axis_mode)
        self._safe_update(part, feature)
        self.conn.refresh_display()
        return feature

    def _shaft(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        angle, second = self._revolution_angles(args)
        axis_mode = str(args["axis_ref"]).strip() if args.get("axis_ref") else self._revolution_axis_spec(part, args)

        before = self._body_volume_mm3(part, self.conn.get_active_part_body())
        shaft = self._build_revolution(part, sketch, angle, axis_mode, "AddNewShaftFromRef", "Shaft",
                                       second_angle=second)
        after = self._body_volume_mm3(part, self.conn.get_active_part_body())

        detail = ""
        if before is not None and after is not None:
            detail = f" Volume {before:.1f} -> {after:.1f} mm3 (added {after - before:.1f})."
        swept = (f"{angle}deg on one side of the profile plane"
                 if not second else
                 f"{angle}deg + {second}deg the other side "
                 f"(total {angle + second}deg, centred on the profile plane)")
        msg = (
            f"Shaft created: {swept} about "
            f"{self._axis_label(axis_mode, sketch, self._sketch_axes(sketch))}."
            f"{detail} Feature: '{shaft.Name}'"
        )
        return success_result(
            "catia_shaft",
            msg,
            data={
                "feature_name": str(shaft.Name),
                "angle": angle,
                "second_angle": second,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "added_mm3": (after - before) if (before is not None and after is not None) else None,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    def _groove(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        angle, second = self._revolution_angles(args)
        axis_mode = str(args["axis_ref"]).strip() if args.get("axis_ref") else self._revolution_axis_spec(part, args)
        axes = self._sketch_axes(sketch)
        axis_text = self._axis_label(axis_mode, sketch, axes)
        normal_text = self._plane_normal_text(axes)
        side_note = self._profile_side_note(sketch, axis_mode)

        before = self._body_volume_mm3(part, body)
        groove = self._build_revolution(part, sketch, angle, axis_mode,
                                        "AddNewGrooveFromRef", "Groove",
                                        second_angle=second)
        after = self._body_volume_mm3(part, body)

        if before is not None and after is not None and abs(before - after) < 1e-6:
            # A GROOVE THAT REMOVED NOTHING IS A FAILURE, NOT A WARNING
            # (2026-12-17 report, issue 2). Seven grooves on a frame sketch
            # answered ok:true with the node in the tree while every one removed
            # 0 mm3, and only a WARNING deep in the sentence said so. Take the
            # node out and say what the caller needs to fix it: which axis (with
            # its direction), the sketch's plane normal, and which side of the
            # axis the profile's own coordinates sit on.
            gone = self._remove_feature(part, groove, body)
            raise FeatureRejected(
                f"Groove removed nothing: the volume stayed {before:.1f} mm3. "
                f"It was built about {axis_text}."
                + (f" {normal_text}." if normal_text else "")
                + side_note
                + " A revolve that removes nothing usually means the profile is "
                "on the axis, crosses it, or lies on the other side of the axis "
                "than the caller meant (2026-12-17 report: seven grooves at "
                "negative axial coordinates removed nothing; the same profile at "
                "positive coordinates cut). The feature was "
                + ("taken back out of the tree" if gone else
                   "left in the tree (it could NOT be deleted - close the document "
                   "without saving)") + ".",
                rolled_back=gone,
                code="GROOVE_NO_MATERIAL",
                next_actions=[
                    "Put the profile's coordinates on the other side of the axis "
                    "and retry - that is what the report's working cells did",
                    "Or fix the axis explicitly: axis_point=[x,y,z] plus "
                    "axis_vector=[dx,dy,dz] builds the line and revolves about it",
                    "Or pass the name of a catia_gsd_line as 'axis' - the sketch "
                    "frame is then out of the question",
                ],
                data={"volume_before_mm3": round(before, 1),
                      "volume_after_mm3": round(after, 1),
                      "axis": axis_text,
                      "rolled_back": bool(gone)},
            ) from None
        detail = ""
        if before is not None and after is not None:
            removed = before - after
            detail = f" Removed {removed:.1f} mm3 ({before:.1f} -> {after:.1f})."
        swept = (f"{angle}deg on one side of the profile plane"
                 if not second else
                 f"{angle}deg + {second}deg the other side "
                 f"(total {angle + second}deg, centred on the profile plane)")
        msg = (
            f"Groove created: {swept} about {axis_text}."
            f"{(' ' + normal_text + '.') if normal_text else ''}"
            f"{side_note}{detail} Feature: '{groove.Name}'"
        )
        return success_result(
            "catia_groove",
            msg,
            data={
                "feature_name": str(groove.Name),
                "angle": angle,
                "second_angle": second,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "removed_mm3": (before - after) if (before is not None and after is not None) else None,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    def _remove_feature(self, part: Any, feature: Any,
                        body: Any = None) -> bool:
        """Remove a feature from the tree; True if the call went through.

        A silent failure here is how a document ends up "dirty": the caller is
        told the feature was rolled back while the dead node stays in the tree
        and poisons every later update. Return the outcome so the message can
        stay honest.

        ``body`` is the body the feature was built in. Deleting a feature leaves
        ``InWorkObject`` on whatever CATIA happens to pick - on B32 the sketch's
        datum plane - and the tool then hands the caller a part whose in-work
        object is a geometrical set, which is the state its own error text warns
        about ("a Part Design factory called while in_work_object is a
        geometrical set fails exactly this way"). The pad path learned this on
        2026-10-26; the pocket path still left ``Datum_xy_45`` behind (reported
        2026-10-28, §7.2). Restoring here covers every rollback instead of one.
        """
        try:
            selection = self.conn.hso
            selection.Clear()
            selection.Add(feature)
            selection.Delete()
            return True
        except Exception:  # noqa: BLE001 - nothing better to do than carry on
            return False
        finally:
            try:
                self.conn.hso.Clear()
            except Exception:  # noqa: BLE001
                pass
            # The sentence above was true of the intent and not of the code:
            # the restore was missing, so every rollback left whatever CATIA
            # picked in work. Done here, where every rollback passes through.
            if body is not None:
                try:
                    current = str(part.InWorkObject.Name)
                except Exception:  # noqa: BLE001 - unreadable: assign anyway
                    current = None
                if current != str(getattr(body, "Name", body)):
                    try:
                        part.InWorkObject = body
                    except Exception:  # noqa: BLE001
                        pass
            if body is not None:
                try:
                    part.InWorkObject = body
                except Exception:  # noqa: BLE001 - the message is the payload
                    pass

    def _sketch_present(self, part: Any, sketch: Any) -> bool | None:
        """Whether a sketch is still in the tree - ``None`` when it cannot be told.

        A rollback that says "the feature was removed" has to be able to say what
        else went with it. Reported 2026-10-26: a failed pad removed the caller's
        input sketch, and the only evidence was the NEXT call answering "No sketch
        named '草图.5'. Available: 草图.1, 草图.4." - which reads like a typo in the
        caller's own naming.

        The check itself was broken until 0.3.30: it went through
        ``body.Parent.Bodies``, a Body has no ``Parent`` in the V5 automation
        model, the fallback then called ``.Count`` on a Python list, and the outer
        ``except`` returned True - "cannot tell, do not accuse". So it answered
        "still in the tree" for sketches CATIA had already deleted (measured on
        B30: 3 of 5 failed pads said exactly that while ``Body.Sketches`` read
        right after the message no longer held the sketch, and an explicit
        ``Part.Update()`` did not change it). Read ``Part.Bodies`` and answer
        honestly - including "I could not check".
        """
        try:
            name = str(sketch.Name)
        except Exception:  # noqa: BLE001 - a dead handle proves nothing
            name = None
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        try:
            for index in range(1, bodies.Count + 1):
                container = bodies.Item(index)
                try:
                    sketches = container.Sketches
                except Exception:  # noqa: BLE001 - a body without sketches
                    continue
                for position in range(1, sketches.Count + 1):
                    if name is not None and str(sketches.Item(position).Name) == name:
                        return True
        except Exception:  # noqa: BLE001 - cannot tell, so do not accuse
            return None
        return False

    def _sketch_alias(self, sketch_name: str) -> str | None:
        """The sketch re-created in place of ``sketch_name``, if there is one."""
        resolve = getattr(self.conn, "sketch_alias", None)
        if resolve is not None:
            return resolve(sketch_name)
        aliases = getattr(self.conn, "sketch_aliases", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        return aliases.get(f"{document}::{sketch_name}")

    def _sketch_names_with_aliases(self, body: Any) -> str:
        """``Available:`` text that names every usable sketch, aliases included.

        A rebuilt sketch answers to its old name, so a list of live names alone
        tells the caller the opposite of the truth (reported 2026-10-27).
        """
        names: list[str] = []
        try:
            sketches = body.Sketches
            for i in range(1, sketches.Count + 1):
                live = str(sketches.Item(i).Name)
                finder = getattr(self.conn, "sketch_aliases_of", None)
                olds = finder(live) if finder is not None else []
                names.append(f"{live} (alias: {', '.join(olds)})" if olds else live)
        except Exception:  # noqa: BLE001 - a listing must not mask the error
            return ""
        return ", ".join(names)

    def _recover_lost_sketch(self, part: Any, body: Any,
                             sketch_name: str | None,
                             survived: bool | None,
                             requested: str | None = None) -> tuple[str, bool]:
        """The sentence about the input sketch after a rollback - and the repair.

        0.3.30 learned to READ whether the sketch survived, which ended the false
        "still in the tree". The 2026-10-27 acceptance run then showed the other
        half: the same call, on the same geometry, sometimes kept the sketch and
        sometimes lost it, so ``NO_MATERIAL`` had two different recoveries and a
        retry with the same name answered ``SKETCH_NOT_FOUND`` - a second error
        code from the same failure. Redrawing it from the record makes the state
        AFTER the error constant: the sketch is there, either because CATIA kept
        it or because this server put it back.

        Returns ``(sentence, a retry_can_work)``. The flag exists because the
        envelope's next_actions used to say "retry once with direction='normal'"
        after a rebuild had FAILED - telling the caller to retry against a sketch
        that no longer existed (reported 2026-11-08, M3).
        """
        if survived is not False or not sketch_name:
            return self._sketch_after_rollback(sketch_name, survived), True
        from catia_mcp.tools.sketcher import SketcherTools  # noqa: PLC0415 - cycle

        new_name, problem = SketcherTools(self.conn).rebuild_lost_sketch(
            part, body, sketch_name)
        # The caller never used the tree's name for this sketch: it asked for
        # 草图.2, an alias, and the sketch it has been working on is 草图.3. A
        # reply that only says 草图.3 -> 草图.4 leaves that caller unable to match
        # its own name to anything (reported 2026-10-28, §P4). Reserve the first
        # sentence for the name the caller used.
        asked = (str(requested).strip() if requested else "")
        if asked and asked != sketch_name:
            lead = (f" ('{asked}' resolves to '{sketch_name}', which CATIA just "
                    "removed.)")
        else:
            lead = ""
        if new_name:
            return (lead + (
                f" CATIA removed the sketch '{sketch_name}' with the rollback - a "
                "sketch is consumed by the feature built on it, and whether it goes "
                "with the node depends on the document's history, not on anything "
                f"this tool controls. It has been re-created from its recorded "
                f"definition as '{new_name}' (same plane, same drawing calls), and "
                f"'{sketch_name}' now resolves to it, so retrying the same call "
                "works and nothing else in the part changed."
                # The rebuilt sketch IS the answer to "what did I lose", and the
                # 0.3.31 rebuild path dropped the sentence that says what it holds
                # - so a rebuilt sketch, an alias no read tool resolved, and a
                # listing that only printed live names left the caller with no
                # way to see the profile (reported 2026-10-27).
                + self._sketch_rebuild_hint(
                    sketch_name, tail="the rebuilt sketch holds the same elements.")),
                True)
        # The rebuild failed. Do NOT go through _sketch_after_rollback here: its
        # closing advice is "catia_create_sketch + the same drawing calls rebuilds
        # it", and this reply is about to say the opposite - one message that
        # claimed both was the reported M3.
        return (lead
                + f" CATIA removed the sketch '{sketch_name}' with the rollback, and "
                "it could NOT be re-created: " + problem + "."
                + self._sketch_rebuild_hint(
                    sketch_name,
                    tail="that record is not enough to redraw it, so the sketch has "
                         "to be drawn again by hand before this feature can be "
                         "retried."),
                False)

    def _sketch_after_rollback(self, sketch_name: str | None,
                               survived: bool | None) -> str:
        """One sentence about the input sketch, read AFTER the rollback.

        Three states, because there are three: still in the tree, taken by CATIA
        together with the feature that consumed it, or unreadable. The third used
        to be reported as "still in the tree" - see ``_sketch_present`` - and that
        sentence sent the caller to "change the offset", on a sketch that no
        longer existed (reported 2026-10-27).
        """
        label = sketch_name or "the sketch"
        if survived is True:
            return (f" Your sketch '{label}' is still in the tree - only the "
                    "feature node was removed.")
        if survived is None:
            return (f" Whether '{label}' survived the rollback could not be read back "
                    "- check the tree before retrying."
                    + self._sketch_rebuild_hint(sketch_name))
        return (f" CATIA removed the sketch '{label}' with the rollback: a sketch is "
                "consumed by the feature built on it, so it went with the node."
                + self._sketch_rebuild_hint(sketch_name))

    def _sketch_rebuild_hint(self, sketch_name: str | None,
                             tail: str | None = None) -> str:
        """What the lost sketch held, from this session's own drawing record.

        A rollback that takes the sketch has to leave the caller something to act
        on: "recreate it" with no coordinates is the same dead end as the false
        "still in the tree". The sketcher already records every element it draws
        (GSD uses it to place outlines in 3D), keyed by document and name, so the
        profile can be echoed verbatim - and that record outlives the sketch
        precisely because it is not read back from CATIA.

        ``tail`` replaces the closing advice: when the sketch has ALREADY been
        rebuilt, "catia_create_sketch + the same drawing calls rebuilds it" tells
        the caller to redo work this server just did.
        """
        if not sketch_name:
            return ""
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        record = outlines.get(f"{document}::{sketch_name}") or {}
        elements = record.get("elements") or []
        placement = record.get("placement") or {}
        parts: list[str] = []
        for element in elements[:4]:
            kind = str(element.get("kind"))
            if kind == "rectangle":
                parts.append("rectangle (%g, %g) .. (%g, %g)"
                             % (element.get("x1", 0.0), element.get("y1", 0.0),
                                element.get("x2", 0.0), element.get("y2", 0.0)))
            elif kind == "circle":
                parts.append("circle centre (%g, %g) r %g"
                             % (element.get("cx", 0.0), element.get("cy", 0.0),
                                element.get("radius", 0.0)))
            elif kind == "line":
                parts.append("line (%g, %g) -> (%g, %g)"
                             % (element.get("x1", 0.0), element.get("y1", 0.0),
                                element.get("x2", 0.0), element.get("y2", 0.0)))
            elif kind == "arc":
                parts.append("arc centre (%g, %g) r %g"
                             % (element.get("cx", 0.0), element.get("cy", 0.0),
                                element.get("radius", 0.0)))
            else:
                parts.append(kind)
        if len(elements) > 4:
            parts.append(f"… {len(elements) - 4} more element(s)")
        where = ""
        if placement.get("base"):
            if str(placement.get("base")).lower() == "frame":
                # A sketch on a rotated datum plane records vectors, not an
                # offset - and says where they came from (0.3.87).
                derived = placement.get("derived")
                where = (" on the plane it was drawn on (%s)" % derived
                         if derived else " on the plane it was drawn on")
            else:
                where = " on plane '%s'" % placement["base"]
                if placement.get("distance") is not None:
                    where += " at offset %g" % placement["distance"]
        if not parts and not where:
            return ""
        drawn = "; ".join(parts) if parts else "no element recorded"
        closing = tail or ("catia_create_sketch + the same drawing calls + "
                           "catia_close_sketch rebuilds it.")
        return f" It held: {drawn}{where} - {closing}"

    @staticmethod
    def _try_update(part: Any, feature: Any) -> Exception | None:
        """Call UpdateObject, returning the exception instead of raising it."""
        try:
            part.UpdateObject(feature)
            return None
        except Exception as exc:  # noqa: BLE001 - the caller measures instead
            return exc

    def _settle(self, part: Any, body: Any, before: float | None,
                expect: str = "subtract") -> tuple[float | None, bool | None]:
        """Measure what a feature actually did: ``(after_volume, took_effect)``.

        CATIA reports failures two ways that both lie: an update that raises
        after the geometry was already computed, and an update that "succeeds"
        while removing nothing. The volume delta is the only honest witness, so
        every additive/subtractive feature goes through here instead of
        trusting the COM result.
        """
        after = self._body_volume_mm3(part, body)
        if before is None or after is None:
            return after, None
        delta = after - before
        if expect == "add":
            return after, delta > 1e-6
        return after, delta < -1e-6

    def _safe_update(self, part: Any, feature: Any,
                     body: Any = None) -> None:
        """Update a feature; if CATIA rejects it, take the dead node back out.

        A failed Part Design feature left in the tree is not inert: **every**
        later Update of the part then fails at it, so one rejected fillet turns
        a 22-feature part into one that cannot be rebuilt at all. Reproduced on
        B30 2026-10-24: fillet R40 on a 40x20x10 block -> shape_count 1 -> 2,
        `update_part` fails, and the next pad fails too, until the dead
        `倒圆角.1` is deleted. The batch paths have rolled back since 0.3.7; the
        single-feature paths (fillet / chamfer / mirror / shell / thickness /
        boolean) called `UpdateObject` raw and did not.

        ``body`` is optional because it used to be *missing*: the rollback line
        read a free variable of that name, so the first rejected single feature
        raised ``NameError: name 'body' is not defined`` instead of the two
        sentences below - no rollback, and no word about the dead node. Reported
        2026-10-30 as "a rejected fillet reports a Python error".
        """
        try:
            part.UpdateObject(feature)
            return
        except Exception as error:  # noqa: BLE001 - reported with the rollback state
            name = str(getattr(feature, "Name", "the new feature"))
            if body is None:
                try:
                    body = self.conn.get_active_part_body()
                except Exception:  # noqa: BLE001 - the rollback below still counts
                    body = None
            gone = self._remove_feature(part, feature, body)
            if gone:
                raise FeatureRejected(
                    f"CATIA rejected the feature and it was removed from the tree "
                    f"again (rolled_back: true), so the rest of the part still "
                    f"updates. Feature was '{name}'. Original error: {error}",
                    rolled_back=True,
                ) from error
            raise FeatureRejected(
                f"CATIA rejected the feature '{name}' and it could NOT be removed "
                "from the tree (rolled_back: false). Every later Update of this "
                "part will now fail at that feature, so delete it before doing "
                f"anything else: catia_delete_feature(feature_name='{name}'). "
                f"Original error: {error}",
                rolled_back=False,
            ) from error



    def _stiffener(self, args: dict[str, Any]) -> str:
        """Create a Part Design stiffener (rib) from an open profile sketch."""
        try:
            thickness = float(args["thickness"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ArgumentRejected(
                "catia_stiffener requires a positive numeric 'thickness' (mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            ) from exc
        if not (math.isfinite(thickness) and thickness > 0.0):
            raise ArgumentRejected(
                f"'thickness' must be > 0 mm; got {thickness!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        mode = str(args.get("mode") or "from_side").strip().lower()
        if mode not in ("from_side", "from_top"):
            raise ArgumentRejected(
                f"'mode' must be 'from_side' or 'from_top'; got {mode!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        symmetric = True if args.get("symmetric") is None else bool(args["symmetric"])
        reverse_dir = bool(args.get("reverse_direction", False))

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sketch = self._get_last_sketch(args.get("sketch_name"))
        before = self._body_volume_mm3(part, body)
        stf = part.ShapeFactory.AddNewStiffener(sketch)
        try:
            stf.Thickness.Value = thickness
            stf.IsSymmetric = symmetric
            stf.IsFromTop = (mode == "from_top")
            if reverse_dir:
                stf.ReverseDepth()
            if args.get("name"):
                try:
                    stf.Name = str(args["name"])
                except Exception:  # noqa: BLE001
                    pass
            self._safe_update(part, stf)
        except Exception:
            self._remove_feature(part, stf, body)
            raise

        self.conn.refresh_display()
        after = self._body_volume_mm3(part, body)
        if before is not None and after is not None and abs(after - before) < 1e-6:
            self._remove_feature(part, stf, body)
            raise FeatureRejected(
                f"Stiffener removed/added no material (volume stayed {before:.2f} mm3). "
                "Check sketch plane, thickness, mode, or reverse_direction.",
                rolled_back=True,
            )
        delta = (after - before) if (before is not None and after is not None) else None
        return success_result(
            "catia_stiffener",
            f"Stiffener created: thickness={thickness} mm, mode={mode}. Feature: '{stf.Name}'",
            data={
                "feature_name": str(stf.Name),
                "thickness_mm": thickness,
                "mode": mode,
                "symmetric": symmetric,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "delta_volume_mm3": delta,
            },
            modified=True,
        )


def _pkg_pd_pkg():
    import catia_mcp.tools.part_design as _mod
    return _mod
