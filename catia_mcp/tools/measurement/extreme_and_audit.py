"""Extreme-point probe, surface check, and shape audit mixin."""

from __future__ import annotations

import json
import math
import os
import re
import struct
import tempfile
import time
import uuid
from typing import Any

from catia_mcp import envelope, peak, tensor, units
from catia_mcp.arguments import (
    ELEMENT1_NAMES,
    ELEMENT2_NAMES,
    alias_properties as _alias_properties,
)
from catia_mcp.connection import CATIAConnection
from catia_mcp.topo_search import topology_cells
from catia_mcp.regime import (
    BOOK_MASS,
    BOOK_TOPOLOGY,
    MASS_PROPERTIES,
    MESH_EXPORT,
    TOPOLOGY,
    SessionBooks,
)
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PreconditionRejected,
    success_result,
)
from catia_mcp.topo_search import is_construction, nls_of, search_topology
from catia_mcp.update_errors import describe, failing_elements

from catia_mcp.tools.measurement.mesh_analysis import *  # noqa: F401,F403
from catia_mcp.tools.measurement.helpers import *  # noqa: F401,F403
from catia_mcp.tools.measurement.helpers import (
    _BOOKS, _BATCH_POINTS, _BATCH_SWEEP, _COLD_RATIO_NOTE,
    _MESH_CACHE, _MESH_CACHE_CLOUD_LIMIT, _MESH_CACHE_LIMIT, _MESH_CACHE_NOTE,
    _MESH_CLOUD_LIMIT, MESH_VERTEX_BOX_SHORT, _MIN_DISTANCE_POINTS,
    _M_TO_MM, _M2_TO_MM2, _M3_TO_MM3, _MASS_NOTE, _NLS_NOTE, _PART_COST_NOTE,
    _cost_first, _cost_remainder, _doc_is_saved, _document_key, _file_identity,
    _from_mesh, _group_same_warnings, _mesh_cache_get, _mesh_cache_put,
    _nls_fields, _pick, _placement_scale_check, _pose_note, _principal_moments,
    _route_name, _sig, _uniform_thickness,
)
from catia_mcp.tools.measurement.mesh_analysis import (
    _SOLID_NAME_HINTS, _SOLID_TYPE_HINTS, _curvature_stats, _fold_stats,
    _hide_body_datums, _hide_body_sketches, _hide_construct_geometry,
    _hide_other_bodies, _in_region, _interpolate_bins, _prominent_maxima,
    _read_show, _region_bounds, _restore_visibility, _seam_hint, _set_members,
    _set_tree, _shape_profile, _stl_extent, _stl_scan, _stl_triangles,
    _type_name, _write_show,
)


