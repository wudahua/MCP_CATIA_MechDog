"""GSD extrude/revolve/fill/offset/join/split/probe/thick/close mixin."""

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


class GSDSurfacesMixin:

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
        merging_distance_raw = args.get("merging_distance")
        merging_distance: float | None = None
        if merging_distance_raw is not None:
            try:
                merging_distance = float(merging_distance_raw)
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    f"catia_gsd_join 'merging_distance' must be a positive number (mm), got {merging_distance_raw!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                ) from exc
            if not math.isfinite(merging_distance) or merging_distance <= 0.0:
                raise ArgumentRejected(
                    f"catia_gsd_join 'merging_distance' must be finite and > 0 (mm), got {merging_distance_raw!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
        check_connexity = args.get("check_connexity")
        if check_connexity is not None and not isinstance(check_connexity, bool):
            raise ArgumentRejected(
                f"catia_gsd_join 'check_connexity' must be a boolean, got {check_connexity!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        self.conn.ensure_connected()
        refs = [self._ref(name) for name in elements]

        join = self._factory().AddNewJoin(refs[0], refs[1])
        for ref in refs[2:]:
            join.AddElement(ref)
        if merging_distance is not None:
            join.SetDeviation(merging_distance)
        if check_connexity is not None:
            join.SetConnex(check_connexity)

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
        from catia_mcp.tools.gsd.wireframe import GSDWireframeMixin
        coords: list[list[float]] = []
        for point in points:
            xyz = GSDWireframeMixin._as_xyz(point)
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
        keep_point = args.get("keep_point")
        keep_side = bool(args.get("keep_side", True))
        kp_dist: float | None = None
        if isinstance(keep_point, (list, tuple)) and len(keep_point) == 3:
            part = self.conn.get_active_part()
            probe_pt = None
            try:
                probe_pt = self._factory().AddNewPointCoord(
                    float(keep_point[0]), float(keep_point[1]), float(keep_point[2])
                )
                self._get_geoset().AppendHybridShape(probe_pt)
                part.UpdateObject(probe_pt)
                pt_ref = part.CreateReferenceFromObject(probe_pt)
                split_ref = part.CreateReferenceFromObject(split)
                d_cur = self._cutter_gap(split_ref, pt_ref)
                alt_orient = -orientation
                split.Orientation = alt_orient
                part.UpdateObject(split)
                d_alt = self._cutter_gap(split_ref, pt_ref)
                use_alt = False
                if d_cur is not None and d_alt is not None:
                    use_alt = (d_alt < d_cur) if keep_side else (d_alt > d_cur)
                if use_alt:
                    orientation = alt_orient
                    kp_dist = d_alt
                else:
                    split.Orientation = orientation
                    part.UpdateObject(split)
                    kp_dist = d_cur
            finally:
                if probe_pt is not None:
                    try:
                        self._drop_element(probe_pt)
                    except Exception:  # noqa: BLE001
                        pass
            if isinstance(result, dict):
                rdata = result.setdefault("data", {})
                rdata["orientation"] = orientation
                if kp_dist is not None:
                    rdata["keep_point_distance_mm"] = round(float(kp_dist), 6)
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
        msg = (
            header + "\n" + verdict
            + f" The grid is {samples} samples, not a proof: a curve can leave "
            "the target and come back between two of them, so raise 'samples' "
            "where clearance matters." + zero_note + minimum_note + cleanup
        )
        return success_result(
            "catia_measure_deviation",
            msg,
            data={
                "samples": samples,
                "header": header,
                "verdict": verdict,
                "notes": notes,
                "left_behind": list(still),
            },
            modified=bool(args.get("keep_points", False)),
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
        return success_result(
            "catia_surface_probe",
            f"Surface probe complete ({len(report.get('probes') or [])} probe(s), {len(failed)} failed).",
            data=report,
            modified=False,
        )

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
            msg = (
                f"ThickSurface solid created from '{args['surface']}' "
                f"({thickness1}/{thickness2} mm) on the SECOND attempt. The first "
                f"update failed with: {first_reason}. That is session-sensitive, "
                f"not a property of the surface - it succeeded with identical "
                f"arguments, so do not re-design on the strength of the first "
                f"failure. Feature: '{thick.Name}'"
            )
            return success_result(
                "catia_gsd_thick_surface",
                msg,
                data={"feature_name": str(thick.Name), "surface": str(args["surface"]), "thickness1": thickness1, "thickness2": thickness2, "retried": True},
                modified=True,
            )
        self.conn.refresh_display()
        msg = (
            f"ThickSurface solid created from '{args['surface']}' "
            f"({thickness1}/{thickness2} mm). Feature: '{thick.Name}'"
        )
        return success_result(
            "catia_gsd_thick_surface",
            msg,
            data={"feature_name": str(thick.Name), "surface": str(args["surface"]), "thickness1": thickness1, "thickness2": thickness2, "retried": False},
            modified=True,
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
        return success_result(
            "catia_gsd_close_surface",
            f"CloseSurface solid created from '{args['surface']}'. Feature: '{close.Name}'",
            data={"feature_name": str(close.Name), "surface": str(args["surface"])},
            modified=True,
        )
