"""GSD surface-engrave and curve-on-surface mixin."""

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
from catia_mcp.tools.gsd.helpers import (
    PLANE_MAP,
    POINT_OR_NAME,
    _ARGUMENT_ALIASES,
    _ENGRAVE_BURIED_RATIO,
    _ENGRAVE_FLOATING_RATIO,
    _MISSING_KEYS,
    _PROJECT_FRAGMENT_SHARE,
    _SPLIT_FAILURE_ACTIONS,
    _answered_boxes,
    _deviation_verdict,
    _engrave_outcome,
    _missing_key_error,
    _normalise_arguments,
    _probe_direction,
    _probe_points,
)


class GSDEngraveMixin:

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
                cells = _pkg_gsd_pkg().topology_cells(self.conn, part.Bodies.Item(name), "Face")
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
        cells = _pkg_gsd_pkg().topology_cells(self.conn, body, "Face")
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



def _pkg_gsd_pkg():
    import catia_mcp.tools.gsd as _mod
    return _mod
