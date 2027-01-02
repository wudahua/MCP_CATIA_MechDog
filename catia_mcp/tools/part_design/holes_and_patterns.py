"""Holes, rectangular/circular/user patterns, mirror, shell, draft, and thickness mixin."""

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


class PartDesignHolesPatternsMixin:
    def _hole(self, args: dict[str, Any]) -> str:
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
        sketch_name = getattr(sketch, "Name", None)
        diameter = args["diameter"]
        through_all = bool(args.get("through_all")) and "depth" not in args
        depth = args.get("depth", 0)

        threaded = bool(args.get("threaded", False))
        thread_diameter = args.get("thread_diameter")
        thread_pitch = args.get("thread_pitch")
        thread_depth = args.get("thread_depth")
        thread_side = args.get("thread_side")
        has_thread_spec = any(
            val is not None
            for val in (thread_diameter, thread_pitch, thread_depth, thread_side)
        )
        if has_thread_spec and not threaded:
            raise ArgumentRejected(
                "thread_diameter / thread_pitch / thread_depth / thread_side require threaded=true.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if thread_diameter is not None and float(thread_diameter) <= float(diameter):
            raise ArgumentRejected(
                f"thread_diameter ({thread_diameter} mm) must be greater than hole diameter ({diameter} mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if thread_depth is not None and not through_all and float(thread_depth) > float(depth):
            raise ArgumentRejected(
                f"thread_depth ({thread_depth} mm) must be <= blind hole depth ({depth} mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        # Put the bore where the profile is BEFORE cutting, and say what was
        # changed to get it there. See _SKETCH_BASES / _place_bore: CATIA takes
        # the axis from a POINT in the sketch, and a sketch with only a circle
        # is drilled at the sketch origin - silently, with a correct-looking
        # volume delta (reported 2026-10-27).
        placement = self._hole_profile(sketch).get("placement")
        axis_note, target = self._place_bore(part, sketch)
        before, cog_before, volume_note = self._mass_probe(part, body)

        # AddNewHole takes a support FACE reference; the sketch-positioned
        # form is AddNewHoleFromSketch. Diameter is a read-only Length
        # parameter object whose .Value is assigned.
        # The second argument of AddNewHoleFromSketch is NOT the depth: measured
        # 2026-10-23 on V5-6R2020 B30, a D4 hole asked for depth 4 in a 10 mm
        # block removed 125.7 mm3 = pi*2^2*10, i.e. straight through. The real
        # control is the bottom limit:
        #   BottomLimit.Dimension.Value holds the depth and defaults to the wall
        #   thickness; LimitMode 0 is an offset limit, 2 is up-to-last.
        # With LimitMode 0 + Dimension = depth + a flat bottom, D4 x 4 removes
        # exactly 50.3 mm3 and D4 x 6 removes 75.4 mm3 - both match pi*r^2*d.
        hole = sf.AddNewHoleFromSketch(sketch, 0 if through_all else depth)
        hole.Diameter.Value = diameter
        hole.BottomType = 0  # catFlatBottom; a V bottom adds the conical tip
        if through_all:
            # BottomLimit is the hole's depth control (FirstLimit is the
            # pocket's). LimitMode 2 = catUpToLastLimit.
            hole.BottomLimit.LimitMode = 2
        else:
            hole.BottomLimit.LimitMode = 0          # catOffsetLimit
            hole.BottomLimit.Dimension.Value = depth

        hole_type = args.get("type", "simple")
        type_map = {"simple": 0, "tapered": 1, "counterbored": 2, "countersunk": 3}
        type_note = ""
        if hole_type in type_map and hole_type != "simple":
            try:
                hole.Type = type_map[hole_type]
                type_note = (
                    f" Type: {hole_type} (head dimensions keep CATIA "
                    "defaults; adjust in the tree if needed)."
                )
            except Exception:
                type_note = f" Type '{hole_type}' not applied (API rejected it); simple hole created."

        threaded = bool(args.get("threaded", False))
        reversed_note = ""
        if args.get("reverse", False):
            try:
                hole.Reverse()
            except Exception as error:  # noqa: BLE001
                gone = self._remove_feature(part, hole, body)
                err = CodedError(
                    f"Hole '{hole.Name}' could not be reversed ({error}). "
                    + ("The feature was rolled back." if gone else "Delete it manually."),
                    code="HOLE_REVERSE_FAILED",
                    stage="execute",
                    modified=not gone,
                )
                err.rolled_back = gone
                raise err from error
            reversed_note = " Direction reversed."

        # The hole has to MATERIALIZE before its mode can be trusted to stick:
        # threading before the first update breaks the rebuild (upstream f9751a1,
        # field-verified on B30). So this update happens first, and the threading
        # is applied to a hole that already exists.
        update_error = self._update_placed(part, hole, insert)
        thread_note = self._apply_threading(part, hole, threaded)
        thread_params: dict[str, Any] | None = None
        if threaded:
            param_note, thread_params = self._apply_thread_params(
                part,
                hole,
                thread_diameter=thread_diameter,
                thread_pitch=thread_pitch,
                thread_depth=thread_depth,
                thread_side=thread_side,
            )
            thread_note += param_note

        self.conn.refresh_display()

        after, cog_after, _after_note = self._mass_probe(part, body)
        took = None
        if before is not None and after is not None:
            took = (after - before) < -1e-6
        extent = "through all" if through_all else f"depth {depth} mm"
        if took is False:
            if insert is not None:
                self._insert_rejected(part, body, hole, sketch, insert,
                                      update_error, before, after)
            gone = self._remove_feature(part, hole, body)
            survived = self._sketch_present(part, sketch)
            recovery, sketch_usable = self._recover_lost_sketch(
                part, body, sketch_name, survived,
                requested=args.get("sketch_name"))
            raise FeatureRejected(
                "The hole removed no material, so it was "
                + ("rolled back" if gone else
                   "left in the tree (the dead feature could NOT be deleted - "
                   "close the document without saving)")
                + f" (volume stayed {before:.1f} mm3)."
                + recovery
                + self._bore_axis_sentence(target, placement)
                + " The sketch has to hold a "
                "closed CIRCLE: the bore's axis comes from a POINT in the "
                "sketch (this tool adds one at the circle's centre when the "
                "sketch has none), so a sketch without a circle produces a "
                "feature that cannot update."
                + ("" if through_all else
                   " A depth deeper than the local wall also fails; "
                   "pass through_all for that case.")
                + (f" Original error: {update_error}" if update_error else ""),
                rolled_back=gone,
                next_actions=(
                    ["Draw the sketch again before retrying: CATIA took it with the "
                     "rollback and it could not be rebuilt from its record - its "
                     "old definition is echoed above"]
                    if not sketch_usable else
                    ["Put a closed circle in the sketch at the bore's centre, or "
                     "pass through_all if the bore has to cross the whole wall; "
                     "these were already checked before the feature was built"]
                ),
            ) from (update_error or None)
        if before is not None and after is not None:
            removed = before - after
            wrong_at = self._bore_off_target(before, cog_before, after, cog_after,
                                             target, placement, diameter)
            if wrong_at is not None:
                # A bore in the wrong place is worse than no bore: the volume
                # delta is right, so nothing downstream can tell. Take it back
                # out and say where it went.
                went = self._remove_feature(part, hole, body)
                survived = self._sketch_present(part, sketch)
                raise CodedError(
                    f"The bore is not where the profile is, so it was "
                    + ("rolled back" if went else
                       "left in the tree (it could NOT be deleted - close the "
                       "document without saving)")
                    + f". {wrong_at}"
                    # Only the sentence: this refusal has no retry list, so the
                    # "can a retry work" flag has nowhere to go - and the sentence
                    # itself already says whether the sketch came back.
                    + self._recover_lost_sketch(part, body, sketch_name, survived)[0]
                , code="FEATURE_REJECTED", stage="execute") from None
            note = ""
            if update_error is not None:
                note = (" (CATIA raised during the update, but the bore is in the "
                        "geometry - kept)")
            length_note = self._bore_length_note(
                removed, diameter, depth, through_all, hole_type, threaded)
            position_note = self._bore_position_note(
                before, cog_before, after, cog_after, target, placement, diameter)
            placed = (self._verify_insertion(part, body, [hole], insert)
                      if insert is not None else "")
            msg = (
                f"Hole created: D{diameter} mm, {extent}. Removed {removed:.1f} mm3 "
                f"({before:.1f} -> {after:.1f}). Feature: '{hole.Name}'."
                f"{length_note}{position_note}{axis_note}{reversed_note}{type_note}"
                f"{thread_note}{note}{placed}{append_note}"
            )
            data_out: dict[str, Any] = {
                "feature_name": str(hole.Name),
                "diameter": diameter,
                "depth": depth,
                "through_all": bool(through_all),
                "reversed": bool(args.get("reverse", False)),
                "threaded": bool(threaded),
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "removed_mm3": removed,
                "delta_volume_mm3": after - before,
            }
            if thread_params:
                data_out["thread_params"] = thread_params
            return success_result(
                "catia_hole",
                msg,
                data=data_out,
                modified=True,
            )
        why = volume_note or "the volume came back empty"
        return self._unverified(
            "hole", str(hole.Name), f"D{diameter} mm, {extent}",
            why + axis_note + type_note + thread_note, update_error,
            ["catia_measure_topology shows the body's faces: a bore that landed "
             "on the wrong side of the material leaves the face count unchanged",
             "check the sketch the hole was built on: a bore's direction comes "
             "from its profile plane, not from the depth alone"])

    def _mass_probe(self, part: Any, body: Any
                    ) -> tuple[float | None, list[float] | None, str | None]:
        """``(volume_mm3, centre_of_gravity, note)`` for the body's solid.

        The volume answers "did the feature do anything"; the centre of gravity
        answers "did it do it HERE". One measurable, two properties, so a bore
        can be checked for position at the price of the volume probe it already
        paid.
        """
        try:
            doc = part.Parent
            try:
                spa = doc.GetWorkbench("SPAWorkbench")
            except AttributeError:
                spa = self.conn.app.GetWorkbench("SPAWorkbench")
        except Exception as exc:  # noqa: BLE001 - the reason is the payload
            return None, None, f"the SPAWorkbench (space analysis) would not open: {exc}"
        try:
            ref = part.CreateReferenceFromObject(body)
        except Exception as exc:  # noqa: BLE001
            return None, None, f"no reference could be made to the body: {exc}"
        try:
            measurable = spa.GetMeasurable(ref)
            volume = measurable.Volume
        except Exception as exc:  # noqa: BLE001
            return None, None, f"the measurable's Volume failed: {exc}"
        if volume is None:
            return None, None, "the measurable returned no volume"
        cog = None
        try:
            from catia_mcp.tools.measurement import (  # noqa: PLC0415 - cycle
                read_measurable_array,
            )
            cog = [float(v) for v in
                   read_measurable_array(self.conn.app, measurable, "GetCOG", 3)]
        except Exception:  # noqa: BLE001 - the volume still stands
            cog = None
        return volume * 1e9, cog, None  # m3 -> mm3

    def _hole_profile(self, sketch: Any) -> dict[str, Any]:
        """What the sketch holds and where it sits, from this session's record.

        Read from ``conn.sketch_outlines`` rather than from CATIA: a Point2D's
        coordinates cannot be read back through automation on this build, which
        is why the sketcher records every element it draws. A sketch that came
        from a reopened file simply has no record - and then nothing is guessed.
        """
        name = str(getattr(sketch, "Name", "") or "")
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        record = outlines.get(f"{document}::{name}") or {}
        elements = record.get("elements") or []
        circles: list[dict[str, float]] = []
        points: list[dict[str, float]] = []
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "circle":
                circles.append({"cx": float(element.get("cx", 0.0)),
                                "cy": float(element.get("cy", 0.0)),
                                "r": float(element.get("radius", 0.0))})
            elif kind == "point":
                points.append({"x": float(element.get("x", 0.0)),
                               "y": float(element.get("y", 0.0))})
        placement = record.get("placement")
        return {"name": name, "placement": placement, "circles": circles,
                "points": points,
                "known": bool(circles) and _sketch_frame(placement) is not None}

    def _place_bore(self, part: Any, sketch: Any
                    ) -> tuple[str, list[float] | None]:
        """Make sure the sketch has a point where its circle is.

        CATIA's Hole takes the bore's axis from a POINT in the sketch, not from
        the circle: measured on B30 2026-10-27, a sketch holding one closed
        circle at (10, 0) gave a part bit-identical to the same circle at (0, 0),
        and one at (100, 100) - outside a 40 x 20 block - drilled a 15 mm bore
        through the middle of the block while the reply said "Removed 754.0 mm3".
        One construction point at the centre moved the bore onto it; a point
        somewhere else moved the bore to that point instead.

        Returns ``(sentence to append, expected world axis or None)``. Raises
        when the sketch's own point and its circle disagree, because that bore
        would be in the wrong place by construction.
        """
        profile = self._hole_profile(sketch)
        if not profile["known"]:
            return "", None
        # A9 (2026-12-04 report): a sketch holding SEVERAL points or circles used
        # to drill one bore and say nothing about the rest - measured on B30
        # 2026-12-03: two points at (10,10) and (30,30) removed 567.4502 mm3,
        # exactly one D8.5 x 10 bore, the second point ignored. Silence here is
        # expensive: the reply looks like a success, and the missing bores only
        # surface as a volume difference.
        if len(profile["circles"]) > 1 or len(profile["points"]) > 1:
            raise ArgumentRejected(
                f"Sketch '{profile['name']}' holds {len(profile['circles'])} "
                f"circle(s) and {len(profile['points'])} point(s): CATIA's Hole drills "
                "ONE bore per sketch - the axis comes from a single point - so the "
                "other positions would be silently ignored. Build ONE hole, then "
                "pattern it: catia_rect_pattern for a grid, catia_user_pattern with "
                "one point per extra bore (the seed is kept, so N points give N+1). "
                "Nothing was created. Measured on B30 2026-12-03: two points at "
                "(10,10) and (30,30) removed 567.4502 mm3, exactly one D8.5 x 10 "
                "bore.",
                code="HOLE_ONE_PER_SKETCH", stage="validate", modified=False,
                data={"sketch": profile["name"],
                      "circles": len(profile["circles"]),
                      "points": len(profile["points"])},
                next_actions=[
                    "catia_hole on a sketch with ONE circle and ONE point, then "
                    "catia_rect_pattern(4x2, 10/20) - measured: eight bores in "
                    "three tree elements",
                    "or catia_user_pattern(feature_name='孔.1', sketch_name=...) "
                    "with one point per extra bore - measured: three non-grid "
                    "points gave four bores",
                ])
        circle = profile["circles"][0]
        cx, cy = circle["cx"], circle["cy"]
        placement = profile["placement"]
        target = _sketch_point_world(placement, cx, cy)
        for point in profile["points"]:
            if abs(point["x"] - cx) <= 1e-6 and abs(point["y"] - cy) <= 1e-6:
                return "", target
        if profile["points"]:
            first = profile["points"][0]
            where = _sketch_point_world(placement, first["x"], first["y"])
            gap = _in_plane_distance(
                where, target, placement) if where is not None else None
            raise ArgumentRejected(
                f"Sketch '{profile['name']}' holds a point at ({first['x']:g}, "
                f"{first['y']:g}) and a circle centred at ({cx:g}, {cy:g})"
                + (f", {gap:.3f} mm apart" if gap is not None else "")
                + ". CATIA's Hole feature takes the bore's axis from a POINT in "
                "the sketch, so this bore would land on that point and not on "
                "the circle - and the removed volume would look exactly right. "
                "Nothing was created. Move or delete that point "
                "(catia_sketch_edit, then the sketch tools), or draw the profile "
                "so that the point sits at the circle's centre."
            )
        problem = self._add_locating_point(part, sketch, cx, cy)
        if problem is not None:
            return (f" The bore's position was not anchored: no point could be "
                    f"added to '{profile['name']}' at ({cx:g}, {cy:g}) ({problem}), "
                    "and a sketch with no point is drilled at the sketch origin.",
                    target)
        return (f" The sketch held a circle at ({cx:g}, {cy:g}) and no point, and "
                "CATIA's Hole drills at the SKETCH ORIGIN in that case - so a "
                f"construction point was added at the circle's centre and the bore "
                "follows it.", target)

    def _add_locating_point(self, part: Any, sketch: Any, x: float,
                            y: float) -> str | None:
        """Add a construction point at ``(x, y)`` in a closed sketch.

        ``Factory2D.CreatePoint`` makes a construction point, which is what this
        is: a locator. Returns the failure reason, or None on success.
        """
        try:
            factory = sketch.OpenEdition()
        except Exception as exc:  # noqa: BLE001 - reported, then checked later
            return f"the sketch would not reopen for editing: {str(exc)[:80]}"
        try:
            point = factory.CreatePoint(float(x), float(y))
            try:
                point.Construction = True
            except Exception:  # noqa: BLE001 - construction is the default
                pass
            sketch.CloseEdition()
            part.Update()
        except Exception as exc:  # noqa: BLE001
            try:
                sketch.CloseEdition()
            except Exception:  # noqa: BLE001
                pass
            return f"drawing the point failed: {str(exc)[:80]}"
        return None

    def _bore_off_target(self, before: Any, cog_before: Any, after: Any,
                         cog_after: Any, target: Any, placement: Any,
                         diameter: float) -> str | None:
        """A sentence when the bore landed away from the profile, else None.

        The removed volume alone cannot tell a bore in the right place from one
        in the wrong place - both remove pi*r^2*h. The centroid of the removed
        material can: ``V0*G0 - V1*G1 = v*g``. When it disagrees with the sketch
        by more than a quarter of the bore's own radius, the feature is wrong and
        the caller has to hear about it.
        """
        if target is None:
            return None
        point, amplification = _removed_centroid(before, cog_before, after, cog_after)
        if point is None or amplification is None:
            return None
        off = _in_plane_distance(point, target, placement)
        if off is None:
            return None
        # Past this ratio the COG reading is amplified beyond usefulness: the
        # centroid of a 0.1 mm3 nick in a 10 kg part is arithmetic, not geometry.
        if amplification > 500:
            return None
        tolerance = max(0.5, 0.25 * float(diameter))
        if off <= tolerance:
            return None
        return (
            "The material was removed around (%.3f, %.3f, %.3f), but the "
            "sketch's circle is centred on (%.3f, %.3f, %.3f) - %.3f mm away in "
            "the sketch plane (tolerance %.2f mm). CATIA's Hole feature takes the "
            "bore's axis from a POINT in the sketch, so a stray point or a "
            "missing one moves the bore while the removed volume stays right."
            % (point[0], point[1], point[2], target[0], target[1], target[2],
               off, tolerance)
        )

    def _bore_position_note(self, before: Any, cog_before: Any, after: Any,
                            cog_after: Any, target: Any, placement: Any,
                            diameter: float) -> str:
        """One sentence saying the bore's position was checked, or why not."""
        if target is None:
            return (" The bore's position was NOT checked: this sketch was not "
                    "drawn in this session, so where its profile sits is unknown "
                    "- CATIA's Hole drills at the sketch origin when the profile "
                    "carries no point.")
        point, amplification = _removed_centroid(before, cog_before, after, cog_after)
        if point is None:
            return (" The bore's position was NOT checked: the centre of gravity "
                    "could not be read before and after the cut.")
        off = _in_plane_distance(point, target, placement)
        if off is None:
            return ""
        if amplification is not None and amplification > 500:
            return (" The bore's position could not be checked: the cut is "
                    f"{amplification:.0f}x smaller than the body, so the centre-of-"
                    "gravity shift is not precise enough to locate it.")
        return (" Bore checked against the material removed: centred on "
                "(%.3f, %.3f, %.3f), %.3f mm from the profile's circle."
                % (point[0], point[1], point[2], off))

    def _apply_thread_params(
        self,
        part: Any,
        hole: Any,
        *,
        thread_diameter: float | None = None,
        thread_pitch: float | None = None,
        thread_depth: float | None = None,
        thread_side: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Apply explicit thread diameter/pitch/depth/side to a materialized threaded hole."""
        applied: dict[str, Any] = {}
        if thread_diameter is not None:
            hole.ThreadDiameter.Value = float(thread_diameter)
            applied["thread_diameter_mm"] = float(thread_diameter)
        if thread_pitch is not None:
            hole.ThreadPitch.Value = float(thread_pitch)
            applied["thread_pitch_mm"] = float(thread_pitch)
        if thread_depth is not None:
            hole.ThreadDepth.Value = float(thread_depth)
            applied["thread_depth_mm"] = float(thread_depth)
        if thread_side is not None:
            side_code = 1 if str(thread_side).lower() == "left" else 0
            hole.ThreadSide = side_code
            applied["thread_side"] = "left" if side_code == 1 else "right"
        if not applied:
            return "", None
        part.Update()
        spec_str = ", ".join(f"{k}={v}" for k, v in applied.items())
        return f" Thread params applied: {spec_str}.", applied

    def _apply_threading(self, part: Any, hole: Any, threaded: bool) -> str:
        """Put the hole in the threading mode asked for, and say what happened.

        Two facts measured on B30, 2026-11-05, decide the shape of this method:

        * ``CatHoleThreadingMode`` is 0 = catThreadedHoleThreading and 1 =
          catSmoothHoleThreading, read out of the Hole interface's OWN type
          library. This file wrote 1 with ``# catThreaded`` beside it from 0.3.0
          through 0.3.61, so every hole asked for as threaded came out SMOOTH and
          was reported as created. Nothing caught it because 1 is also what a hole
          in a fresh part already carries: the write was a no-op on a property
          that was never read back.
        * A hole INHERITS the mode of the hole before it in the same part. Three
          holes built in a row read 0 / 0 / 0 after the first was threaded, and
          the two plain ones had never been touched. So ``threaded: false`` has to
          be WRITTEN too - doing nothing leaves the previous bore's thread on this
          one.

        The caller must have updated the hole once already; threading a hole that
        has not materialized breaks the rebuild.
        """
        wanted_mode = 0 if threaded else 1
        try:
            current_mode = hole.ThreadingMode
        except Exception:  # noqa: BLE001 - unreadable means "cannot tell, write it"
            current_mode = None

        note = ""
        if current_mode != wanted_mode:
            try:
                hole.ThreadingMode = wanted_mode
            except Exception as error:  # noqa: BLE001
                if threaded:
                    raise CodedError(
                        f"Hole '{hole.Name}' was created as a SMOOTH bore: CATIA "
                        f"refused the threading-mode write "
                        f"({str(error).splitlines()[0][:110]}). This build does not "
                        "let this server thread a hole through ThreadingMode alone. "
                        f"Delete it with catia_delete_feature('{hole.Name}') if you "
                        "did not want a plain bore.",
                        code="FEATURE_INCOMPLETE",
                        stage="execute",
                        modified=True,
                        next_actions=[
                            f"Delete it with catia_delete_feature('{hole.Name}') "
                            "and build the thread in CATIA by hand, or keep it if a "
                            "plain bore is what you wanted - the bore is valid, "
                            "the thread is missing",
                        ],
                    ) from error
                note = (
                    " WARNING: this bore is SMOOTH as asked, but CATIA refused the "
                    "write that would have made it so and the hole it copied may "
                    "have carried a thread - check the feature in CATIA."
                )
            else:
                try:
                    part.Update()
                except Exception as error:  # noqa: BLE001
                    if threaded:
                        removed = False
                        try:
                            part.Selection.Clear()
                            part.Selection.Add(hole)
                            part.Selection.Delete()
                            part.Selection.Clear()
                            removed = True
                        except Exception:  # noqa: BLE001 - the caller is told
                            removed = False
                        failure = CodedError(
                            f"Hole '{hole.Name}' had its threading mode set but the "
                            f"part update after it failed "
                            f"({str(error).splitlines()[0][:110]}). The bore has no "
                            "geometry in the part"
                            + (" and the feature was removed again, so the tree is "
                               "as it was before this call."
                               if removed else
                               ". The feature is STILL IN THE TREE and every later "
                               "update in this part may fail until it is deleted."),
                            code="FEATURE_INCOMPLETE",
                            stage="execute",
                            modified=not removed,
                            next_actions=(
                                ["Retry the bore without threading (threaded=false) "
                                 "- the thread is what this build refused"]
                                if removed else
                                [f"Delete it now with catia_delete_feature("
                                 f"'{hole.Name}') before building anything else"]),
                        )
                        failure.rolled_back = removed
                        raise failure from error
                    note = (
                        " The threading mode was reset to smooth but the part update "
                        "after it raised; verify the bore in CATIA."
                    )

        if threaded:
            note = (
                " THREADED: CATIA reports threading mode 0, which is "
                "catThreadedHoleThreading. The next hole in this part inherits "
                "this mode, so pass threaded: false explicitly for a plain bore."
            )
        return note

    def _bore_length_note(self, removed: float, diameter: float, depth: float,
                          through_all: bool, hole_type: Any,
                          threaded: Any) -> str:
        """How long the bore actually is, in mm.

        ``depth`` is measured from the SKETCH PLANE, which is not the face the
        bore breaks out of unless the sketch sits on that face. A caller who puts
        the sketch on a datum plane and offsets it - the route this server's own
        error messages recommend - gets ``distance + depth`` and no warning, so
        the reply converts the volume it measured into the length it drilled
        (reported 2026-10-27: depth 5 in a 20 mm block drilled 15 mm).
        """
        if hole_type not in (None, "simple") or threaded:
            return ""
        area = math.pi * (float(diameter) / 2.0) ** 2
        if area <= 0 or removed <= 0:
            return ""
        length = removed / area
        if through_all:
            return (f" Bore length {length:.2f} mm - through all, so that is the "
                    "wall it crossed.")
        if abs(length - float(depth)) <= 0.05:
            return f" Bore length {length:.2f} mm."
        return (f" Bore length {length:.2f} mm, not {float(depth):g} mm: 'depth' is "
                f"measured from the SKETCH PLANE, which sits {length - float(depth):.2f} "
                "mm from the face the bore broke out of, so the two add up.")

    def _bore_axis_sentence(self, target: Any, placement: Any) -> str:
        """Why a bore that removed nothing may simply have started in air."""
        where = ""
        base = str((placement or {}).get("base") or "")
        if base:
            distance = float((placement or {}).get("distance") or 0.0)
            where = f" on plane '{base}' at offset {distance:g}"
        return (
            " A bore also removes nothing when the material is on the FAR side of "
            f"the sketch plane: the bore always runs along the sketch normal, and "
            f"this sketch sits{where or ' on a face'}. catia_hole has no reverse "
            "argument - CATIA's Hole feature does not expose one (DirectionOrientation,"
            " which Pad and Pocket use, does not exist on it; measured on B30 "
            "2026-10-27) - so put the sketch on the face you want to drill from, or "
            "pass through_all, which drills the full wall from either side."
        )

    def _rect_pattern(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        # Not _get_last_shape(None): that returns the BODY (right for topology
        # searches), and patterning the body fails at UpdateObject - the same
        # trap circ_pattern hit in 0.3.7. Reproduced 2026-10-24 while verifying
        # the new axis arguments: every rect_pattern without feature_name failed,
        # with or without dir1_axis.
        feature = self._pattern_seed(body, args.get("feature_name"))
        d1_count = args["dir1_count"]
        d1_spacing = args["dir1_spacing"]
        d2_count = args.get("dir2_count", 1)
        d2_spacing = args.get("dir2_spacing", 0)

        # AddNewRectPattern takes 12 parameters. Field-proven on V5R20:
        # topology edge references (Selection.Item(i).Reference) are accepted
        # as direction references, and CATIA rejects two PARALLEL directions,
        # so pass two ADJACENT edges (sharing a corner). Without explicit
        # edges, the origin planes give deterministic X/Y directions.
        dir1_edge = args.get("dir1_edge")
        dir2_edge = args.get("dir2_edge")
        dir1_axis = (args.get("dir1_axis") or "").lower() or None
        dir2_axis = (args.get("dir2_axis") or "").lower() or None
        if bool(dir1_edge) != bool(dir2_edge):
            raise ArgumentRejected(
                "Pass both 'dir1_edge' and 'dir2_edge' ('Edge.N' from "
                "catia_list_edges, two adjacent edges sharing a corner), "
                "or neither."
            )
        if (dir1_axis or dir2_axis) and (dir1_edge or dir2_edge):
            raise ArgumentRejected(
                "Use either dir1_axis/dir2_axis or dir1_edge/dir2_edge, not both. "
                "The axis form is the readable one."
            )
        for value in (dir1_axis, dir2_axis):
            if value and value not in ("x", "y", "z"):
                raise ArgumentRejected("dir1_axis / dir2_axis must be 'x', 'y' or 'z'")
        if dir1_axis and dir2_axis and dir1_axis == dir2_axis:
            raise ArgumentRejected(
                "dir1_axis and dir2_axis are the same axis; CATIA rejects two "
                "parallel directions, and so does this tool."
            )
        reverse1 = bool(args.get("reverse_dir1"))
        reverse2 = bool(args.get("reverse_dir2"))
        if dir1_axis or dir2_axis:
            # A plane reference drives a DIFFERENT axis in each slot, both
            # backwards. Measured on B30 2026-11-08 by reading the body's box
            # ENDPOINTS after each call (a `dimensions` delta cannot see a sign,
            # which is why 0.3.77's audit passed a mirrored pattern):
            #   slot 1 -> the plane's H axis, negated   (PlaneXY -> -X)
            #   slot 2 -> the plane's V axis, negated   (PlaneXY -> -Y)
            # so dir1_axis='x' needs PlaneXY and dir2_axis='y' needs PlaneXY too,
            # while 'z' in slot 2 needs PlaneYZ. The two tables are not the same.
            planes = self.conn.get_origin_elements()
            by_h = {"x": "xy", "y": "yz", "z": "zx"}
            by_v = {"x": "zx", "y": "xy", "z": "yz"}
            # CATIA needs dir1 x dir2 to be RIGHT-handed, or the update fails with
            # a bare "UpdateObject failed". Measured on B30 2026-10-24 with a pad
            # seed: (x,y) ok, (y,z) ok, (z,x) ok, (z,y) failed, (x,z) failed -
            # the failures are exactly the left-handed pairs, and (z) alone took
            # the same path because the old default second axis was 'y'.
            cyclic = {"x": "y", "y": "z", "z": "x"}
            first = dir1_axis or "x"
            second = dir2_axis or cyclic[first]
            if second == first:
                raise ArgumentRejected(
                    f"dir1_axis and dir2_axis are both '{first}'; a pattern needs two "
                    "different directions."
                )
            # Right-handed or nothing: CATIA answers a left-handed AXIS PAIR with
            # a bare "UpdateObject failed". Measured on B30 2026-10-24: (x,y),
            # (y,z) and (z,x) build; (x,z), (z,y) and (y,x) do not. Rather than
            # refuse the caller's axes, swap the two slots (counts and spacings
            # with them) - the resulting geometry is identical.
            #
            # A REVERSAL is not part of that test, which 0.3.21 got wrong by
            # ANDing `reverse1 == reverse2` in: reversing one direction made the
            # tool swap the axes, the reversed axis landed in dir2, and
            # AddNewRectPattern then failed at update. Measured on B30
            # 2026-10-26: `reverse_dir1` with no axis builds (-1005.31 mm3),
            # `dir1_axis:"x" + reverse_dir1` was rolled back, and reversing BOTH
            # sides built again. So `(x-, y+)` is legal; only the axis pair
            # decides handedness.
            right_handed = (first, second) in (("x", "y"), ("y", "z"), ("z", "x"))
            swapped = False
            if not right_handed:
                first, second = second, first
                reverse1, reverse2 = reverse2, reverse1
                d1_count, d2_count = d2_count, d1_count
                d1_spacing, d2_spacing = d2_spacing, d1_spacing
                swapped = True
            ref1 = part.CreateReferenceFromObject(planes[by_h[first]])
            ref2 = part.CreateReferenceFromObject(planes[by_v[second]])
            directions = (f"axis {first}{'-' if reverse1 else '+'} -> dir1, "
                          f"axis {second}{'-' if reverse2 else '+'} -> dir2")
            if swapped:
                directions += " (axes swapped internally: CATIA rejects a left-handed pair)"
            # Both slots run the NEGATIVE of the reference's axis on this build,
            # so 'axis x+' put the copies at -X until this line existed (reported
            # 2026-11-08, N1). Flipping the flags keeps the label honest: the
            # caller asked for a sign, and the sign is now what the geometry does.
            reverse1, reverse2 = not reverse1, not reverse2
        elif dir1_edge:
            r1, r2 = topology_references(
                self.conn, body, "Edge",
                [self._topo_index(dir1_edge, "Edge"),
                 self._topo_index(dir2_edge, "Edge")])
            ref1, ref2 = r1.reference, r2.reference
            directions = f"{dir1_edge} -> dir1, {dir2_edge} -> dir2"
        else:
            # The default pair keeps its geometry (PlaneYZ, PlaneZX) so nothing
            # an existing caller depends on moves, but the sentence now states
            # the MEASURED directions: slot 1 takes PlaneYZ's H axis negated =
            # -Y, slot 2 takes PlaneZX's V axis negated = -X (B30 2026-11-08,
            # endpoints). It used to promise "dir1 (X), dir2 (Y)" - two errors in
            # one sentence, and the third time this line has been rewritten.
            planes = self.conn.get_origin_elements()
            ref1 = part.CreateReferenceFromObject(planes["yz"])
            ref2 = part.CreateReferenceFromObject(planes["zx"])
            directions = ("origin PlaneYZ -> dir1 (-Y), PlaneZX -> dir2 (-X) - "
                          "measured; pass dir1_axis/dir2_axis to choose the axes "
                          "AND their signs instead of relying on this default")

        before = self._body_volume_mm3(part, body)
        part.InWorkObject = body
        pattern = sf.AddNewRectPattern(
            feature,
            d1_count, d2_count,
            d1_spacing, d2_spacing,
            1, 1,          # position of the original along dir1/dir2
            ref1, ref2,    # direction references
            reverse1, reverse2,  # reversed dir1/dir2
            0.0,           # rotation angle
        )

        self._safe_update(part, pattern)
        self.conn.refresh_display()
        after = self._body_volume_mm3(part, body)
        seed_name = str(getattr(feature, "Name", "") or "the seed")
        effect = ""
        if before is not None and after is not None:
            # A9 (2026-12-04 report): "which feature was patterned, how many
            # instances, how much material moved" belongs in the sentence - their
            # P10 saw a pocket answer NO_MATERIAL and the pattern still remove
            # 168 mm3, and nothing in the reply said which seed did what.
            effect = (f" Seed '{seed_name}' x {d1_count * d2_count} = "
                      f"{d1_count * d2_count} instance(s). Volume "
                      f"{before:.1f} -> {after:.1f} mm3 "
                      f"(delta {after - before:+.1f}).")
            # A pattern with no material delta used to be reported as a plain
            # success, so a 3x1 grid that put every copy outside the model read
            # exactly like one that worked (reported 2026-10-25). The copies go
            # only to the +side of each direction - the seed keeps index 1 - so a
            # seed at the far end of the part has nowhere to go.
            if abs(after - before) < 1e-6 and d1_count * d2_count > 1:
                effect += (
                    " WARNING: the pattern added no material at all. CATIA places "
                    "the copies only on the side each direction points to (the seed "
                    "stays at index 1), so a seed at the far end of the model puts "
                    "them all outside it. Set reverse_dir1 / reverse_dir2 to flip "
                    "that side, or use a larger spacing."
                )
        msg = (
            f"Rectangular pattern '{pattern.Name}' created: {d1_count}x{d2_count}, "
            f"spacing {d1_spacing}x{d2_spacing} mm, directions: {directions}."
            + effect
        )
        return success_result(
            "catia_rect_pattern",
            msg,
            data={"feature_name": str(pattern.Name), "d1_count": d1_count, "d2_count": d2_count},
            modified=True,
        )

    # Measured on V5-6R2020 B30, 2026-10-24: the old recipe minted the axis line
    # in a throwaway part document and closed it before building the pattern.
    # Every AddNewCircPattern then failed at UpdateObject - the Reference belongs
    # to the document that owns the geometry, and closing that document kills it
    # (the "survives closing" note in the old comment was wrong). A line in the
    # part's own geometrical set works, and so does patterning a part that has a
    # geometrical set (the earlier "GSD geometry in the part fails with
    # 0x80020009" guard was a misdiagnosis of the same closed-document problem:
    # with a live axis, pad + pocket + geoset + pattern all succeed).
    _PATTERN_GEOSET = "PatternAxis"

    def _pattern_axis_reference(self, part: Any, axis: str,
                                center: list[float]) -> Any:
        """A line through ``center`` along ``axis``, inside the part itself."""
        hsf = part.HybridShapeFactory
        geoset = self._pattern_geoset(part)
        d = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}[axis]
        cx, cy, cz = center
        p1 = hsf.AddNewPointCoord(cx - 60 * d[0], cy - 60 * d[1], cz - 60 * d[2])
        p2 = hsf.AddNewPointCoord(cx + 60 * d[0], cy + 60 * d[1], cz + 60 * d[2])
        geoset.AppendHybridShape(p1)
        geoset.AppendHybridShape(p2)
        line = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(p1),
                                  part.CreateReferenceFromObject(p2))
        try:
            line.Name = f"PatternAxis_{axis.upper()}"
        except Exception:  # noqa: BLE001 - a default name is fine
            pass
        geoset.AppendHybridShape(line)
        # A full Update, not UpdateObject(line): measured 2026-10-24, the
        # pattern still failed at UpdateObject when only the line had been
        # updated, and succeeded once the whole part was rebuilt here.
        part.Update()
        return part.CreateReferenceFromObject(line)

    def _pattern_geoset(self, part: Any) -> Any:
        """The geometrical set that holds pattern axis lines (created on demand)."""
        try:
            bodies = part.HybridBodies
            for i in range(1, bodies.Count + 1):
                hb = bodies.Item(i)
                if str(hb.Name) == self._PATTERN_GEOSET:
                    return hb
            hb = bodies.Add()
            hb.Name = self._PATTERN_GEOSET
            return hb
        except Exception as exc:  # noqa: BLE001 - reported by the caller
            raise RuntimeError(
                f"Could not create the '{self._PATTERN_GEOSET}' geometrical set "
                f"that holds the pattern axis: {exc}"
            ) from exc

    @staticmethod
    def _pattern_seed(body: Any, feature_name: str | None) -> Any:
        """The feature a pattern duplicates: the named one, or the last one.

        Not ``_get_last_shape(None)``: that returns the body (which is right for
        topology searches) and patterning the body fails at UpdateObject.
        """
        shapes = body.Shapes
        if shapes.Count == 0:
            raise PreconditionRejected("No features to pattern in the active body.")
        if feature_name:
            try:
                return shapes.Item(feature_name)
            except Exception:
                names = ", ".join(str(shapes.Item(i).Name)
                                  for i in range(1, shapes.Count + 1))
                raise ArgumentRejected(
                    f"No feature named '{feature_name}' in the active body. "
                    f"Available: {names or 'none'}."
                ) from None
        return shapes.Item(shapes.Count)

    def _circ_pattern_many(self, args: dict[str, Any]) -> str:
        """One call, one pattern NODE per seed (see feature_names in the schema).

        CATIA's single-node form takes a Knowledgeware `List`, and this build has
        no way to make one: measured on B30 2026-12-11, the List interface exists
        in KweTypeLib (Add / Item / Count / Remove) with no co-class to create it,
        Dispatch('List') fails, and passing a Python tuple or list to
        AddNewCircPatternofList answers "The Python instance can not be converted
        to a COM object". So the honest shape is N nodes, said out loud.
        """
        names = args.get("feature_names")
        if not names:
            return self._wrap_ok("catia_circ_pattern", self._circ_pattern(args), modified=True)
        if not isinstance(names, list) or any(not isinstance(item, str)
                                              for item in names):
            raise ArgumentRejected(
                "feature_names must be a list of feature names, e.g. "
                "['凸台.1', '凹槽.1']. Nothing was created.",
                code="BAD_ARGUMENT", stage="validate", modified=False)
        if len(names) == 1:
            return self._wrap_ok("catia_circ_pattern", self._circ_pattern({**args, "feature_name": names[0]}), modified=True)
        lines: list[str] = []
        done: list[str] = []
        for name in names:
            try:
                reply = self._circ_pattern({**args, "feature_name": name,
                                            "feature_names": None})
            except Exception as error:            # noqa: BLE001 - reported
                lines.append(f"{name}: FAILED - {str(error).splitlines()[0][:220]}")
                break
            done.append(name)
            lines.append(f"{name}: {reply}")
        head = (f"Circular pattern of {len(done)} of {len(names)} feature(s) - "
                f"{', '.join(done) or 'none'} - built as {len(done)} NODE(S), one "
                "per feature:")
        tail = (" This is not one node: CATIA's single-node list form "
                "(AddNewCircPatternofList) takes a Knowledgeware List object, and "
                "this build exposes no way to create one (measured on B30 "
                "2026-12-11: the List interface is in KweTypeLib with no "
                "co-class, Dispatch('List') fails, and a Python tuple is refused "
                "as 'not a COM object'). The geometry is the report's requirement "
                "- the counterbore is copied with the boss - and the tree holds "
                f"{len(done)} nodes instead of 1.")
        if len(done) < len(names):
            raise CodedError(
                head + "\n  " + "\n  ".join(lines) + tail,
                code="PARTIAL_PATTERN_FAILED" if done else "FEATURE_REJECTED",
                stage="execute",
                modified=bool(done),
                data={"requested": len(names), "done": list(done), "degraded": True},
            )
        return success_result(
            "catia_circ_pattern",
            head + "\n  " + "\n  ".join(lines) + tail,
            data={"requested": len(names), "done": list(done)},
            modified=bool(done),
        )

    def _circ_pattern(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        count = int(args["count"])
        if count < 1:
            raise ArgumentRejected(
                "count must be at least 1",
                next_actions=[
                    "Pass count >= 1 - a pattern of 0 instances is not a pattern. "
                    "The model was read to prepare the pattern and not written, "
                    "so nothing needs repairing",
                ],
            )
        angular_spacing = args.get("angular_spacing")
        if angular_spacing is None:
            angular_spacing = 360.0 / count
        axis = (args.get("axis") or "z").lower()
        if axis not in ("x", "y", "z"):
            raise ArgumentRejected("axis must be 'x', 'y' or 'z'")
        center = args.get("center") or [0.0, 0.0, 0.0]
        if len(center) != 3:
            raise ArgumentRejected("center must be [x, y, z] in mm")
        # The seed must be a FEATURE, not the body: _get_last_shape(None) returns
        # the body on purpose (topology searches want it), but patterning the
        # body is what made every circular pattern fail at update - the pattern
        # has to duplicate one feature.
        self._pattern_seed(body, args.get("feature_name"))

        # The axis lives in the part itself, and stays there: a Reference to
        # geometry in a document that gets closed dies with it, which is exactly
        # how this tool used to fail every time (see _pattern_axis_reference).
        axis_ref = self._pattern_axis_reference(part, axis, center)
        center_ref = part.CreateReferenceFromName("")
        feature = self._pattern_seed(body, args.get("feature_name"))

        before, volume_note = self._volume_probe(part, body)
        part.InWorkObject = body
        # AddNewCircPattern takes 12 parameters; instances around the axis
        # belong in the ANGULAR slot (3rd). Flags as field-validated
        # (4 bosses at radius 40, angles 0/90/180/270 on V5R20).
        # The last flag is not a cosmetic option: it is what makes a copy TURN.
        # With False, CATIA puts every instance at the right angle and leaves its
        # body parallel to the seed - the volume is still count x seed, so both
        # the reply and the docs used to call that a success. Reported
        # 2026-10-30: an 8-blade fan, bbox Z +-305 where 8-fold symmetry needs
        # +-500. Measured on B30 the same day: the same call with True gives
        # +-500, and nothing else changes.
        radius_aligned = args.get("radius_aligned")
        radius_aligned = True if radius_aligned is None else bool(radius_aligned)
        # The direction of travel, which used to be hardcoded. Measured on B30
        # 2026-11-02 with a 4x4 pad seeded at (30, 0): +90 deg about Z puts the
        # copy at (0, -30), i.e. CLOCKWISE, which is the opposite of the
        # right-hand rule a caller reads off "axis z" (reported 2026-10-31, #7 -
        # the only workaround was a negative angular_spacing). `reverse` asks for
        # the other way without changing the default that other models rely on.
        reversed_axis = bool(args.get("reverse", False))
        pattern = sf.AddNewCircPattern(
            feature,
            1, count,              # radial copies, angular copies
            0.0, angular_spacing,  # radial step, angular step (deg)
            1, 1,                  # position of the original
            center_ref, axis_ref,  # rotation center (from axis line), axis
            reversed_axis,         # reversed rotation axis
            0.0,                   # rotation angle
            radius_aligned,        # rotate each copy with the pattern
        )

        update_error = self._try_update(part, pattern)
        self.conn.refresh_display()
        after = self._body_volume_mm3(part, body)

        moved = None
        if before is not None and after is not None:
            moved = after - before
        if update_error is not None and not moved:
            # Nothing changed and CATIA refused: this really is a failure, so
            # take the dead node out - but the seed feature is NOT touched, and
            # that is worth saying because the old failure mode looked like the
            # seed had vanished (it had not; a dead 圆形阵列.1 was in the tree).
            gone = self._remove_feature(part, pattern, body)
            raise CodedError(
                "CATIA rejected the circular pattern"
                + (" and it was removed from the tree" if gone else
                   " (the dead feature could NOT be deleted - close the document "
                   "without saving)")
                + f". The seed feature and the axis line '{self._PATTERN_GEOSET}' "
                "are untouched. Usual cause: the instance would overlap material "
                "the seed already removed, or 'count' exceeds what fits in "
                f"angular_spacing ({angular_spacing} deg). Original error: "
                f"{update_error}"
            , code="FEATURE_REJECTED", stage="execute") from update_error

        detail = ""
        if moved is not None and abs(moved) > 1e-6:
            detail = (f" Volume {before:.1f} -> {after:.1f} mm3 "
                      f"(delta {moved:+.1f}).")
        elif volume_note:
            detail = f" Volume not verified ({volume_note})."
        else:
            detail = " WARNING: the pattern changed no material - check the count and the axis."
        if update_error is not None:
            detail += (" (CATIA raised during the update, but the volume did "
                       "change, so the feature is kept.)")
        # Which way the copies went, stated rather than implied: the measured
        # default is clockwise about the named axis, and a caller who assumed
        # the right-hand rule got a mirror image without a word of warning.
        if count > 1:
            detail += (" Copies go " + ("the other way round from the right-hand rule"
                                        if reversed_axis else
                                        "CLOCKWISE about the named axis, as measured "
                                        "- pass reverse=true for the other direction")
                       + ".")
        if radius_aligned:
            orientation = (
                " Each copy is rotated with the pattern (radius_aligned=true), so "
                "an asymmetric seed comes out 8-fold symmetric for count=8 - check "
                "that with the bounding box, not the volume: the volume only "
                "proves the copies exist.")
        else:
            orientation = (
                " Each copy is placed at its angle but NOT rotated "
                "(radius_aligned=false), so it stays parallel to the seed. The "
                "volume is still count x seed and cannot show this - if the copies "
                "were supposed to point outward, re-run with radius_aligned=true "
                "and delete this feature.")
        # THE ANGLE OF EACH INSTANCE, not just the spacing (2026-12-13 report,
        # P2-1). The reply named the direction in words, which is enough for a
        # symmetric seed and not enough for a blade or a drive plate, where the
        # angle IS geometry. Pure arithmetic on what was already sent - no COM.
        # The seed sits at 0 and each further copy at step k*spacing going the
        # way the text above says, so a caller can check an asymmetric part
        # against its design table without reading the tree.
        if count > 1:
            angles = [(k * angular_spacing) % 360.0 for k in range(count)]
            listed = ", ".join(f"{value:.4f}".rstrip("0").rstrip(".") or "0"
                               for value in angles)
            orientation += (f" Angles from the seed: [{listed}] deg"
                            + (", counting the other way round" if reversed_axis
                               else " clockwise as measured"))
        return (
            f"Circular pattern '{pattern.Name}' created: {count} instances "
            f"({count - 1} added), {angular_spacing} deg spacing around the "
            f"{axis.upper()} axis through {center}.{detail}{orientation}"
        )

    def _user_pattern(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        feature = self._pattern_seed(body, args.get("feature_name"))
        # Named in the reply: "which seed" is half of what a pattern did.
        seed_name = str(getattr(feature, "Name", "") or "the seed")
        count = int(args["count"])
        if count < 1:
            raise ArgumentRejected(
                "count must be at least 1",
                next_actions=[
                    "Pass count >= 1 - a pattern of 0 instances is not a pattern. "
                    "The model was read to prepare the pattern and not written, "
                    "so nothing needs repairing",
                ],
            )
        sketch_name = args.get("sketch_name")
        if not sketch_name:
            # Field-proven trap: the last item of body.Sketches is stale right
            # after CloseEdition and resolves to the previous sketch, so the
            # points sketch must be addressed by name.
            raise ArgumentRejected(
                "catia_user_pattern requires 'sketch_name': the points sketch "
                "name reported by catia_close_sketch (e.g. 'Sketch.3')."
            )
        sketch = self._get_last_sketch(sketch_name)

        before = self._body_volume_mm3(part, body)
        part.InWorkObject = body
        # Field-proven on V5R20: AddNewUserPattern(shape, n) then
        # AddFeatureToLocatePositions(points sketch). A locating point that
        # coincides with the seed makes the update fail (0x80020009).
        # How many points the sketch actually has. `count` is passed to CATIA
        # and then ignored: measured on B30 2026-11-02, a 1000 mm3 pocket and a
        # 3-point sketch removed 4000 mm3 - four pockets - with count=1, 3 and 5
        # alike. The reply used to repeat the argument back ("5 instances
        # placed") while the tree held four, which is how a caller ends up
        # explaining a "2x" volume to himself (reported 2026-10-31, #6).
        points = None
        try:
            elements = sketch.GeometricElements
            total = int(elements.Count)
            # The sketch carries its own absolute axis as one of those elements
            # (measured on B30 2026-11-02: three points read as 4 elements, the
            # first named "绝对轴"), so the axis is subtracted by name. If the
            # names are not readable the count stays unknown rather than off by
            # one - a wrong instance count is the whole bug being fixed here.
            axes = 0
            for index in range(1, total + 1):
                name = str(getattr(elements.Item(index), "Name", ""))
                if "轴" in name or "AXIS" in name.upper():
                    axes += 1
            points = total - axes
        except Exception:  # noqa: BLE001 - the count is a courtesy, not the result
            points = None

        pattern = sf.AddNewUserPattern(feature, count)
        pattern.AddFeatureToLocatePositions(sketch)
        self._safe_update(part, pattern)
        self.conn.refresh_display()
        after = self._body_volume_mm3(part, body)
        effect = ""
        if before is not None and after is not None:
            effect = (f" Seed '{seed_name}' x {points if points is not None else count}"
                      f" = {points if points is not None else count} instance(s). "
                      f"Volume {before:.1f} -> {after:.1f} mm3 "
                      f"(delta {after - before:+.1f}).")
        if points is None:
            note = (f" The sketch's point count could not be read, so the number "
                    f"of copies is not stated - CATIA places one per locating "
                    f"point, and 'count' ({count}) does not decide it.")
            summary = f"instances placed on the points of sketch '{sketch.Name}'."
        else:
            summary = (f"{points} cop{'y' if points == 1 else 'ies'} placed on the "
                       f"{points} point(s) of sketch '{sketch.Name}', plus the "
                       f"original.")
            note = ("" if points == count else
                    f" CATIA ignores 'count' here: the sketch's {points} locating "
                    f"point(s) decide, so the pattern made {points} cop"
                    f"{'y' if points == 1 else 'ies'}, not {count}. Nothing was "
                    f"rolled back - this is the shape of the feature, not a "
                    f"failure.")
        msg = f"User pattern '{pattern.Name}' created: " + summary + effect + note
        return success_result(
            "catia_user_pattern",
            msg,
            data={"feature_name": str(pattern.Name)},
            modified=True,
        )

    def _mirror(self, args: dict[str, Any]) -> str:
        """Mirror the body about a plane - and refuse the case that lies.

        WHAT THIS CALL ACTUALLY DOES (measured on B30 2026-11-18): it is
        ``ShapeFactory.AddNewMirror(planeRef)``, which has no seed parameter and
        produces "the whole current shape, mirrored, UNIONED with the body". On a
        60x40x50 box with a 20x40 pocket (volume 80000 mm3) a mirror about xy
        answers 160000: a second copy below z=0, added.

        That is a real CATIA operation - Transform > Mirror on a body - and it is
        the right thing when a caller has modelled half a symmetric part. It is
        WRONG, and silently so, when the body's material is a CUT that is not
        symmetric about the plane: the mirror image has solid exactly where the cut
        removed it, and the union puts the material back. The 2026-11-17 report hit
        that on a groove:

            after the groove      26228730.962 mm3
            after mirror(xy)      42188262.4593 mm3   <- the pre-groove volume

        The tool reported success. So a cut seed is refused here rather than
        answered with a wrong number (the reporter asked for exactly this).

        The seed routes were re-read on B30 2026-11-22 because the 2026-11-22
        report asked whether another one existed, and the answer is no - with
        three measurements instead of one: ``Object`` and ``MirroringObject``
        both raise "can not be set" (only ``MirroringPlane`` is writable);
        ``AddNewMirror`` accepts a feature reference as readily as a plane and
        mirrors the whole body either way (121 000 -> 242 000); and
        ``AddObjectToMirror`` appends to a list that already holds the body, with
        nothing to remove it (112 000 -> 224 000, and 232 000 -> 240 000 on a
        symmetric body, where the mirrored material FILLS the off-centre pocket).

        ``allow_body_mirror=true`` says "I know, I want the body operation" and is
        what the old behaviour is now behind.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        plane_key = str(args["plane"]).lower()
        planes = self.conn.get_origin_elements()
        if plane_key not in planes:
            raise ArgumentRejected(f"Unknown plane '{plane_key}'. Use 'xy', 'yz', or 'zx'.")

        shapes = body.Shapes
        count = int(shapes.Count)
        if count == 0:
            raise ArgumentRejected(
                f"Body '{body.Name}' holds no Part Design feature yet, so there is "
                "nothing to mirror. Build the geometry first. Nothing was created.",
                code="EMPTY_BODY", stage="validate")
        last_shape = shapes.Item(count)
        last_name = str(getattr(last_shape, "Name", "") or "")
        last_kind = (self._feature_kind_resolved(part, last_shape)
                     if last_shape is not None else "none")

        seed = str(args.get("feature") or "").strip()
        allow = bool(args.get("allow_body_mirror"))
        names = []
        for index in range(1, count + 1):
            names.append(str(shapes.Item(index).Name))
        if seed:
            if seed not in names:
                raise ArgumentRejected(
                    f"No feature named '{seed}' in body '{body.Name}'. It holds: "
                    + (", ".join(names) or "nothing") + ". Nothing was created.",
                    code="FEATURE_NOT_FOUND", stage="validate")
            seed_kind = self._feature_kind_resolved(
                part, shapes.Item(names.index(seed) + 1))
            raise CodedError(
                f"A mirror of the single feature '{seed}' ({seed_kind}) is not "
                "expressible through this API, and that is measured rather than "
                "inferred from one read-only property (B30 2026-11-22): "
                "AddNewMirror takes ONE argument and mirrors the WHOLE BODY "
                "whichever reference is passed - a plane reference and a feature "
                "reference both took a 121 000 mm3 body to 242 000; "
                "AddObjectToMirror(reference) is accepted but only APPENDS to a "
                "list that already holds the body, and nothing removes the body "
                "(112 000 -> 224 000); and on a body symmetric about the plane it "
                "FILLS an off-centre pocket (232 000 -> 240 000). Mirroring a CUT "
                "this way is the exact opposite of what it looks like. Nothing was "
                "created.",
                code="MIRROR_SEED_UNSUPPORTED",
                stage="validate",
                modified=False,
                data={"requested_feature": seed, "kind": seed_kind,
                      "body": str(body.Name), "features": names},
                next_actions=[
                    "Build the cut twice instead: a second sketch on the mirrored "
                    "frame, then the same feature again. The 2026-11-17 report did "
                    "exactly that for its two annular cavities - frame u negated, "
                    "second catia_groove(360) - and landed on 9855303.187 mm3 "
                    "against a 9855329.47 source (-0.00027%)",
                    "the profile you need to redraw is now readable per element: "
                    "catia_sketch_get_geometry carries 'drawn' (x1,y1,x2,y2 and the "
                    "kind) on every element this session drew, so the mirrored "
                    "copy can be typed from numbers instead of from memory. Negate "
                    "the coordinate that runs across the mirror plane",
                    "catia_sketch_copy puts a recorded profile on another plane "
                    "unchanged; it has no mirror option, so negate the coordinate "
                    "in the copy arguments rather than expecting it to flip",
                    "allow_body_mirror=true mirrors the WHOLE body and unions it: "
                    "right for completing a symmetric half built from pads, wrong "
                    "for duplicating a cut",
                ])
        if last_kind in self._CUT_KINDS and not allow:
            before, note = self._volume_probe(part, body)
            raise CodedError(
                f"REFUSED: the body's last feature is '{last_name}' ({last_kind}), "
                "a cut. This tool mirrors the WHOLE body and unions the copy with "
                "it, so the mirror image's material lands exactly where the cut "
                "removed it - on B30 2026-11-18 a box with a 20x40 pocket (80000 "
                "mm3) answered 160000 after a mirror about xy, and the 2026-11-17 "
                "report's groove went 26228730.962 -> 42188262.4593 (the pre-groove "
                "volume) with the tool reporting success. "
                + (f"Right now this body is {before:.4f} mm3. " if before else "")
                + "Nothing was created.",
                code="MIRROR_WOULD_FILL_CUT",
                stage="validate",
                modified=False,
                data={"last_feature": last_name, "kind": last_kind,
                      "body": str(body.Name), "volume_mm3": before,
                      "volume_note": note, "features": names},
                next_actions=[
                    "Mirror the FEATURE by building it twice: a second sketch on "
                    "the mirrored frame, then the same pocket/groove. The "
                    "2026-11-17 report reached -0.00027% of its source volume that "
                    "way",
                    "allow_body_mirror=true if you really want Transform > Mirror "
                    "on the whole body (it will put material back into the cut)",
                ])

        mirror_plane = planes[plane_key]
        ref = part.CreateReferenceFromObject(mirror_plane)
        before, before_note = self._volume_probe(part, body)
        # THE ENVELOPE IS READ BEFORE THE COPY EXISTS. Measured on B30
        # 2026-11-18: read afterwards it always straddles the plane, because the
        # mirrored copy is the part below z=0 - which turned the report's own
        # one-sided body into a false "suspect".
        envelope = self._vertex_extent(part, body, {"xy": 2, "yz": 0,
                                                   "zx": 1}[plane_key])
        mirror = sf.AddNewMirror(ref)
        self._safe_update(part, mirror)
        after, after_note = self._volume_probe(part, body)
        self.conn.refresh_display()
        if before is None or after is None:
            volume_sentence = (" The volume could not be read on both sides of the "
                               f"call ({before_note or after_note}), so whether the "
                               "copy was added is not verified.")
        else:
            delta = after - before
            if abs(delta) < 1e-6:
                # A MIRROR THAT CHANGED NOTHING IS NOT A FEATURE WORTH KEEPING.
                # The 2026-11-18 report (R5) mirrored a symmetric body, was told
                # "added nothing", and still had a 镜像.1 in the tree to delete by
                # hand. So the node this call created goes again, and the reply
                # says the tree is back where it started.
                removed = self._discard_feature(part, mirror)
                msg = (
                    f"Mirror about {plane_key.upper()} plane: the body "
                    f"('{body.Name}') is already symmetric about this plane, so the "
                    f"operation added nothing - volume {before:.4f} mm3 before and "
                    "after (no_change: true). "
                    + ("The mirror feature this call created was DELETED again, so "
                       "the tree is unchanged." if removed else
                       f"The feature '{mirror.Name}' could NOT be removed and is "
                       "still in the tree; delete it with catia_delete_feature. "
                       "The geometry is unchanged either way.")
                    + " If you wanted ONE feature mirrored, this is not that "
                      "operation - see the tool description for the two-call route.")
                return success_result(
                    "catia_mirror",
                    msg,
                    data={
                        "body": str(body.Name),
                        "plane": plane_key,
                        "no_change": True,
                        "removed": bool(removed),
                        "volume_before_mm3": before,
                        "volume_after_mm3": after,
                        "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
                    },
                    modified=not bool(removed),
                )
            volume_sentence = (
                f" Volume {before:.4f} -> {after:.4f} mm3 (delta {delta:+.4f}): "
                "the whole body was mirrored and the copy added to it, which is "
                "Transform > Mirror - not a mirror of one feature.")
            if before and delta >= before - max(1e-6, abs(before) * 1e-9):
                # EVERY mm3 CAME BACK. That is the number the 2026-11-18 report
                # (P1) read as "the overlapping solid was counted twice", and it
                # is not: a body the plane cuts through does NOT double - measured
                # on B30 2026-11-18, a symmetric 40x40x20 pad plus a 20x20x10 pad
                # on one side went 36 000 -> 40 000 (+4 000, only what moved),
                # while a body sitting entirely on one side went 4 000 -> 8 000.
                # So the envelope is measured, and the reply says which of the two
                # it found instead of leaving a suspicious number unexplained.
                volume_sentence += self._duplication_note(envelope, plane_key)
        msg = (
            f"Mirror created about {plane_key.upper()} plane: the WHOLE body "
            f"('{body.Name}', last feature '{last_name}' = {last_kind}) was mirrored "
            f"and the copy added to it. Feature: '{mirror.Name}'." + volume_sentence
            + " If you wanted ONE feature mirrored, this is not that operation - "
            "see the tool description for the two-call route that is."
        )
        return success_result(
            "catia_mirror",
            msg,
            data={
                "feature_name": str(mirror.Name),
                "body": str(body.Name),
                "plane": plane_key,
                "no_change": False,
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    def _duplication_note(self, extent: Any, plane_key: str) -> str:
        """"Every mm3 was added again" - and whether that is possible at all.

        The numbers: a mirror about a plane of a body that has material on BOTH
        sides cannot double, because the copy overlaps the original, and CATIA's
        answer was measured to be the union (36 000 -> 40 000 mm3 on B30
        2026-11-18). A doubling therefore means the body sits on one side. That
        is read from its vertices rather than assumed, and when the vertices say
        "both sides" the volume is called out as suspect instead of published as
        a measurement.
        """
        axis_index = {"xy": 2, "yz": 0, "zx": 1}.get(plane_key)
        axis_name = "xyz"[axis_index] if axis_index is not None else "?"
        if extent is None:
            return (" EVERY mm3 was added again (delta = the volume before the call). "
                    "Its vertex envelope could not be read, so whether the copy "
                    "overlaps the original is NOT verified - measure the volume "
                    "again with catia_get_inertia before relying on it.")
        low, high = extent
        if low > 1e-6 or high < -1e-6:
            return (f" EVERY mm3 was added again (delta = the volume before the "
                    f"call), which is what a disjoint copy gives: the body's "
                    f"vertices run {axis_name} {low:.4f} .. {high:.4f}, all on one "
                    "side of the plane, so the copy cannot overlap it.")
        if low < -1e-6 and high > 1e-6:
            return (f" EVERY mm3 was added again (delta = the volume before the "
                    f"call) - TREAT THE VOLUME AS SUSPECT. The body's vertices run "
                    f"{axis_name} {low:.4f} .. {high:.4f}, so it has material on "
                    "both sides of the plane and its mirror image must overlap it; "
                    "a union cannot then give 2x (measured on B30 2026-11-18: "
                    "36 000 -> 40 000 mm3, not 72 000). Re-measure with "
                    "catia_get_inertia and check the tree with catia_list_features.")
        return (f" EVERY mm3 was added again (delta = the volume before the call); "
                f"the body sits on one side of the plane and only touches it "
                f"(vertices {axis_name} {low:.4f} .. {high:.4f}), so the copy meets "
                "the original along that contact and 2x is the union's volume.")

    def _vertex_extent(self, part: Any, body: Any,
                       axis_index: int | None) -> tuple[float, float] | None:
        """Min and max of the solid's vertex coordinates along one world axis."""
        if axis_index is None:
            return None
        try:
            from catia_mcp.tools.measurement import batch_vertex_sweep
        except Exception:  # noqa: BLE001 - the caller reports "not verified"
            return None
        selection = self.conn.hso
        try:
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            selection.Clear()
            selection.Add(body)
            search_topology(selection, "Vertex")
            got = batch_vertex_sweep(self.conn.app, selection, spa)
        except Exception:  # noqa: BLE001 - reported as "not verified"
            return None
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass
        if not got:
            return None
        points = got[0]
        values = [point[axis_index] for point in points
                  if point is not None and len(point) > axis_index]
        if not values:
            return None
        return min(values), max(values)

    def _discard_feature(self, part: Any, feature: Any) -> bool:
        """Delete a feature this call just created, and say whether it went.

        Used where the operation turned out to be a no-op (a mirror of a body that
        is already symmetric): the node would otherwise sit in the tree until
        somebody noticed it. Measured on B30 2026-11-18 - the selection route
        deletes it and the update after it succeeds, the same route
        catia_delete_feature takes.
        """
        try:
            selection = self.conn.hso
            selection.Clear()
            selection.Add(feature)
            selection.Delete()
            selection.Clear()
        except Exception:  # noqa: BLE001 - the caller reports what happened
            return False
        try:
            part.Update()
        except Exception:  # noqa: BLE001 - the caller reports what happened
            return False
        return True

    def _shell(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        thickness = float(args["thickness"])
        external = float(args.get("external_thickness") or 0.0)
        if thickness < 0:
            raise ArgumentRejected(
                f"'thickness' cannot be negative, got {thickness}. CATIA's Shell "
                "offsets INWARD by this amount and rejects a negative one at "
                "update with a message that looks like a bad feature name. To put "
                "material OUTSIDE the surface use 'external_thickness'; to make "
                "the wall purely outward pass thickness=0 with external_thickness>0."
            )
        if external < 0:
            raise ArgumentRejected("'external_thickness' cannot be negative.")
        if thickness == 0 and external == 0:
            raise ArgumentRejected(
                "'thickness' and 'external_thickness' are both 0, so the shell "
                "would have no wall at all. Give one of them a value."
            )
        if thickness == 0 and external > 0:
            # Pure outward: the wall grows outside the original surface and the
            # inside stays hollow. Asked for by a part whose tolerances are
            # measured on the outside (reported 2026-10-26, whose workaround was
            # thickness=0.001 + external=5 and left a 10.4 mm3 inner membrane on a
            # 10 400 mm2 wall - right answer, wrong semantics).
            pass
        requested = args.get("faces_to_remove") or []
        if not requested:
            raise ArgumentRejected(
                "catia_shell requires 'faces_to_remove' with at least one face - "
                "an indexed name ('Face.N' from catia_list_faces) or a geometric "
                "selector such as {\"type\": \"cylinder\", \"radius\": 113.85}: "
                "AddNewShell's first parameter is the face to remove."
            )
        # A SELECTOR, NOT AN INDEX (2026-12-11 report, Q3). Resolved here, before
        # the factory, because a selector that matches nothing - or three faces -
        # has to stop the call rather than pick one. The report's part answered
        # Face.3 on one build path and Face.8 on another: an index in a plan is a
        # silent wrong face on the next machine.
        faces, selector_report = self._select_faces(
            self._topo_measure(part),
            self._topology_cells("Face", body)[0], list(requested))
        # The volume on both sides of the cut, like every other feature here.
        # shell was the one Part Design tool that answered without it, so a caller
        # verifying "a 5 mm outward wall on a 60x40x40 box" (the case that is
        # easiest to get wrong, since the outer surface is what grows) had to make
        # a second call to catia_get_inertia (reported 2026-10-28, §7.3).
        before, volume_note = self._volume_probe(part, body)
        refs = [
            r.reference
            for r in topology_references(
                self.conn, body, "Face", [self._topo_index(f, "Face") for f in faces])
        ]
        # AddNewShell(iFaceToRemove, iInternalThickness, iExternalThickness)
        # AddNewShell(iFaceToRemove, iInternalThickness, iExternalThickness):
        # the third argument is the only route to material outside the surface.
        shell = sf.AddNewShell(refs[0], thickness, external)
        skipped = []
        for extra, ref in zip(faces[1:], refs[1:]):
            try:
                shell.AddFaceToRemove(ref)
            except Exception:
                skipped.append(extra)

        self._safe_update(part, shell)
        self.conn.refresh_display()
        try:
            self.conn.hso.Clear()
        except Exception:
            pass
        note = f" (could not add: {', '.join(skipped)})" if skipped else ""
        resolved = ""
        if selector_report:
            resolved = " Selected by geometry: " + "; ".join(
                f"{json.dumps(entry['selector'], ensure_ascii=False)} -> "
                f"{', '.join(entry['resolved'])}"
                + (f" ({entry['matched']} matched, all used)"
                   if entry["matched"] > 1 else " (1 matched)")
                for entry in selector_report) + "."
        after, _after_note = self._volume_probe(part, body)
        if before is not None and after is not None:
            gain = after - before
            note += (f" Volume {before:.1f} -> {after:.1f} mm3 "
                     f"(delta {gain:+.1f}).")
        elif volume_note:
            note += (f" The volume could not be measured ({volume_note}), so the "
                     "wall is reported on CATIA's return alone.")
        msg = (
            f"Shell created: {self._shell_wall_text(thickness, external)}, removed "
            f"{len(faces) - len(skipped)} face(s){note}{resolved} "
            f"Feature: '{shell.Name}'"
        )
        return success_result(
            "catia_shell",
            msg,
            data={
                "feature_name": str(shell.Name),
                "thickness": thickness,
                "external_thickness": external,
                "removed_faces": len(faces) - len(skipped),
                "skipped_faces": list(skipped),
                "volume_before_mm3": before,
                "volume_after_mm3": after,
                "delta_volume_mm3": (after - before) if (before is not None and after is not None) else None,
            },
            modified=True,
        )

    @staticmethod
    def _shell_wall_text(thickness: float, external: float) -> str:
        """Say which side(s) the wall grew on, because "0.0 mm wall" is nonsense.

        A purely outward shell with thickness=0 built 61 500 mm3 on a 96 000 mm3
        box (the analytic 70x50x45 minus 60x40x40, measured 2026-10-26) and the
        reply described it as "0.0 mm wall".
        """
        if thickness and external:
            return f"{thickness:g} mm inward + {external:g} mm outward wall"
        if external:
            return f"{external:g} mm OUTWARD wall (the original surface stays hollow)"
        return f"{thickness:g} mm inward wall"

    def _draft(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        angle = float(args["angle"])
        raw_faces = args.get("faces")
        face_name = args.get("face_name")
        if raw_faces is not None:
            if not isinstance(raw_faces, list) or not raw_faces:
                raise ArgumentRejected(
                    "catia_draft 'faces' must be a non-empty list of face selectors."
                )
            selectors = list(raw_faces)
        elif face_name:
            selectors = [face_name]
        else:
            raise ArgumentRejected(
                "catia_draft requires 'face_name' or non-empty 'faces' "
                "('Face.N', 'F:...' fingerprint, or selector dict from catia_list_faces)."
            )

        spa = self._topo_measure(part)
        cells = self._topology_cells("Face", body)[0]
        resolved_faces: list[str] = []
        for sel in selectors:
            matched = self._select_faces(spa, cells, [sel])[0]
            for nm in matched:
                if nm not in resolved_faces:
                    resolved_faces.append(nm)
        if not resolved_faces:
            raise PreconditionRejected(
                "catia_draft matched zero faces to draft.",
                code="ANCHOR_UNRESOLVED",
                stage="validate",
            )
        resolved_face = resolved_faces[0]
        face_refs = [
            self._topo_reference("Face", self._topo_index(nm, "Face"))
            for nm in resolved_faces
        ]

        raw_pull = args.get("pull_direction")
        if raw_pull is not None:
            if (
                not isinstance(raw_pull, (list, tuple))
                or len(raw_pull) != 3
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw_pull)
            ):
                raise ArgumentRejected("catia_draft 'pull_direction' must be a 3-number vector.")
            mag = math.sqrt(sum(float(v) ** 2 for v in raw_pull))
            if not (math.isfinite(mag) and mag > 1e-9):
                raise ArgumentRejected("catia_draft 'pull_direction' must be finite and non-zero.")
            direction = tuple(float(v) / mag for v in raw_pull)
            plane_key = f"vec({direction[0]:.4g},{direction[1]:.4g},{direction[2]:.4g})"
        else:
            plane_key = args.get("pulling_direction", "xy").lower()
            planes = self.conn.get_origin_elements()
            if plane_key not in ("xy", "yz", "zx") or not planes.get(plane_key):
                raise ArgumentRejected(f"Unknown pulling direction plane: {plane_key}")
            direction = {"xy": (0.0, 0.0, 1.0), "yz": (1.0, 0.0, 0.0), "zx": (0.0, 1.0, 0.0)}[plane_key]

        def _list_body_faces() -> list[dict[str, Any]]:
            raw_list = self._list_faces()
            payload = (
                raw_list["data"]
                if isinstance(raw_list, dict) and "ok" in raw_list and isinstance(raw_list.get("data"), dict)
                else (raw_list if isinstance(raw_list, dict) else json.loads(raw_list))
            )
            return payload["faces"] if isinstance(payload, dict) else payload

        # The neutral element has to be a face of the solid, not a datum plane:
        # AddNewDraft rejects the datum and fails before it even gets to the
        # update (measured 2026-10-23, four variants, only a face worked).
        neutral_name = args.get("neutral_face")
        neutral_plane = args.get("neutral_plane")
        drafted_set = set(resolved_faces)
        if neutral_name:
            resolved_neutral = self._select_faces(spa, cells, [neutral_name])[0][0]
            candidates = [(resolved_neutral, f"neutral {resolved_neutral}")]
        elif isinstance(neutral_plane, dict):
            np_orig = neutral_plane.get("origin_mm")
            np_norm = neutral_plane.get("normal")
            if (
                not isinstance(np_orig, (list, tuple))
                or len(np_orig) != 3
                or not isinstance(np_norm, (list, tuple))
                or len(np_norm) != 3
            ):
                raise ArgumentRejected(
                    "catia_draft 'neutral_plane' requires 3-element 'origin_mm' and 'normal'."
                )
            nmag = math.sqrt(sum(float(v) ** 2 for v in np_norm))
            if not (math.isfinite(nmag) and nmag > 1e-9):
                raise ArgumentRejected("catia_draft 'neutral_plane.normal' must be non-zero.")
            nx, ny, nz = (float(v) / nmag for v in np_norm)
            ox, oy, oz = (float(v) for v in np_orig)
            faces_info = _list_body_faces()
            coplanar: list[dict[str, Any]] = []
            for f in faces_info:
                if f.get("name") in drafted_set:
                    continue
                fn = f.get("normal")
                fc = f.get("centroid")
                if not (isinstance(fn, (list, tuple)) and len(fn) == 3 and isinstance(fc, (list, tuple)) and len(fc) == 3):
                    continue
                fmag = math.sqrt(sum(float(v) ** 2 for v in fn))
                if fmag <= 1e-9:
                    continue
                dot_n = abs((float(fn[0]) * nx + float(fn[1]) * ny + float(fn[2]) * nz) / fmag)
                if dot_n < 0.999:
                    continue
                plane_dist = abs((float(fc[0]) - ox) * nx + (float(fc[1]) - oy) * ny + (float(fc[2]) - oz) * nz)
                if plane_dist <= 0.05:
                    coplanar.append(f)
            coplanar.sort(key=lambda f: -(f.get("area_mm2") or 0.0))
            if not coplanar:
                raise PreconditionRejected(
                    "No solid BRep planar face is coplanar with neutral_plane "
                    f"(origin={list(np_orig)}, normal={[nx, ny, nz]}). CATIA V5 "
                    "AddNewDraft rejects datum planes directly (E_FAIL).",
                    code="GAP_EXT_PRECONDITION_FAILED",
                    stage="validate",
                )
            candidates = [
                (
                    f["name"],
                    f"neutral coplanar BRep: {f['name']} ({f.get('area_mm2', 0):.0f} mm2)",
                )
                for f in coplanar[:4]
            ]
        else:
            # _list_faces returns {"count": ..., "faces": [...]} since 0.3.7;
            # iterating the object yielded its keys (strings) and every draft
            # without an explicit neutral face died with "'str' object has no
            # attribute 'get'" - reported 2026-10-24 as a regression.
            faces = _list_body_faces()
            others = [f for f in faces if f.get("name") not in drafted_set]
            others.sort(key=lambda f: -(f.get("area_mm2") or 0))
            if not others:
                raise PreconditionRejected(
                    "catia_draft needs a neutral face, and this body reports only "
                    "the face being drafted. Pass neutral_face explicitly.")
            # Area alone is not the criterion - the neutral face also has to be
            # perpendicular to the pulling direction, and the largest face is
            # usually the base, whose normal is parallel to it instead. Picking
            # only the largest failed every time on a reported plate (2400 mm2
            # base chosen for a zx pull, "UpdateObject failed", 2026-10-24), and
            # an explicit side wall then worked. Try the largest few in turn and
            # keep the first that updates.
            candidates = [
                (f["name"],
                 f"neutral auto-picked: {f['name']} "
                 f"({f.get('area_mm2', 0):.0f} mm2)")
                for f in others[:4]
            ]

        errors: list[str] = []
        for neutral_name, neutral_note in candidates:
            neutral_ref = self._topo_reference(
                "Face", self._topo_index(neutral_name, "Face"))
            # AddNewDraft(iFaceToDraft, iNeutral, iNeutralMode, iParting,
            #             iDirX, iDirY, iDirZ, iMode, iAngle, iMultiselectionMode)
            # iParting may be None - an empty Reference (CreateReferenceFromName(""))
            # is accepted by COM and then rejected by the factory.
            draft = sf.AddNewDraft(
                face_refs[0], neutral_ref, 0, None,
                direction[0], direction[1], direction[2],
                0, angle, 0,
            )
            if len(face_refs) > 1:
                try:
                    dom = draft.DraftDomains.Item(1)
                    for extra_ref in face_refs[1:]:
                        dom.AddFaceToDraft(extra_ref)
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, draft, body)
                    errors.append(f"{neutral_name}: AddFaceToDraft failed: {exc}")
                    continue
            update_error = self._try_update(part, draft)
            if update_error is None:
                self.conn.refresh_display()
                faces_label = ", ".join(resolved_faces)
                msg = (f"Draft created: {angle} deg on {faces_label}, {neutral_note}. "
                       f"Feature: '{draft.Name}'")
                return success_result(
                    "catia_draft",
                    msg,
                    data={
                        "feature_name": str(draft.Name),
                        "angle": angle,
                        "face": str(resolved_face),
                        "faces": list(resolved_faces),
                        "pull_direction": list(direction),
                        "resolved_neutral_face": str(neutral_name),
                    },
                    modified=True,
                )
            gone = self._remove_feature(part, draft, body)
            errors.append(f"{neutral_name}: {update_error}"
                          + ("" if gone else " (and the dead feature could NOT be "
                                              "deleted - close the document without "
                                              "saving)"))
        self.conn.refresh_display()
        raise CodedError(
            "CATIA rejected the draft on every neutral face tried. "
            f"{angle} deg on {resolved_faces}, pulling direction {plane_key} "
            f"({'/'.join(str(v) for v in direction)}). Check the DIRECTION first: a "
            "face cannot be drafted along its own normal, and when it is, no neutral "
            "face can rescue it - the reported plate failed all five faces that way, "
            "while the same face drafted fine with the other two directions "
            "(2026-10-24). If the drafted face is a side wall, pull along an axis "
            "that is NOT that wall's normal. Only then try neutral_face: it has to "
            "touch the drafted face and be perpendicular to the pulling direction. "
            "Tried - " + "; ".join(errors)
        , code="FEATURE_REJECTED", stage="execute")

    def _thickness(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        offset = args["offset"]
        face_name = args.get("face_name")
        if not face_name:
            raise ArgumentRejected(
                "catia_thickness requires 'face_name' ('Face.N', 'F:...' fingerprint, or "
                "selector dict from catia_list_faces): the face to thicken."
            )
        resolved_face = self._select_faces(
            self._topo_measure(part),
            self._topology_cells("Face", body)[0],
            [face_name],
        )[0][0]
        face_ref = self._topo_reference("Face", self._topo_index(resolved_face, "Face"))

        # AddNewThickness(iFaceToThicken, iOffset) - 2 parameters.
        thickness = sf.AddNewThickness(face_ref, offset)

        self._safe_update(part, thickness)
        self.conn.refresh_display()
        msg = f"Thickness added: {offset} mm on {resolved_face}. Feature: '{thickness.Name}'"
        return success_result(
            "catia_thickness",
            msg,
            data={"feature_name": str(thickness.Name), "offset": offset, "face": str(resolved_face)},
            modified=True,
        )


def create_cosmetic_thread_feature(
    part: Any,
    lateral_face_ref: Any,
    limit_face_ref: Any,
    *,
    thread_diameter_mm: float,
    thread_pitch_mm: float,
    thread_depth_mm: float,
    thread_side: str = "right",
    standard: str = "NoStandard",
    measure_volume_mm3: Any = None,
) -> dict[str, Any]:
    """Create a volume-neutral external/internal cosmetic thread via ``AddNewThreadWithRef``.

    Matches RFC-003 ``P0-A2`` (``cosmetic_thread``) invariants on CATIA V5 B30 SP0:
    ``ΔV == 0`` and ``ΔA == 0`` relative to the underlying cylinder.
    """
    d_mm = float(thread_diameter_mm)
    p_mm = float(thread_pitch_mm)
    dp_mm = float(thread_depth_mm)
    if d_mm <= 0.0 or p_mm <= 0.0 or dp_mm <= 0.0:
        raise ArgumentRejected(
            "thread_diameter_mm, thread_pitch_mm, and thread_depth_mm must be > 0.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    side_norm = str(thread_side).strip().lower()
    if side_norm not in ("right", "left"):
        raise ArgumentRejected(
            f"thread_side must be 'right' or 'left', got {thread_side!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    side_code = 1 if side_norm == "left" else 0
    v_before = float(measure_volume_mm3()) if callable(measure_volume_mm3) else None

    sf = part.ShapeFactory
    thread = sf.AddNewThreadWithRef(lateral_face_ref, limit_face_ref)
    if standard and str(standard) != "NoStandard":
        try:
            thread.CreateStandardThreadDesignTable(str(standard))
        except Exception:  # noqa: BLE001 - optional on some CATIA builds
            pass
    thread.Diameter = d_mm
    thread.Pitch = p_mm
    thread.Depth = dp_mm
    thread.Side = side_code
    part.Update()

    v_after = float(measure_volume_mm3()) if callable(measure_volume_mm3) else None
    delta_v = (v_after - v_before) if (v_before is not None and v_after is not None) else 0.0
    return {
        "feature_name": str(getattr(thread, "Name", "")),
        "diameter_mm": d_mm,
        "pitch_mm": p_mm,
        "depth_mm": dp_mm,
        "side": side_norm,
        "standard": str(standard),
        "volume_delta_mm3": round(delta_v, 6),
    }