class MeasurementExtremeAuditMixin:
    #: Which datum plane a coordinate axis is measured against, and the fact that
    #: its positive offset moves toward the positive side. Measured on B30
    #: 2026-12-03 on a box x 0..40, y 0..30, z 0..20: PlaneYZ at offset +50 answers
    #: distance 10 (clear of x=40), PlaneZX at +50 answers 20 (clear of y=30),
    #: PlaneXY at +50 answers 30 (clear of z=20). A tool that trusted the plane
    #: NAMES instead would label the far side with the near side's sign.
    _EXTREME_PLANES = {"x": "PlaneYZ", "y": "PlaneZX", "z": "PlaneXY"}

    #: A plane this close to the material counts as touching. 1 nm: far below any
    #: tolerance this tool offers, and it keeps an exactly-tangent plane (which
    #: answers 0.0) on the "inside" side of the comparison.
    _TOUCH_MM = 1e-6

    def _extreme_point(self, axis: str = "all", tolerance_mm: float = 0.001,
                       document: str | None = None,
                       body_name: str | None = None) -> str:
        """The exact limit of the solid along an axis, by bisecting a plane gap.

        The mesh route in ``catia_get_bounding_box`` chords curved faces, so its
        bounds are a LOWER bound, which cannot prove a part fits (0.0675 mm on the
        2026-12-02 report's Z, 0.176 % measured on a rotated ellipse). GSD's
        ``AddNewExtremum`` is not a way out: its own name table exposes Direction
        and ExtremumType and nothing else, so the coordinate it computes is
        unreadable (measured 2026-12-03).

        The plane's minimum distance to the solid IS readable and is the true gap:
        0.005 mm clear answers 0.005000000, on the material answers 0. Bisecting
        that root costs one plane, moved by writing its Offset, at 3-5 ms a step.
        """
        axis = str(axis or "all").strip().lower().replace(" ", "")
        allowed = ("+x", "-x", "+y", "-y", "+z", "-z", "all")
        if axis not in allowed:
            raise ArgumentRejected(
                f"axis={axis!r} is not one of {', '.join(allowed)}. Nothing was "
                "measured.",
                code="BAD_ARGUMENT",
                stage="validate",
                next_actions=[
                    "Pass axis='+z' for the largest Z, '-z' for the smallest, or "
                    "'all' for the six extremes and the box they make",
                ])
        try:
            tolerance = float(tolerance_mm)
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                f"tolerance_mm must be a number; got {tolerance_mm!r}. Nothing was "
                "measured.",
                code="BAD_ARGUMENT", stage="validate") from exc
        if not 1e-6 <= tolerance <= 1.0:
            raise ArgumentRejected(
                f"tolerance_mm={tolerance} is outside [0.000001, 1.0] mm. Nothing "
                "was measured - a bracket wider than a millimetre is not a "
                "measurement of an extreme.",
                code="BAD_ARGUMENT", stage="validate")

        started = time.perf_counter()
        self.conn.ensure_connected()
        if document:
            self.opened_for_measurement = None
            doc = self._resolve_open_document(document)
            if self._is_product_document(doc):
                raise ArgumentRejected(
                    f"'{document}' is a Product, and an assembly is not one solid: "
                    "its envelope is the union of its parts' envelopes moved by "
                    "their placements, which catia_get_bounding_box already "
                    "aggregates. Nothing was measured.",
                    code="UNSUPPORTED_CAPABILITY",
                    stage="validate",
                    next_actions=[
                        "call catia_get_bounding_box(document=...) for the assembly, "
                        "then catia_get_extreme_point per part by its file path for "
                        "the axes that need to be exact",
                    ])
            part = self.conn.part_of(doc)
        else:
            part = self.conn.get_active_part()

        body, scope = self._measurable_body(part, body_name)
        if int(body.Shapes.Count) == 0:
            raise PreconditionRejected(self._no_solid_reason(
                part, body, str(part.Name)))

        axes = ["+x", "-x", "+y", "-y", "+z", "-z"] if axis == "all" else [axis]
        spa = part.Parent.GetWorkbench("SPAWorkbench")
        # Prefer the body's tip (last) solid feature over the body itself:
        # on B30, plane-to-body distance also sees unconsumed sketches inside
        # the body (measured on the 2026-12-23 glasses build, where an arc
        # ending at y=-50 made +y/-y report 0/-50 as proved=true while the
        # tip-feature reference matched the solid within chord sag).
        reference_source = "body"
        reference_feature: str | None = None
        body_ref = None
        try:
            tip_shapes = body.Shapes
            tip_count = int(tip_shapes.Count)
            if tip_count > 0:
                candidate = tip_shapes.Item(tip_count)
                if candidate is not None:
                    body_ref = part.CreateReferenceFromObject(candidate)
                    reference_source = "tip_feature"
                    reference_feature = str(getattr(candidate, "Name", "") or "") or None
        except Exception:  # noqa: BLE001 - fall back to the body reference
            body_ref = None
        if body_ref is None:
            body_ref = part.CreateReferenceFromObject(body)
            reference_source = "body"
            reference_feature = None

        rows: list[dict[str, Any]] = []
        unavailable: list[dict[str, Any]] = []
        # The ORIGINAL failure of each axis, so a one-axis call can re-raise the
        # reason it was given (NO_MATERIAL, DISTANCE_UNAVAILABLE) instead of a
        # generic "nothing measured" after the near-field retry also fails.
        original_errors: dict[str, Exception] = {}
        for wanted in axes:
            # ONE AXIS FAILING IS NOT SIX AXES FAILING (2026-12-11 report, Q7).
            # This route rides on CATIA's plane-to-solid distance, and that
            # operator stops answering for some directions on a body that does
            # not reach the datum planes: measured on B30 2026-12-11, a 20 mm
            # cube at (500,500,500) answered +z and -z and raised
            # EXTREME_NOT_FOUND for x and y. 'all' used to abort on the first
            # one, so two usable numbers were thrown away with the four missing
            # ones. Now each axis stands on its own and the failures are named.
            try:
                rows.append(self._extreme_along(part, spa, body_ref, wanted,
                                                tolerance))
            except Exception as error:            # noqa: BLE001 - named below
                # Even a one-axis call no longer stops here: the axis is handed
                # to the near-field walk, and only if that fails too does the
                # call refuse (with both reasons).
                original_errors[wanted] = error
                unavailable.append({
                    "axis": wanted,
                    "code": getattr(error, "code", None),
                    "reason": str(error).splitlines()[0][:240],
                })
        if not rows:
            # Not fatal any more: every axis that the far-field route could not
            # answer is offered to the near-field walk below, which reads the
            # same surface from 0.4 mm out instead of from metres away.
            pass
        # ── the claims are checked before they are published ──────────────
        # Two plane positions agreeing proves the operator is CONSISTENT, not
        # that it is right (envelope.py has the measurements). On the 2026-12-11
        # report's wheel this route answered +x = 400.000000 for a mesh that ends
        # at 322.125 and published it as proved, while refusing four axes for the
        # same operator's sake. The mesh is the one independent bound on hand, so
        # every claim is put against it before any of it is reported.
        mesh_low: list[float] | None = None
        mesh_high: list[float] | None = None
        mesh_note = ""
        mesh_error = ""
        refuted: list[dict[str, Any]] = []
        cloud: list[float] = []
        try:
            mesh_low, mesh_high, cloud, _mesh_seen, mesh_note = self._mesh_export(
                part, _MESH_CLOUD_LIMIT)
        except Exception as error:              # noqa: BLE001 - named in the reply
            mesh_error = str(error).splitlines()[0][:200]
        allowances = {
            letter: envelope.chord_allowance(mesh_high[index] - mesh_low[index])
            for index, letter in enumerate("xyz")
        } if mesh_low is not None and mesh_high is not None else {}
        kept: list[dict[str, Any]] = []
        for row in rows:
            letter = str(row["axis"])[1]
            index = "xyz".index(letter)
            want_max = str(row["axis"]).startswith("+")
            verdict = envelope.check_claim(
                row["extreme_mm"],
                None if mesh_low is None else mesh_low[index],
                None if mesh_high is None else mesh_high[index],
                allowances.get(letter, envelope.CHORD_FLOOR_MM),
                want_max=want_max)
            row["cross_check"] = verdict
            if verdict["verdict"] == envelope.VERDICT_HIGH:
                refuted.append({"axis": row["axis"], **verdict})
            else:
                kept.append(row)
        if refuted and not kept:
            # Do NOT give up here: a claim the mesh refused is a reason to
            # distrust the far-field route, not a reason to have no answer. The
            # second route below reads the same surface from 0.4 mm out, where
            # the operator was measured exact on this very part, and it is what
            # recovered 322.320000 on the 2026-12-11 wheel.
            pass
        rows = kept

        # ── the second route: near-field walk on every axis still missing ──
        # Applies to the refused axes AND the ones the far-field route could not
        # answer at all (EXTREME_NOT_FOUND), because both are the same failure:
        # the operator was asked from too far away.
        recovered: list[dict[str, Any]] = []
        still_unavailable: list[dict[str, Any]] = list(unavailable)
        want_near_field = [item["axis"] for item in refuted] + [
            item["axis"] for item in (unavailable or [])]
        if want_near_field and cloud and mesh_low is not None and mesh_high is not None:
            still_unavailable = []
            for wanted in want_near_field:
                try:
                    recovered.append(self._extreme_near_field(
                        part, body_ref, wanted, cloud, mesh_low, mesh_high,
                        tolerance))
                except Exception as error:          # noqa: BLE001 - reported
                    still_unavailable.append({
                        "axis": wanted,
                        "code": getattr(error, "code", None),
                        "reason": str(error).splitlines()[0][:240],
                    })
            rows = kept + recovered

        # ── the third route: exact BRep face plane-gap subtraction ────────
        # When tip_feature is a pocket, tip_feature can miss outer faces and
        # return an extreme strictly inside the STL mesh (e.g. z=-1.5 on a
        # z=-2..+2 arm). Measuring exterior offset planes against every BRep
        # solid Face recovers exact 6-axis bounds (0.00e+00 mm diff on B32).
        if mesh_low is not None and mesh_high is not None:
            unavail_axes = {item["axis"] for item in still_unavailable}
            row_by_axis = {row["axis"]: row for row in rows}
            need_face_fallback: list[str] = []
            for wanted in axes:
                if wanted in unavail_axes:
                    need_face_fallback.append(wanted)
                    continue
                r = row_by_axis.get(wanted)
                if r is None:
                    need_face_fallback.append(wanted)
                    continue
                idx = "xyz".index(wanted[1])
                interior = (
                    (wanted[0] == "+" and float(r["extreme_mm"]) < mesh_high[idx] - 0.01)
                    or (wanted[0] == "-" and float(r["extreme_mm"]) > mesh_low[idx] + 0.01)
                )
                if (not r.get("proved")) or interior:
                    need_face_fallback.append(wanted)
            if need_face_fallback:
                face_recovered = self._extreme_by_solid_faces(
                    part, body, spa, need_face_fallback, mesh_low, mesh_high,
                    tolerance, allowances,
                )
                if face_recovered:
                    for ax_k, f_row in face_recovered.items():
                        row_by_axis[ax_k] = f_row
                    rows = [row_by_axis[w] for w in axes if w in row_by_axis]
                    still_unavailable = [
                        item for item in still_unavailable
                        if item["axis"] not in face_recovered
                    ]

        if refuted and not rows:
            raise CodedError(
                "Every extreme this call read was contradicted by the mesh, and "
                "the near-field walk could not replace them either: "
                + envelope.describe(refuted, f"'{body.Name}'")
                + ". Nothing was changed in the model.",
                code="EXTREME_CONTRADICTED", stage="execute",
                data={
                    "refuted": refuted,
                    "mesh_min": mesh_low,
                    "mesh_max": mesh_high,
                    "mesh_note": mesh_note,
                    "allowance_mm": allowances,
                },
                next_actions=[
                    "call catia_get_bounding_box(method='mesh') for the only bound "
                    "this build can prove on a case like this: it is exact up to "
                    "the chording its reply states",
                ])
        if not rows:
            # One axis, one reason: re-raise what that axis actually said. The
            # near-field route was tried first, so this is reached only when both
            # routes failed, and NO_MATERIAL still means what it says.
            if axis != "all" and axis in original_errors:
                raise original_errors[axis]
            raise CodedError(
                "None of the six axes could be measured on '" + str(body.Name)
                + "': " + "; ".join(f"{item['axis']} ({item['code']})"
                                    for item in still_unavailable)
                + ". The plane-gap route answered nothing from outside the solid "
                "and the near-field walk had no seed or no readable gap there. "
                "Nothing was changed in the model.",
                code="EXTREME_NOT_FOUND", stage="execute",
                data={"unavailable": still_unavailable,
                      "refuted": refuted, "mesh_min": mesh_low,
                      "mesh_max": mesh_high})
        elapsed = round((time.perf_counter() - started) * 1000, 1)

        # The box only exists when all six were asked for. Building it from a
        # subset would be a box with four invented sides.
        box = None
        if len(rows) == 6:
            lows = {row["axis"][1]: row for row in rows if row["axis"][0] == "-"}
            highs = {row["axis"][1]: row for row in rows if row["axis"][0] == "+"}
            box = {
                "min": {letter: lows[letter]["extreme_mm"] for letter in "xyz"},
                "max": {letter: highs[letter]["extreme_mm"] for letter in "xyz"},
                "dimensions": {f"length_{letter}":
                               round(highs[letter]["extreme_mm"]
                                     - lows[letter]["extreme_mm"], 6)
                               for letter in "xyz"},
            }

        probes = sum(row["probes"] for row in rows)
        worst = max(row["bracket_mm"] for row in rows)
        routed = sorted({row.get("method", "plane_gap_subtraction")
                         for row in rows})
        # An envelope is six numbers or it is not an envelope: a box built from
        # the four that answered would have two invented sides. A refused claim
        # that the near-field walk replaced is not a missing side.
        proved = all(row["proved"] for row in rows) and not still_unavailable
        # THE REFUSAL COMES FIRST. It is why the number in the next sentence
        # came from a different route, and a reader who stops after one line must
        # not think the plane-gap route produced it.
        message = ""
        if refuted:
            message += (
                "REFUSED by the mesh check: " + envelope.describe(refuted) + ". "
                + (f"Those axes were then re-measured from 0.4 mm outside the "
                   f"surface ({', '.join(row['axis'] for row in recovered)}) and are "
                   "published below; the plane-gap numbers are not."
                   if recovered else
                   "None of them could be re-measured, so none is published.") + " ")
        if box is not None:
            message += (
                f"Box from six exact extremes of '{body.Name}': x "
                f"{box['min']['x']:.6f}..{box['max']['x']:.6f}, y "
                f"{box['min']['y']:.6f}..{box['max']['y']:.6f}, z "
                f"{box['min']['z']:.6f}..{box['max']['z']:.6f} mm "
                f"({', '.join(routed)}; {probes} probes in {elapsed} ms). "
                "Every side is either two agreeing plane readings or a near-field "
                "walk, and every one of them was put against the mesh box before "
                "it was reported.")
        else:
            row = rows[0]
            if row.get("method") == "near_field_walk":
                message += (
                    f"Extreme {row['axis']} of '{body.Name}' is "
                    f"{row['extreme_mm']:.6f} mm: found by walking the surface "
                    f"0.4 mm outside it ({row['probes']} near-field probes in "
                    f"{elapsed} ms). The mesh's own side was "
                    f"{row['mesh_side_mm']:.6f}, so the tessellation was "
                    f"{row['mesh_short_mm']:.6f} mm short of the surface - which "
                    "is the chording, and it is why a mesh box cannot prove this "
                    "number.")
            else:
                message += (
                    f"Extreme {row['axis']} of '{body.Name}' is "
                    f"{row['extreme_mm']:.6f} mm: two planes at "
                    f"{row['readings'][0]['plane_mm']:.6f} and "
                    f"{row['readings'][1]['plane_mm']:.6f} mm each subtract their gap to "
                    f"it, and the two answers differ by {row['bracket_mm']:.6f} mm "
                    f"({row['probes']} probes in {elapsed} ms).")
        if still_unavailable:
            message += (
                " NOT MEASURED: " + ", ".join(item["axis"]
                                              for item in still_unavailable)
                + " - neither route could read that direction (the plane-gap "
                "route answered nothing from outside, and the near-field walk had "
                "no seed or no readable gap), so no box is reported: a box needs "
                "all six sides. The reason for the first: "
                + (still_unavailable[0].get("reason") or "?"))

        if not proved:
            missed = [row["axis"] for row in rows if not row["proved"]]
            message += (
                f" NOT PROVED for {', '.join(missed)}: the two readings differ by "
                f"more than the requested {tolerance} mm, so read lower_mm/upper_mm "
                "for those instead of the rounded number.")

        payload: dict[str, Any] = {
            "message": message,
            "axis": axis,
            "body": str(body.Name),
            "scope": scope,
            "reference_source": reference_source,
            **({"reference_feature": reference_feature}
               if reference_feature is not None else {}),
            "tolerance_mm": tolerance,
            "extremes": rows,
            "proved": proved,
            "exact_envelope": proved,
            "method": (routed[0] if len(routed) == 1 else "mixed"),
            "routes": {row["axis"]: row.get("method", "plane_gap_subtraction")
                       for row in rows},
            "cross_checked_against_mesh": {
                "verdict": ("all_consistent" if rows and not refuted
                            else ("none_consistent" if not rows else "some_refused")),
                "mesh_min": mesh_low,
                "mesh_max": mesh_high,
                "allowance_mm": allowances,
                "note": (
                    "every claim in 'extremes' was put against the STL mesh box: "
                    "the mesh tessellates the surface, so it differs from the real "
                    "box by the chord sag and nothing else, and a claim outside "
                    "that sag is not an extreme of this solid. Agreement between "
                    "the two plane readings proves only that the operator is "
                    "consistent, which is how a wrong extreme was published for "
                    "this part until 0.3.182."
                    + (f" The mesh export failed: {mesh_error}" if mesh_error else "")),
            },
            **({"refuted": refuted} if refuted else {}),
            "probes": probes,
            "elapsed_ms": elapsed,
            **({"unavailable": still_unavailable} if still_unavailable else {}),
            **({"axes_measured": [row["axis"] for row in rows]}
               if still_unavailable else {}),
            "measured": "the SOLID only: a visible surface or wireframe outside the "
                        "body is in catia_get_bounding_box's mesh box and is not in "
                        "these numbers",
            "how": (
                "a datum plane is placed OUTSIDE the solid and its offset towards the "
                "body is written once; SPAWorkbench's plane-to-solid minimum distance "
                "then equals (plane - extreme) exactly, with slope 1, so the extreme "
                "is a subtraction. Measured: 0.005 mm clear reads 0.005000000, and "
                "t - gap stays 20.0000000 from t=25 down to t=20.001 on both a box "
                "and a cylinder. Two plane positions are used, and their AGREEMENT "
                "IS CONSISTENCY, NOT PROOF: on the 2026-12-11 report's wheel that "
                "operator answered a surface at x=400 (planes at 330/400 reading a "
                "0.0 gap, a point at 600 reading 200.0) while the solid ends at "
                "322.32, so both readings agreed on a number 77.9 mm out. Every "
                "claim is therefore put against the STL mesh box before it is "
                "reported - see 'cross_checked_against_mesh' - and a claim outside "
                "that box by more than its chording allowance is refused, never "
                "published. Bisecting 'gap == 0' is not used either: it came out "
                "0.001465 mm large on every side of a box, because the distance "
                "solver floors at 0 under about 0.001 mm."),
        }
        if box is not None:
            payload["box"] = box
        if self.opened_for_measurement:
            payload["opened"] = (
                f"'{self.opened_for_measurement}' existed only as a component of an "
                "open assembly, so it was opened as its own document to be "
                "measured; it stays open (close it with catia_close_document).")
        msg = (
            f"Extreme point measured (axis={axis}, proved={payload.get('proved')}, "
            f"reference_source={payload.get('reference_source')})."
        )
        return self._envelope_json("catia_get_extreme_point", payload, message=msg, modified=False)

    def _extreme_along(self, part: Any, spa: Any, body_ref: Any, axis: str,
                       tolerance: float) -> dict[str, Any]:
        """Read one axis: a plane outside the solid, subtract the gap it reports.

        WHY NOT BISECTION: bisecting "distance == 0" came out 0.001465 mm LARGE on
        every side of a box, because the distance solver floors at 0 for a gap
        under about 0.001 mm (measured: 0.001 reads 0.001000000000001, 0.0005 reads
        0.0). Bisection converges on that floor, not on the surface.

        WHY SUBTRACTION IS EXACT: a plane outside the solid has, as its nearest
        point, the solid's own extreme in that direction - so the gap is exactly
        ``plane_position - extreme``, with slope 1, for any body. Measured on a box
        and on a cylinder: t - gap = 20.0000000 at every t from 25 down to 20.001.
        So one reading, taken clear of the floor, gives the extreme by subtraction,
        and a second reading further out proves it independently.

        The seed is found without one: the mesh box cannot serve (it describes the
        whole exported document, visible surfaces included) and the solid's own
        centre of gravity is not readable here (GetCOG fails on a solid measurable,
        Inertias.Add returns an object with no COG member - measured 2026-12-03).
        """
        want_max = axis.startswith("+")
        letter = axis[1]
        plane_name = self._EXTREME_PLANES[letter]
        hs = part.HybridShapeFactory
        base = part.CreateReferenceFromObject(getattr(part.OriginElements,
                                                      plane_name))
        plane = hs.AddNewPlaneOffset(base, 0.0, False)
        part.UpdateObject(plane)
        measurable = spa.GetMeasurable(part.CreateReferenceFromObject(plane))
        probes = 0

        def gap(where: float) -> float:
            """Distance from a plane at `where` along the axis to the solid."""
            nonlocal probes
            plane.Offset.Value = float(where)
            part.UpdateObject(plane)
            probes += 1
            try:
                return float(measurable.GetMinimumDistance(body_ref))
            except Exception as exc:  # noqa: BLE001 - reported with the position
                raise CodedError(
                    f"CATIA's plane-to-solid minimum distance failed on {axis}, "
                    f"with the plane at {where:.6f} mm. Nothing was changed in the "
                    "model, and no number is reported because a value invented here "
                    "would be indistinguishable from a measurement. This operator is "
                    "only trustworthy while the material reaches the datum planes: "
                    "measured 2026-12-03 on a pad built from a sketch 500 mm off "
                    "PlaneXY, it answered 0.0 for an x-plane 1 mm clear of the body "
                    "and reported a closest point at x=41 on a body that ends at "
                    "x=40, while the same plane on a body at the origin answered "
                    "1.0 correctly.",
                    code="DISTANCE_UNAVAILABLE",
                    stage="execute",
                    next_actions=[
                        "call catia_get_bounding_box for a mesh box (a lower bound, "
                        "0.5-1.5 % short on curved faces) - it has no datum-plane "
                        "dependence",
                        "or measure the part after its material straddles the "
                        "origin: the exact route was verified on parts built on "
                        "PlaneXY at z 0..20, both flat-faced and curved",
                    ]) from exc

        # A gap this wide is read exactly: the floor is under 0.001 mm, so keep
        # every reading well clear of it (and 20x the caller's tolerance, so a
        # caller asking for something tighter is told rather than quietly served).
        margin = max(0.01, 20.0 * tolerance)

        # 1. A plane position that touches the solid. `gap(0)` IS the distance to
        #    the near face, so a plane at +gap(0) (body to the right) or -gap(0)
        #    (body to the left) lands exactly on it - one probe, no scanning. An
        #    earlier version doubled outward from the datum instead, which stepped
        #    straight over a body thinner than the step: a solid at x 500..540 was
        #    skipped by samples at 512 -> 1024.
        seed = None
        datum_gap = gap(0.0)
        if datum_gap <= self._TOUCH_MM:
            seed = 0.0
        else:
            for candidate in (-datum_gap, datum_gap):
                if gap(candidate) <= self._TOUCH_MM:
                    seed = candidate
                    break
        if seed is None:
            # Defensive: the two probes above are the near face by construction, so
            # this only fires if the distance solver is not answering a gap at all.
            raise CodedError(
                f"No material could be reached along {axis}: a plane on the datum "
                f"is {datum_gap:.6f} mm from the body, and planes at "
                f"{-datum_gap:.6f} and {datum_gap:.6f} miss it too. Nothing was "
                "changed in the model.",
                code="NO_MATERIAL",
                stage="execute",
                next_actions=[
                    "check catia_list_bodies / catia_list_features - the main body "
                    "may be empty, and catia_get_bounding_box agrees on that",
                ])

        # 2. Walk out of the body until the gap is wide enough to read exactly.
        #    Ten metres is the ceiling: a CATIA part is not bigger, and on the
        #    parts where the operator stops answering it returns 0 for every
        #    offset, so an unbounded walk would only reach 1e18 before giving up.
        direction = 1.0 if want_max else -1.0
        step = 1.0
        clear = None
        tried = seed
        while step <= 10_000.0:
            candidate = seed + direction * step
            tried = candidate
            distance = gap(candidate)
            if distance > margin:
                clear = (candidate, distance)
                break
            step *= 2.0
        if clear is None:
            raise CodedError(
                f"The solid still surrounds every plane tried along {axis} out to "
                f"{abs(tried):.0f} mm from {seed:.3f}: no face was found in that "
                "direction, so nothing is reported. On this build that happens when "
                "the material does not reach the datum planes - measured 2026-12-03: "
                "a pad built from a sketch 500 mm off PlaneXY made the "
                "plane-to-solid distance answer 0.0 at every offset, and the closest "
                "point it gave was not on the body at all. Nothing was changed in "
                "the model.",
                code="EXTREME_NOT_FOUND", stage="execute",
                next_actions=[
                    "call catia_get_bounding_box for a mesh box (a lower bound, "
                    "0.5-1.5 % short on curved faces) - it does not depend on the "
                    "datum planes",
                ])

        # 3. Two readings, one just past the margin and one well past it. The gap
        #    is linear here, so both subtract to the same extreme; the spread
        #    between them is the proof, and it is what gets reported.
        first_t, first_gap = clear
        near = first_t - direction * (first_gap - margin)
        near_gap = gap(near)
        if near_gap <= 0.0:
            # The refinement overshot onto the material: keep the probe that was
            # measured clear rather than a computed one that is not.
            near, near_gap = first_t, first_gap
        far = near + direction * max(1.0, 10.0 * margin)
        far_gap = gap(far)

        estimates = [near - direction * near_gap, far - direction * far_gap]
        lower, upper = min(estimates), max(estimates)
        agreement = upper - lower
        return {
            "axis": axis,
            "extreme_mm": round((lower + upper) / 2.0, 6),
            "lower_mm": round(lower, 6),
            "upper_mm": round(upper, 6),
            "bracket_mm": round(agreement, 6),
            "proved": agreement <= tolerance,
            "readings": [
                {"plane_mm": round(near, 6), "gap_mm": round(near_gap, 6),
                 "extreme_mm": round(estimates[0], 6)},
                {"plane_mm": round(far, 6), "gap_mm": round(far_gap, 6),
                 "extreme_mm": round(estimates[1], 6)},
            ],
            "iterations": 2,
            "probes": probes,
            "plane": plane_name,
        }

    #: How far outside the solid the near-field probe stands, in mm. At this
    #: range the distance operator is exact (measured on the wheel: slope
    #: 1.000457 and x - gap constant to 0.0003 mm over ten 0.1 mm steps) and it
    #: is well above the solver's ~0.001 mm floor. The same operator 8 mm out
    #: answered a 0.0 gap on that part.
    _NEAR_FIELD_CLEARANCE_MM = 0.4

    #: Grid the walk stops on. The score is a coordinate in mm, and one sondary
    #: probe is ~50 ms warm, so 0.01 is where accuracy stops paying.
    _NEAR_FIELD_MIN_STEP_MM = 0.02

    def _extreme_by_solid_faces(
        self,
        part: Any,
        body: Any,
        spa: Any,
        axes_needed: list[str],
        mesh_low: list[float],
        mesh_high: list[float],
        tolerance: float,
        allowances: dict[str, float],
    ) -> dict[str, dict[str, Any]]:
        """Measure exact extremes by minimum distance from exterior offset planes to solid BRep faces."""
        if not axes_needed:
            return {}
        try:
            faces = topology_cells(self.conn, body, "Face")
        except Exception:  # noqa: BLE001
            return {}
        f_refs = [f.Reference for f in faces if getattr(f, "Reference", None) is not None]
        if not f_refs or len(f_refs) > 400:
            return {}
        hs = part.HybridShapeFactory
        og = part.OriginElements
        sel = part.Parent.Selection
        plane_map = {"x": og.PlaneYZ, "y": og.PlaneZX, "z": og.PlaneXY}
        name_map = {"x": "PlaneYZ", "y": "PlaneZX", "z": "PlaneXY"}
        out: dict[str, dict[str, Any]] = {}
        for wanted in axes_needed:
            ax_ch = wanted[1]
            idx = "xyz".index(ax_ch)
            want_max = wanted[0] == "+"
            sign = 1.0 if want_max else -1.0
            anchor = mesh_high[idx] if want_max else mesh_low[idx]
            try:
                base_ref = part.CreateReferenceFromObject(plane_map[ax_ch])
                readings: list[dict[str, Any]] = []
                vals: list[float] = []
                probes = 0
                for delta in (5.0, 15.0):
                    t = anchor + sign * delta
                    pl = None
                    try:
                        pl = hs.AddNewPlaneOffset(base_ref, abs(t), t < 0.0)
                        part.UpdateObject(pl)
                        pm = spa.GetMeasurable(part.CreateReferenceFromObject(pl))
                        best = min(float(pm.GetMinimumDistance(fr)) for fr in f_refs)
                        probes += len(f_refs)
                        est = t - sign * best
                        vals.append(est)
                        readings.append({
                            "plane_mm": round(t, 6),
                            "gap_mm": round(best, 6),
                            "extreme_mm": round(est, 6),
                        })
                    finally:
                        if pl is not None:
                            try:
                                sel.Clear()
                                sel.Add(pl)
                                sel.Delete()
                                sel.Clear()
                            except Exception:  # noqa: BLE001
                                pass
                if len(vals) < 2:
                    continue
                lower, upper = min(vals), max(vals)
                agreement = upper - lower
                extreme_mm = round((lower + upper) / 2.0, 6)
                verdict = envelope.check_claim(
                    extreme_mm,
                    mesh_low[idx],
                    mesh_high[idx],
                    allowances.get(ax_ch, envelope.CHORD_FLOOR_MM),
                    want_max=want_max,
                )
                if verdict["verdict"] == envelope.VERDICT_HIGH:
                    continue
                out[wanted] = {
                    "axis": wanted,
                    "extreme_mm": extreme_mm,
                    "lower_mm": round(lower, 6),
                    "upper_mm": round(upper, 6),
                    "bracket_mm": round(agreement, 6),
                    "proved": agreement <= tolerance,
                    "readings": readings,
                    "iterations": 2,
                    "probes": probes,
                    "plane": name_map[ax_ch],
                    "method": "brep_face_plane_gap",
                    "cross_check": verdict,
                }
            except Exception:  # noqa: BLE001
                continue
        return out

    def _extreme_near_field(self, part: Any, body_ref: Any, axis: str,
                            cloud: list[float], mesh_low: list[float],
                            mesh_high: list[float],
                            tolerance: float) -> dict[str, Any]:
        """Walk the surface with a near-field probe until the extreme is found.

        The plane-gap route reads from far outside and subtracts, which is exact
        only while the operator is honest at that range - and on the 2026-12-11
        report's wheel it is not: a plane 8 mm clear reads 0.0. Within a
        millimetre it is exact, so this route stands at ``clearance`` outside the
        solid and moves the probe ALONG the surface, maximising

            score(u, v) = A_probe - distance(P(u, v))

        i.e. the surface's own coordinate on the meridian under the probe. The
        maximum of that score over the two cross axes is the extreme, and the
        mesh says where to start: its outermost vertices are on the surface, so
        the peak is within a chording of them (0.195 mm on that wheel, which the
        walk recovered as 322.320000 against a mesh 322.125).

        ONE point feature is created and then MOVED between probes: a walk costs
        hundreds of readings and one feature per reading would fill the tree. The
        vocabulary is the plane route's, so a caller sees the same fields.
        """
        spa = part.Parent.GetWorkbench("SPAWorkbench")
        hs = part.HybridShapeFactory
        index = "xyz".index(axis[1])
        flip = 1.0 if axis[0] == "+" else -1.0
        others = [j for j in range(3) if j != index]
        anchor = flip * (mesh_high[index] if flip > 0 else mesh_low[index])

        probe = hs.AddNewPointCoord(0.0, 0.0, 0.0)
        part.UpdateObject(probe)
        measurable = spa.GetMeasurable(part.CreateReferenceFromObject(probe))
        probes = 0

        def gap_at(coords: list[float]) -> float:
            """Distance from one point to the solid - the only measurement used."""
            nonlocal probes
            probe.X.Value = float(coords[0])
            probe.Y.Value = float(coords[1])
            probe.Z.Value = float(coords[2])
            part.UpdateObject(probe)
            probes += 1
            return float(measurable.GetMinimumDistance(body_ref))

        if len(cloud) < 3:
            raise CodedError(
                f"The mesh of '{part.Name}' came back without vertices, so the "
                f"near-field walk has nowhere to start on {axis}. Nothing was "
                "changed in the model.",
                code="EXTREME_NOT_FOUND", stage="execute")

        # Seeds: the mesh vertices nearest the far end of this axis, at most one
        # per millimetre of the two cross axes - a wheel has thousands of them
        # and they are all the same peak.
        seeds: list[tuple[float, float, float]] = []
        taken: set[tuple[int, int]] = set()
        for i in range(0, len(cloud) - 2, 3):
            point = (cloud[i], cloud[i + 1], cloud[i + 2])
            along = flip * point[index]
            if along < anchor - 1.0:
                continue
            key = (int(round(point[others[0]])), int(round(point[others[1]])))
            if key in taken:
                continue
            taken.add(key)
            seeds.append((along, point[others[0]], point[others[1]]))
        seeds.sort(key=lambda item: -item[0])
        # Two seeds: each probe costs ~110 ms on a 593-face solid, and a walk that
        # starts coarse gets to the peak in a few long steps (the wheel's peak was
        # 13 mm from the outermost vertex). A third seed tripled the cost for
        # 0.000004 mm on that part.
        seeds = seeds[:2]
        if not seeds:
            raise CodedError(
                f"No mesh vertex of '{part.Name}' lies within 1 mm of the mesh's "
                f"own {axis} extreme, so the walk has no seed. Nothing was "
                "changed in the model.",
                code="EXTREME_NOT_FOUND", stage="execute")

        def score(u: float, v: float) -> float | None:
            """The surface's own coordinate on the meridian under the probe.

            ``along - distance`` is exact for any probe OUTSIDE the solid, so the
            probe's clearance cancels out of the score and the same function is
            usable for every seed.
            """
            along = anchor + self._NEAR_FIELD_CLEARANCE_MM
            # A probe that lands inside the solid reads 0, and 0 is not a perfect
            # score - stand further out until the reading is a real gap.
            for _ in range(6):
                coords = [0.0, 0.0, 0.0]
                coords[others[0]] = u
                coords[others[1]] = v
                coords[index] = flip * along
                distance = gap_at(coords)
                if distance > 0.02:
                    return along - distance
                along += 0.5
            return None

        best: dict[str, Any] | None = None
        walks: list[dict[str, Any]] = []
        for seed_along, u, v in seeds:
            walk = peak.compass_search(
                score, (u, v),
                step=4.0,
                min_step=max(self._NEAR_FIELD_MIN_STEP_MM, tolerance),
                tolerance=max(1e-5, tolerance * 0.01),
                max_evaluations=120,
                bounds=(mesh_low[others[0]] - 1.0, mesh_high[others[0]] + 1.0,
                        mesh_low[others[1]] - 1.0, mesh_high[others[1]] + 1.0))
            walks.append({"seed_u": round(u, 4), "seed_v": round(v, 4),
                          "u": round(walk["point"][0], 4),
                          "v": round(walk["point"][1], 4),
                          "score": None if walk["score"] is None
                          else round(walk["score"], 6),
                          "evaluations": walk["evaluations"],
                          "halvings": walk["halvings"]})
            if walk["score"] is not None and (best is None
                                              or walk["score"] > best["score"]):
                best = walk
        if best is None:
            raise CodedError(
                f"The near-field walk found no readable gap on {axis} of "
                f"'{part.Name}' ({probes} probes). Nothing was changed in the "
                "model.",
                code="EXTREME_NOT_FOUND", stage="execute",
                data={"walks": walks})

        # What the grid cost: the peak is known to lie within one step of the
        # grid point found, so the score at the four neighbouring grid points
        # bounds the error - measured, not assumed. It is second order on a
        # smooth peak (0.000001 mm here for a 0.02 mm grid), which is why a
        # coarse walk can be published as exact.
        u_best, v_best = best["point"]
        step = max(self._NEAR_FIELD_MIN_STEP_MM, tolerance)
        neighbours = []
        for du, dv in ((step, 0.0), (-step, 0.0), (0.0, step), (0.0, -step)):
            value = score(u_best + du, v_best + dv)
            if value is not None:
                neighbours.append(value)
        bracket = round(max(abs(float(best["score"]) - value)
                            for value in neighbours), 6) if neighbours else 0.0
        extreme = round(flip * float(best["score"]), 6)
        mesh_side = round(flip * anchor, 6)
        row = {
            "axis": axis,
            "extreme_mm": extreme,
            "lower_mm": round(flip * (float(best["score"]) - bracket), 6),
            "upper_mm": round(flip * (float(best["score"]) + bracket), 6),
            "bracket_mm": bracket,
            "proved": bracket <= tolerance,
            "readings": [{"plane_mm": round(anchor + flip * (
                self._NEAR_FIELD_CLEARANCE_MM), 6), "gap_mm": None,
                "extreme_mm": extreme}],
            "iterations": sum(walk["evaluations"] for walk in walks),
            "probes": probes,
            "plane": "",
            "method": "near_field_walk",
            "mesh_side_mm": mesh_side,
            "mesh_short_mm": round(abs(extreme) - abs(mesh_side), 6),
            "resolution_mm": max(self._NEAR_FIELD_MIN_STEP_MM, tolerance),
            "neighbour_scores_mm": [round(value, 6) for value in neighbours],
            "walk": {"seed_count": len(seeds), "walks": walks},
            "why": (
                "the plane-gap route cannot be used on this part: it reads from "
                "far outside the solid, where the operator answered a surface at "
                "x=400 on the 2026-12-11 wheel. This route stands 0.4 mm outside "
                "instead, where the same operator is exact (slope 1.000457 over "
                "ten 0.1 mm steps), and moves the probe along the surface until "
                "the score stops rising - so the extreme comes from readings the "
                "operator is known to get right."),
        }
        return row


    def _check_surface(self, crease_deg: float = 25.0, cap: int = 600000,
                       document: str | None = None,
                       region: Any = None, top: int = 8,
                       thickness: float | None = None,
                       include_construction: bool = False,
                       brief: bool = False) -> str:
        """Dihedral-angle report of the active part's mesh: the zebra substitute.

        CATIA V5 exposes no zebra, curvature-comb or environment-mapping object
        to automation (measured 2026-11-03 against a live B30: the viewer answers
        ``RenderingMode`` and returns an unresolvable attribute for ``Zebra``,
        ``EnvironmentMapping`` and ``AnalysisMode``; HybridShapeFactory answers
        AddNewHealing, AddNewBlend, AddNewConnect, AddNewCurveSmooth, AddNewFill
        and no ``AddNewMatch``). So "is this surface smooth at the seam" has to be
        answered from geometry, and the mesh carries it: across every interior
        edge take the angle between the two triangle normals. A G0 fold survives
        as tens of degrees; a G1 blend collapses it.

        Read ``fold_deg.median`` first, not ``max``: the STL chords every curved
        face, so a cylinder has a nonzero fold across all of its facet edges and
        that background is the median. A crease is an edge far above it.

        SOLID ONLY, AND THAT IS NEW (0.3.99): the mesh includes every VISIBLE
        element, so a part with its construction geometry on screen was measured
        on both at once - 5 boundary / 3277 non-manifold edges on a solid whose
        own mesh reads 0 / 0 (2026-11-10 report). This now hides the geometrical
        sets for the duration of the export and puts them back afterwards,
        keeping any element that CARRIES the solid (a ThickSurface lives inside
        its set, and hiding that set empties the STL). Pass
        ``include_construction=True`` for the old behaviour, i.e. to measure what
        is on screen.
        """
        self.conn.ensure_connected()
        bounds = _region_bounds(region)
        part = self.conn.get_active_part()
        if document:
            doc = self._resolve_open_document(document)
            try:
                part = self.conn.part_of(doc)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"'{document}' is not a Part document ({exc}); the mesh check "
                    f"reads the geometry of one part."
                ) from exc
        captured: dict[str, Any] = {}

        def grab(path: str) -> None:
            # Runs INSIDE _mesh_export, before its finally removes the temporary
            # directory - the file is gone by the time the call returns.
            captured["stats"] = _fold_stats(path, crease_deg, cap, bounds, top)
            # Same file, second pass: the curvature block answers the other
            # question a surface raises - "will it take this thickness" - and
            # costs one more read of a mesh already in hand.
            captured["curvature"] = _curvature_stats(path, thickness, top, bounds)

        scope_info: dict[str, Any] = {"sets": 0, "elements": 0, "hidden": 0,
                                      "kept": [], "readable": True, "failed": 0}
        records: list[tuple[Any, int]] = []
        if not include_construction:
            selection = getattr(self.conn, "hso", None)
            records, scope_info = _hide_construct_geometry(part, selection)
        exported: Any = None
        try:
            exported = self._mesh_export(part, None, grab)
        finally:
            if records:
                restored = _restore_visibility(records,
                                               getattr(self.conn, "hso", None))
                scope_info["restored"] = restored
                try:
                    self.conn.refresh_display()
                except Exception:  # noqa: BLE001 - the numbers are already in hand
                    pass
        stats = captured.get("stats")
        if stats is None:
            raise CodedError(
                "no STL was produced, so the mesh cannot be inspected; the part "
                "has to be measurable the same way catia_get_bounding_box "
                "measures it (open it as its own document if it is a component "
                "of an assembly)",
                code="MESH_NOT_PRODUCED",
                stage="execute",
                modified=False,
                next_actions=[
                    "Call catia_get_bounding_box first: if it fails the same way, "
                    "the part has nothing tessellatable; if it succeeds, run "
                    "catia_check_surface again with the document opened on its own",
                ],
            )
        fold = stats["fold_deg"]
        median = fold["median"]
        shown, sets_total = self._visible_hybrid_sets(part)
        if not sets_total:
            scope = "the solid (this part has no geometrical sets)"
        elif not include_construction and not scope_info.get("elements"):
            # The sets are there and NOTHING inside them could be read: say that,
            # rather than print a solid-only sentence over a mesh that still holds
            # construction geometry.
            scope = (
                f"the solid plus whatever is visible - {sets_total} geometrical "
                f"set(s) exist but no element inside them could be hidden "
                f"({scope_info.get('failed', 0)} visibility call(s) failed), so "
                "these figures may include construction geometry; pass "
                "include_construction=true to say so explicitly, or hide the set "
                "by hand with catia_set_visibility")
        elif not include_construction:
            kept = scope_info.get("kept") or []
            kept_note = (
                " The element(s) carrying the solid stayed visible: "
                + ", ".join(f"'{name}'" for name in kept[:4])
                + (f" and {len(kept) - 4} more" if len(kept) > 4 else "")
                if kept else
                " No element inside them carries a solid, so what was measured is "
                "the body.")
            scope = (
                f"the solid only - {scope_info.get('hidden', 0)} element(s) in "
                f"{sets_total} geometrical set(s) were hidden for this "
                f"measurement and {scope_info.get('restored', 0)} of "
                f"{scope_info.get('elements', 0)} visibility flag(s) were put back "
                f"afterwards.{kept_note}")
            if not scope_info.get("readable", True):
                scope += (
                    " Some elements could not be read, so a few construction "
                    "elements may still be in this mesh - pass "
                    "include_construction=true to measure exactly what is on "
                    "screen instead.")
        elif shown is None:
            scope = (f"the solid plus whatever is visible in {sets_total} "
                     f"geometrical set(s) - their visibility could not be read")
        elif shown == 0:
            scope = (f"the solid only ({sets_total} geometrical set(s), all hidden)"
                     if sets_total > 1 else
                     "the solid only (1 geometrical set, hidden)")
        else:
            scope = (f"the solid plus the visible elements of {shown} of "
                     f"{sets_total} geometrical set(s) - include_construction is "
                     f"on, so this is what is on screen, not what the solid is")
        # The copy route re-reads the SAVED file, so the flags set above never
        # reach it. Saying nothing here would let a scope line claim a solid-only
        # mesh that was actually the file's own visibility.
        copy_note = ""
        try:
            copy_note = str(exported[4] or "") if exported else ""
        except Exception:  # noqa: BLE001 - no export record to read
            copy_note = ""
        report: dict[str, Any] = {
            "document": str(getattr(part.Parent, "Name", "<part>")),
            "curvature": captured.get("curvature"),
            "method": ("STL mesh: the angle between the two triangle normals "
                       "across every interior edge. This is what a zebra check "
                       "asks, answered as a number - CATIA V5 exposes no zebra, "
                       "curvature-comb or environment-mapping object to "
                       "automation (measured on B30 2026-11-03)."),
            **stats,
            "scope": scope,
            **({"scope_note": copy_note} if copy_note else {}),
            "geometrical_sets": sets_total,
            "how_to_read": (
                ("" if bounds is None else
                 f"these figures cover the region only, and the curvature block "
                 f"honours the same region ({stats['region_note']}); ")
                + f"median {median} deg is the mesh's own chording of curved faces, "
                f"not a defect; the question is whether any edge sits far above "
                f"it. {stats['creases']} edge(s) are at or above the "
                f"{crease_deg:g} deg threshold. A G0 fold between two joined "
                f"surfaces reads 90 or more when the surfaces meet at a right "
                f"angle and stays put however the join is healed: measured "
                f"2026-11-03, AddNewHealing with Continuity 0, 1 and 2 left a "
                f"90 deg fold at exactly 90 deg, with the same triangle count. "
                f"ON A THIN-WALLED SOLID, read fold_deg_by_side before believing a "
                f"large max: the two skins are separate features and a difference "
                f"between them is about the geometry, not about thickness - a 0.3 mm "
                f"tube and a 0.3 mm shell around an R3 fillet both read IDENTICAL "
                f"statistics on their two skins (22.50 / 22.50 and 13.38 / 13.38, "
                f"max 29.89 on both, measured on B30 2026-11-04). A skin reading "
                f"several times the other is a sliver along a seam: those edges are "
                f"cross_wall and seam_hint names them. Check each worst_creases "
                f"entry's r, z and side - if two creases share an r and their z "
                f"differ by the wall thickness, that pair is the two skins of one "
                f"feature, not two defects."
            ),
        }
        if stats["boundary_edges"]:
            report["boundary_note"] = (
                f"{stats['boundary_edges']} edge(s) belong to one triangle only: "
                "either the open border of a surface (normal for a patch that is "
                "not closed into a solid) or a genuine gap between two elements "
                "that were never joined.")
        if stats["non_manifold_edges"]:
            report["non_manifold_note"] = (
                f"{stats['non_manifold_edges']} edge(s) are shared by more than "
                "two triangles, which in an exported mesh usually means two "
                "overlapping pieces of geometry rather than a modelling fault. "
                "excluded.ambiguous_edges below counts the same rule but only "
                "inside 'region', so it can be smaller than this number.")
        if stats["triangles"] >= cap:
            report["warnings"] = [
                f"the mesh was larger than the {cap} triangle cap and only the "
                f"first {cap} were read, so these figures describe part of the "
                f"model; raise 'cap' to inspect all of it"]
        # A three-digit non-manifold count on a finished solid reads as "my model
        # is broken", while it is usually the auxiliary GSD geometry lying on top
        # of the solid - which the export includes whenever the set is VISIBLE
        # (2026-11-10 report: 1373 non-manifold and 5 boundary edges with the set
        # visible, 0 and 0 with it hidden, triangles 4611 -> 1930, same solid).
        # The explanation existed in non_manifold_note, i.e. after the number
        # that caused the alarm; it goes first now, with the one call that
        # settles it.
        if stats["non_manifold_edges"] and include_construction and shown:
            report = {
                "headline": (
                    f"{stats['non_manifold_edges']} non-manifold edge(s) - and "
                    f"include_construction is on, so this mesh includes the "
                    f"VISIBLE geometry of {shown} of {sets_total} geometrical "
                    "set(s). Drop it (the default in 0.3.99 onwards) and the "
                    "measurement is the solid alone. Reported 2026-11-10 on a "
                    "5-sector part: 1373 non-manifold and 5 boundary edges with "
                    "the set visible, 0 and 0 with it hidden, same solid "
                    "(triangles 4611 -> 1930)."),
                **report}
        if brief:
            # The whole report is ~4k tokens, and a run_plan that self-checks
            # after every step pays that per step (2026-11-10 report, §5.3). The
            # brief form keeps the numbers a caller branches on and drops the
            # prose that explains how to read them.
            keeps = ("document", "scope", "triangles", "boundary_edges",
                     "non_manifold_edges", "vertices", "fold_deg", "creases",
                     "curvature", "warnings", "headline")
            short = {key: report[key] for key in keeps if key in report}
            short["brief"] = ("numbers only - drop brief to get how_to_read, "
                              "side_rule and the labelled vertex sample")
            return self._envelope_json("catia_check_surface", short, modified=False)
        return self._envelope_json("catia_check_surface", report, modified=False)

    def _shape_audit(self, bins: int = 72, fold: int | None = None,
                     document: str | None = None, top: int = 6) -> str:
        """Is this the SHAPE that was asked for? r(theta), peaks, N-fold symmetry.

        The gap the 2026-11-10 report described: a build can succeed at every step
        and still be the wrong shape, and "volume is reasonable, one closed solid,
        the thick surface worked" cannot see it. The tutorial it came from
        describes eight earlier versions that were all of those things and all a
        smooth shallow bowl.

        The numbers are mesh samples, so read them as agreed precision: radius is
        a LOWER bound (chording) and a feature narrower than one bin is smeared
        across it.
        """
        bins = int(bins)
        if not 8 <= bins <= 720:
            raise ArgumentRejected(
                f"bins must be between 8 and 720, not {bins}: below 8 a 5-lug "
                "shape cannot be told from a 4-lug one, and above 720 the mesh has "
                "fewer vertices per bin than the chording error.",
                code="BAD_ARGUMENT", stage="validate")
        if fold is not None:
            fold = int(fold)
            if fold < 2:
                raise ArgumentRejected(
                    f"fold must be at least 2, not {fold}.",
                    code="BAD_ARGUMENT", stage="validate")
            if bins % fold:
                # An angular check needs the repeat to land on a bin boundary.
                bins = (bins // fold) * fold
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        if document:
            doc = self._resolve_open_document(document)
            try:
                part = self.conn.part_of(doc)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"'{document}' is not a Part document ({exc}); the profile is "
                    "read from one part's mesh."
                ) from exc
        captured: dict[str, Any] = {}

        def grab(path: str) -> None:
            captured["profile"] = _shape_profile(path, bins, 2000000, top)

        records, info = _hide_construct_geometry(part,
                                                 getattr(self.conn, "hso", None))
        try:
            self._mesh_export(part, None, grab)
        finally:
            if records:
                _restore_visibility(records, getattr(self.conn, "hso", None))
                try:
                    self.conn.refresh_display()
                except Exception:  # noqa: BLE001
                    pass
        profile = captured.get("profile")
        if profile is None:
            raise CodedError(
                "no STL was produced, so there is no profile to read; the part has "
                "to be measurable the way catia_get_bounding_box measures it, and "
                "it must have a solid in it",
                code="MESH_NOT_PRODUCED", stage="execute", modified=False,
                next_actions=["catia_list_bodies shows whether the part has a "
                              "solid at all"])
        profile.pop("_profile", None)
        by_bin = profile.pop("_r_by_bin")
        kept = info.get("kept") or []
        report: dict[str, Any] = {
            "document": str(getattr(part.Parent, "Name", "<part>")),
            **profile,
            "scope": (
                f"the solid only: {info.get('hidden', 0)} construction element(s) "
                f"in {info.get('sets', 0)} geometrical set(s) were hidden for the "
                f"measurement and the flags restored"
                + (f"; {', '.join(repr(k) for k in kept[:3])} stayed visible because "
                   f"it carries the solid" if kept else "")),
            "how_to_read": (
                "circumference.amplitude_mm is the whole point: it is how much the "
                "outer radius varies going round the part. A shape that is supposed "
                "to have N repeats shows N peaks and an amplitude of the size the "
                "design says; a smooth bowl shows a handful of millimetres at most, "
                "however correct its volume looks. peak_angles_deg says WHERE, so a "
                "shape that is right but rotated is visible too. mesh_properties is "
                "computed here from the same triangles, so it cross-checks "
                "catia_get_inertia instead of repeating it - a volume that disagrees "
                "by more than the chording error means one of the two measured "
                "something else."),
        }
        if fold:
            repeat = bins // fold
            worst = (0.0, None)
            deviations: list[float] = []
            for i in range(repeat):
                for k in range(1, fold):
                    a = by_bin[i]
                    b = by_bin[(i + k * repeat) % bins]
                    if a is None or b is None:
                        continue
                    delta = abs(a - b)
                    deviations.append(delta)
                    if delta > worst[0]:
                        worst = (delta, round((i + 0.5) * (360.0 / bins), 2))
            if deviations:
                mean = sum(deviations) / len(deviations)
                report["fold_check"] = {
                    "fold": fold,
                    "max_deviation_mm": round(worst[0], 4),
                    "mean_deviation_mm": round(mean, 4),
                    # No angle when every repeat matches: "worst_at: null" beside
                    # a deviation of 0.0000 mm reads as "unknown", which is the
                    # opposite of what it measured (0.3.99 audit).
                    **({"worst_at_theta_deg": worst[1]} if worst[1] is not None
                       else {}),
                    "verdict": (
                        "the repeats agree" if worst[0] <= max(
                            0.02 * report["circumference"]["amplitude_mm"], 0.05)
                        else "the repeats do NOT agree - compare the peaks the "
                             "shape should have with peak_angles_deg"),
                }
        return self._envelope_json(
            "catia_shape_audit",
            report,
            message=f"Shape audit complete for '{report.get('document', '?')}' (bins={bins}).",
            modified=False,
        )

