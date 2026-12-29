"""Chamfer and variable-radius edge fillet mixin for Part Design."""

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


def _canonicalize_edge_endpoints(
    c_start: list[float], c_end: list[float]
) -> tuple[list[float], list[float], bool]:
    """Order non-closed edge endpoints lexicographically (x, y, z) ascending (tol 1e-6 mm = 1e-9 m)."""
    k_start = (round(float(c_start[0]), 6), round(float(c_start[1]), 6), round(float(c_start[2]), 6))
    k_end = (round(float(c_end[0]), 6), round(float(c_end[1]), 6), round(float(c_end[2]), 6))
    if k_start > k_end:
        return list(c_end), list(c_start), True
    return list(c_start), list(c_end), False


class PartDesignChamferVarFilletMixin:
    def _chamfer(self, args: dict[str, Any]) -> str:
        # 0.3.156: a two-distance bevel. AddNewChamfer's 3rd argument selects
        # catLengthLength (0) or catLengthAngle (1), and in mode 0 the 6th
        # argument IS the second length. Measured on B30 2026-11-21: on a 100 mm
        # cube, mode 0 with 25 and 20 removes exactly 25*20/2*100 = 25 000 mm3,
        # against 11 374 mm3 for mode 1 at 25 mm / 20 deg. So the capability was
        # always there and only the parameter was missing - the 2026-11-21 report
        # (P0-1) had to cut two triangle sketches instead.
        length2 = args.get("length2")
        if length2 is not None:
            length2 = float(length2)
            if length2 <= 0:
                raise ArgumentRejected(
                    f"length2 must be a positive distance in mm - got {length2:g}. "
                    "Nothing was created.")
        if args.get("swap_distances"):
            # Which adjacent face takes `length` and which takes `length2` is
            # decided by CATIA from the edge's own direction, and this build does
            # NOT expose either length for read-back (measured 2026-11-22:
            # Chamfer.Length and Chamfer.SecondLength both raise 'Item.Length'),
            # so the first attempt can land the wrong way round and the caller
            # cannot tell from the reply. Swapping the two arguments is the whole
            # repair - said here instead of leaving the caller to delete the
            # feature, re-read the docs and rebuild by hand (2026-11-22 report,
            # P1-21). Refused rather than ignored when there is nothing to swap.
            if length2 is None:
                raise ArgumentRejected(
                    "swap_distances=true needs length2: a length/angle bevel has "
                    "no second distance to swap. Send length2 as well, or drop "
                    "this flag. Nothing was created.")
            args = dict(args)
            args["length"], length2 = length2, float(args["length"])
            length2 = float(length2)
        anchors, tol = self._anchor_args(args)
        if anchors:
            specs = []
            names = args.get("edge_names") or []
            if isinstance(names, str):
                names = [names]
            specs.extend(names)
            if args.get("edge_name"):
                specs.append(args["edge_name"])
            # Only passed when it is set: the default call keeps the shape every
            # test double already has (the same rule the measurement code uses).
            extra = {"length2": length2} if length2 else {}
            res = self._edges_by_anchor(
                float(args["length"]), specs, anchors, tol,
                self._propagation(args, kind="chamfer"),
                kind="chamfer", angle=float(args.get("angle", 45)),
                on_miss=str(args.get("on_anchor_miss") or "fail"),
                allow_overcut=bool(args.get("allow_overcut")),
                resolve_only=bool(args.get("resolve_only")), **extra)
            return self._wrap_ok(
                "catia_chamfer",
                res,
                data={
                    "length": float(args["length"]),
                    "angle": float(args.get("angle", 45)),
                    "resolve_only": bool(args.get("resolve_only")),
                },
                modified=not bool(args.get("resolve_only")),
            )
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        names = args.get("edge_names") or []
        if isinstance(names, str):
            names = [names]
        if len(names) > 1 or (names and not args.get("edge_name")):
            res = (self._chamfer_many(args["length"], args.get("angle", 45),
                                      list(names), length2=length2)
                   if length2 else
                   self._chamfer_many(args["length"], args.get("angle", 45),
                                      list(names)))
            return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)
        if args.get("edge_name") is None:
            res = (self._chamfer_all_edges(
                       args["length"], args.get("angle", 45),
                       self._edge_budget(args), length2=length2)
                   if length2 else
                   self._chamfer_all_edges(
                       args["length"], args.get("angle", 45),
                       self._edge_budget(args)))
            return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)
        res = (self._chamfer_one(args["length"], args.get("angle", 45),
                                 args.get("edge_name"), length2=length2)
               if length2 else
               self._chamfer_one(args["length"], args.get("angle", 45),
                                 args.get("edge_name")))
        return self._wrap_ok("catia_chamfer", res, data={"length": args["length"], "angle": args.get("angle", 45)}, modified=True)

    def _chamfer_all_edges(self, length: float, angle: float,
                           limit: int, length2: float | None = None) -> str:
        """Chamfer every edge of the body by enumerating them.

        The same dead end as the fillet, measured separately on B30 2026-11-12
        because AddNewChamfer is a different method with a different signature
        (six arguments, mode 1 = length+angle): a Reference to the last feature,
        and a Reference to the whole body, both fail AT CONSTRUCTION with
        "方法 AddNewChamfer 失败" - on a 2-edge cylinder and on a 12-edge
        rectangle, while the volume backs it up by not moving at all. So the
        edges are enumerated and handed to the batch path.
        """
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)

        table = self._edge_table(body)
        if not table:
            raise PreconditionRejected(
                "The active body has no edges to chamfer yet. Build the solid "
                "first - a sketch alone has no edges to bevel.")
        total = len(table)
        specs = [{"index": entry["index"],
                  "faces": list(entry["bounded_by"]),
                  "length_mm": entry["length"]}
                 for entry in table]
        sequential = total <= limit
        lengths = sorted(entry["length"] for entry in table
                         if entry["length"] is not None)
        too_short = [value for value in lengths if value < 2 * length]

        head = (f"All {total} edge(s) of '{body.Name}' were OFFERED: the edges "
                f"are enumerated and handed to ONE chamfer feature (what the "
                f"CATIA UI does with a multi-edge selection), because a "
                f"whole-feature chamfer call on a feature/body reference does "
                f"not build on B30 (measured: both fail at construction on a "
                f"2-edge cylinder and a 12-edge rectangle). How many TOOK is in "
                f"the next sentence. ")
        if lengths and too_short:
            # 2*L is where two bevels of this size meet at a shared corner, so
            # the count is a warning about corners, not a proof about any one
            # edge: the arithmetic is the same as the fillet's, which measured
            # 101 of 381 at a radius where every edge was long enough.
            head += (f"{len(too_short)} of {total} edge(s) "
                     f"({len(too_short) / total * 100:.1f} %) are shorter than "
                     f"2*L = {2 * length:g} mm, so a bevel this size meets its "
                     "neighbour at the shared corner - expect those to be "
                     "refused. Shortest edge "
                     f"{lengths[0]:.4f} mm, longest {lengths[-1]:.4f} mm. ")
        if not sequential:
            head += (
                f"More than max_edges={limit}, so ONE batch attempt was made and "
                "the edges were NOT retried one at a time. That attempt is not "
                "free: on a 381-edge part the same batch took 186 s and produced "
                "0 fillets (measured 2026-11-12), and a retry is a separate "
                "rebuild plus a separate feature. ")
            head += ("NEXT: choose the edges yourself and send a bounded batch - "
                     "catia_list_edges shows length and bounding faces.")
        # Same order as the fillet: the arithmetic first, the call last, so a
        # refusal still carries the paragraph that explains the rejected edges.
        started = time.perf_counter()
        try:
            reply = (self._chamfer_many(length, angle, specs,
                                        sequential_retry=sequential, strict=True,
                                        length2=length2)
                     if length2 else
                     self._chamfer_many(length, angle, specs,
                                        sequential_retry=sequential, strict=True))
        except CodedError as refusal:
            enriched = self._as_enumerated(refusal, total, "chamfer")
            enriched.args = (head + str(enriched),)
            raise enriched from refusal
        elapsed = time.perf_counter() - started
        return head + reply + f" Took {elapsed:.1f} s."

    def _chamfer_readback(self, feature: Any, length: float,
                          length2: float | None, angle: float,
                          before_mm3: float | None, after_mm3: float | None,
                          scopes: list[str]) -> str:
        """What the FEATURE says, next to what was asked for (report P1-21).

        The 2026-11-22 report built a 25/20 bevel, saw the right volume, and
        still could not answer "is 25 on the face I meant?" from the reply - the
        tool's own description tells the caller to "do one and look at the
        result", so the reply is where that look belongs.

        What this build can and cannot answer, measured on B30 2026-11-22 on a
        two-distance bevel of a 100 mm cube edge:

        * ``Chamfer.Mode`` reads back (0 = catLengthLength for a two-distance
          bevel, 1 = catLengthAngle) - and stays 0 after ``part.Update()``.
        * ``Chamfer.Length`` and ``Chamfer.SecondLength`` do NOT read back:
          both answer ``Item.Length`` / ``Item.SecondLength``, through the
          typed dispatcher AND through a dynamic one. So the two numbers in
          this sentence are what was SENT, and it says so instead of printing
          them as if they had been confirmed.
        * ``Chamfer.Angle`` reads 45 in mode 0 as well - the default, not a
          bevel angle - so quoting it there would be a reading of something
          that does not apply.

        The removed volume is the physical confirmation: an a x b bevel over L
        mm of edge removes L*a*b/2, which is how the 2026-11-21 report and this
        one both checked the same feature (25 000 mm3 for 25/20 on 100 mm
        against 11 374 for 25 mm at 20 deg).
        """
        try:
            mode = int(feature.Mode)
        except Exception:  # noqa: BLE001 - a removed feature answers nothing
            return ""
        mode_words = {0: "catLengthLength (two distances)",
                      1: "catLengthAngle (length + angle)"}.get(mode, "unknown")
        size = (f"{length:g} x {length2:g} mm" if length2
                else f"{length:g} mm at {angle:g} deg")
        read: list[str] = []
        for name in ("Length", "SecondLength"):
            try:
                value = getattr(feature, name)
                read.append(f"{name}={float(value.Value):g}")
            except Exception:  # noqa: BLE001 - measured absent on this build
                read.append(f"{name}=unreadable")
        lengths_note = (
            "; the feature reads back " + ", ".join(read) + "."
            if all("unreadable" not in item for item in read) else
            f"; the LENGTHS are not readable on this build (measured 2026-11-22: "
            f"Chamfer.Length and .SecondLength both raise 'Item.Length'), so "
            f"{size} are the values that were SENT, not a re-read.")
        text = (f" Read back from '{getattr(feature, 'Name', 'the feature')}': "
                f"Mode={mode} ({mode_words})" + lengths_note)

        removed = None
        if before_mm3 is not None and after_mm3 is not None:
            removed = before_mm3 - after_mm3
        if removed is not None:
            text += f" Removed {removed:.1f} mm3."
            ideal = self._chamfer_ideal(length, length2, angle, scopes)
            if ideal:
                text += (f" An ideal {size} bevel over the {sum(ideal[1]):.1f} mm "
                         f"of edge named here removes {ideal[0]:.1f} mm3; a "
                         "difference means part of the edge was already consumed "
                         "(a neighbouring bevel, a fillet, a corner radius).")
        if length2:
            text += (" Which adjacent face takes which distance follows the edge's "
                     "own direction and cannot be read back here; if the bevel is "
                     "on the wrong side, catia_delete_feature it and repeat with "
                     "swap_distances=true.")
        return text

    @staticmethod
    def _chamfer_ideal(length: float, length2: float | None, angle: float,
                       scopes: list[str]) -> tuple[float, list[float]] | None:
        """Ideal removed volume and the edge lengths it was computed over.

        The scope labels this module builds carry the edge length as
        ``L100.0000`` (see ``_resolve_edge_specs``), which is where the numbers
        come from. When a label does not carry one, the arithmetic is skipped
        rather than guessed - a wrong "expected" value would read as a defect
        in CATIA.
        """
        lengths: list[float] = []
        for scope in scopes:
            match = re.search(r"\bL([0-9.]+)", scope)
            if match is None:
                return None
            try:
                lengths.append(float(match.group(1)))
            except ValueError:
                return None
        if not lengths:
            return None
        total = sum(lengths)
        if length2:
            return (total * length * length2 / 2.0, lengths)
        return (total * length * length * math.tan(math.radians(angle)) / 2.0,
                lengths)

    def _chamfer_many(self, length: float, angle: float, specs: list[Any],
                      sequential_retry: bool = True,
                      strict: bool = True,
                      length2: float | None = None) -> str:
        """Same batching rule as ``_fillet_many``: resolve all, build all, rebuild once."""
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        lengths: list[float | None] = []
        names, refs = self._resolve_edge_specs(body, specs, lengths_out=lengths)

        # mode 0 = catLengthLength, 6th argument = second length (see _chamfer).
        mode, sixth = (0, length2) if length2 else (1, angle)
        created: list[Any] = []

        def add(ref: Any) -> Any:
            feature = sf.AddNewChamfer(
                ref,
                1,       # catTangencyChamferPropagation
                mode,    # 0 = length/length, 1 = length/angle
                0,       # catNoReverseChamfer orientation
                length,
                sixth,   # second length in mode 0, degrees in mode 1
            )
            # Kept for the read-back below: Mode is readable on this build even
            # though the two lengths are not (measured 2026-11-22).
            created.append(feature)
            return feature

        # ONE FEATURE FOR EVERY EDGE (2026-12-17 report, issue 3). The same
        # shape the fillet has had since 0.3.170: Chamfer.AddElementToChamfer
        # appends edges to a feature, which is what selecting several edges in
        # the CATIA UI does. Measured on B30 2026-12-17: a 12-edge box with
        # `catia_chamfer(length=0.25)` answered 4/12 done after the one-at-a-time
        # retry (shared-corner chamfers refuse as separate features); the same
        # 12 edges in ONE feature - seed AddNewChamfer(edge1), AddElementToChamfer
        # for the other 11, one update - built, and removed 6.1667 mm3 against
        # 6.25 mm3 of analytic estimate. The 2026-12-17 report's P06 (wedge key,
        # 13 edges, 0.25 chamfer, 3/13 done) is the same shape.
        batch_skipped: list[int] = []

        def build_chamfer_all(one_refs: list[Any]) -> Any:
            feature = None
            seed = 0
            seed_error: Exception | None = None
            for index, ref in enumerate(one_refs):
                try:
                    feature = sf.AddNewChamfer(
                        ref, 1, mode, 0, length, sixth)
                except Exception as error:      # noqa: BLE001 - next seed
                    seed_error = error
                    batch_skipped.append(index)
                    continue
                seed = index
                break
            if feature is None:
                raise seed_error or RuntimeError(
                    "not one of the selected edges could start a chamfer")
            for index in range(seed + 1, len(one_refs)):
                try:
                    feature.AddElementToChamfer(one_refs[index])
                except Exception:               # noqa: BLE001 - refused by chain
                    batch_skipped.append(index)
            return feature

        before_volume = self._mass_probe(part, body)[0]
        # A bevel has the same failure mode as a fillet - the call says it built
        # and the body says otherwise - so it is measured the same way. Mode 1
        # (length + angle) has no closed-form estimate here, so those pass None
        # and the reply says the ratio is unknown instead of inventing one.
        estimates = ([self._bevel_removal_mm3(length, length2, value)
                      for value in lengths] if length2 else
                     [None for _ in lengths])
        try:
            reply = self._apply_fillets(
                length, names, refs, add, part=part,
                label="Chamfer",
                resolve=lambda: self._resolve_edge_specs(body, specs),
                sequential_retry=sequential_retry,
                strict=strict, body=body,
                estimates=estimates,
                build_all=build_chamfer_all if len(refs) > 1 else None,
                batch_skipped=batch_skipped,
                join_call="AddElementToChamfer")
        except CodedError as refusal:
            # A PARTIAL BEVEL STILL OWES THE READ-BACK. Since 0.3.161 the
            # all-edges path raises when some edges refuse instead of returning
            # that as prose, and the sentence this feature can add - what Mode
            # says and how much material actually went - is exactly what a
            # caller needs then. It is appended rather than lost.
            if created:
                after = self._mass_probe(part, body)[0]
                try:
                    refusal.args = (str(refusal) + self._chamfer_readback(
                        created[0], length, length2, angle,
                        before_volume, after, names),)
                except Exception:  # noqa: BLE001 - the refusal stands without it
                    pass
            raise
        finally:
            self._clear_selection()
            self.conn.refresh_display()
        # A feature that was rolled back answers nothing, and the helper returns
        # "" for it - so a failed batch gains no sentence about a bevel that is
        # not in the tree.
        after_volume = self._mass_probe(part, body)[0] if created else None
        if created:
            reply += self._chamfer_readback(created[0], length, length2, angle,
                                            before_volume, after_volume, names)
        return reply

    def _remove_created(self, features: list[Any]) -> None:
        """Delete features that were created but left the body unbuildable."""
        sel = self.conn.hso
        for feature in features:
            try:
                sel.Clear()
                sel.Add(feature)
                sel.Delete()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        try:
            sel.Clear()
        except Exception:
            pass

    def _chamfer_one(self, length: float, angle: float, edge_name: Any,
                     length2: float | None = None) -> str:
        if not edge_name:
            # Same dead end as the fillet: the whole-feature Reference never
            # built (see _chamfer_all_edges). Checked before touching CATIA.
            raise ArgumentRejected(
                "catia_chamfer needs edge_name, edge_names or edge_anchors. To "
                "bevel every edge of the body, omit all three and the tool "
                "enumerates them itself.")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory

        labels, refs = self._resolve_edge_specs(body, [edge_name])
        target, scope = refs[0], labels[0]

        # AddNewChamfer(iObjectToChamfer, iPropagation, iMode, iOrientation,
        #               iLength1, iLength2OrAngle) - 6 parameters.
        # iMode matters: 0 is catLengthLength, so the 6th argument is read as a
        # second length. Passing 45 there asked CATIA for a 2 x 45 mm bevel,
        # which can never build - every chamfer failed at UpdateObject until
        # this was measured (2026-10-23). Mode 1 is catLengthAngle, and that is
        # the default; length2 selects mode 0 (measured 2026-11-21).
        mode, sixth = (0, length2) if length2 else (1, angle)
        before_volume = self._mass_probe(part, body)[0]
        chamfer = sf.AddNewChamfer(
            target,
            1,       # catTangencyChamferPropagation
            mode,    # 0 = length/length, 1 = length/angle
            0,       # catNoReverseChamfer orientation
            length,
            sixth,   # second length in mode 0, degrees in mode 1
        )

        update_error = self._try_update(part, chamfer)
        self.conn.refresh_display()
        self._clear_selection()
        if update_error is not None:
            gone = self._remove_feature(part, chamfer, body)
            size = (f"{length:g} x {length2:g} mm (two distances)"
                    if length2 else f"{length} mm at {angle} deg")
            raise CodedError(
                "CATIA rejected the chamfer"
                + (" and it was removed from the tree" if gone else
                   " (the dead feature could NOT be deleted - close the document "
                   "without saving)")
                + f". {size} on {scope}. A chamfer longer "
                "than the adjacent face, or an edge shared with an existing "
                f"fillet, cannot build. Original error: {update_error}"
            , code="FEATURE_REJECTED", stage="execute") from update_error
        size = (f"{length:g} x {length2:g} mm (two distances)"
                if length2 else f"{length} mm at {angle} deg")
        after_volume = self._mass_probe(part, body)[0]
        return (f"Chamfer created: {size} on {scope}. Feature: '{chamfer.Name}'"
                + self._chamfer_readback(chamfer, length, length2, angle,
                                         before_volume, after_volume, [scope]))

    def _var_fillet(self, args: dict[str, Any]) -> str:
        """Create a variable-radius edge fillet via AddNewEdgeFilletWithVaryingRadius."""
        raw_anchors = args.get("edge_anchors")
        if not isinstance(raw_anchors, list) or not raw_anchors:
            raise ArgumentRejected(
                "catia_var_fillet requires a non-empty 'edge_anchors' list of [x, y, z] coordinates (mm).",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        anchors: list[list[float]] = []
        for idx, pt in enumerate(raw_anchors):
            if not isinstance(pt, (list, tuple)) or len(pt) != 3:
                raise ArgumentRejected(
                    f"edge_anchors[{idx}] must be [x, y, z] in mm; got {pt!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            try:
                anchors.append([float(pt[0]), float(pt[1]), float(pt[2])])
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    f"edge_anchors[{idx}] contains non-numeric value: {pt!r}.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                ) from exc

        has_cps = args.get("control_points") is not None
        has_start = args.get("start_radius") is not None
        has_end = args.get("end_radius") is not None
        if has_cps and (has_start or has_end):
            raise ArgumentRejected(
                "Provide either 'control_points' OR ('start_radius' and 'end_radius'), not both.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if not has_cps and not (has_start and has_end):
            raise ArgumentRejected(
                "Provide 'control_points' (at least 2 entries) OR both 'start_radius' and 'end_radius'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        control_points: list[dict[str, Any]] = []
        if has_cps:
            raw_cps = args["control_points"]
            if not isinstance(raw_cps, list) or len(raw_cps) < 2:
                raise ArgumentRejected(
                    "'control_points' must contain at least 2 entries.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            for idx, cp in enumerate(raw_cps):
                if not isinstance(cp, dict) or cp.get("radius") is None:
                    raise ArgumentRejected(
                        f"control_points[{idx}] must be an object with positive 'radius'.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                try:
                    r_val = float(cp["radius"])
                except (TypeError, ValueError) as exc:
                    raise ArgumentRejected(
                        f"control_points[{idx}].radius must be numeric.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    ) from exc
                if not (math.isfinite(r_val) and r_val > 0.0):
                    raise ArgumentRejected(
                        f"control_points[{idx}].radius must be > 0 mm; got {r_val}.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                has_ratio = cp.get("ratio") is not None
                has_pt = cp.get("point") is not None
                if has_ratio == has_pt:
                    raise ArgumentRejected(
                        f"control_points[{idx}] must specify exactly one of 'ratio' or 'point'.",
                        code="BAD_ARGUMENT",
                        stage="validate",
                    )
                entry: dict[str, Any] = {"radius": r_val}
                if has_ratio:
                    try:
                        ratio = float(cp["ratio"])
                    except (TypeError, ValueError) as exc:
                        raise ArgumentRejected(
                            f"control_points[{idx}].ratio must be numeric.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        ) from exc
                    if not (math.isfinite(ratio) and 0.0 <= ratio <= 1.0):
                        raise ArgumentRejected(
                            f"control_points[{idx}].ratio must be within [0, 1]; got {ratio}.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        )
                    entry["ratio"] = ratio
                else:
                    p = cp["point"]
                    if not isinstance(p, (list, tuple)) or len(p) != 3:
                        raise ArgumentRejected(
                            f"control_points[{idx}].point must be [x, y, z] in mm.",
                            code="BAD_ARGUMENT",
                            stage="validate",
                        )
                    entry["point"] = [float(p[0]), float(p[1]), float(p[2])]
                control_points.append(entry)
        else:
            try:
                r0 = float(args["start_radius"])
                r1 = float(args["end_radius"])
            except (TypeError, ValueError) as exc:
                raise ArgumentRejected(
                    "'start_radius' and 'end_radius' must be numeric values in mm.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                ) from exc
            if not (math.isfinite(r0) and r0 > 0.0 and math.isfinite(r1) and r1 > 0.0):
                raise ArgumentRejected(
                    "'start_radius' and 'end_radius' must both be > 0 mm.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                )
            control_points = [
                {"radius": r0, "ratio": 0.0},
                {"radius": r1, "ratio": 1.0},
            ]

        tol = float(args.get("anchor_tol", 1.0))
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self._prepare_body(part)
        sf = part.ShapeFactory
        app = self.conn.app
        spa = self._topo_measure(part)
        if spa is None:
            raise CodedError(
                "SPAWorkbench is not available; cannot resolve edge anchors for variable fillet.",
                code="UNSUPPORTED_CAPABILITY",
                stage="validate",
                modified=False,
            )

        labels, refs, _report, _missed = self._anchors_to_edges(body, anchors, tol)
        before_volume = self._mass_probe(part, body)[0]

        vb_helpers = (
            "Public Function vf_get_point(m)\n"
            "    Dim p(2)\n"
            "    m.GetPoint p\n"
            "    vf_get_point = p\n"
            "End Function\n"
            "Public Function vf_curve_pts(m)\n"
            "    Dim p(8)\n"
            "    m.GetPointsOnCurve p\n"
            "    vf_curve_pts = p\n"
            "End Function\n"
        )

        def _dist3(a: list[float], b: list[float]) -> float:
            return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)

        def _pt_of_ref(ref_obj: Any) -> list[float]:
            raw = app.SystemService.Evaluate(vb_helpers, 0, "vf_get_point", [spa.GetMeasurable(ref_obj)])
            return [float(raw[0]), float(raw[1]), float(raw[2])]

        # Read start/end coordinates of the primary edge curve (ratio=0 -> pts[0:3], ratio=1 -> pts[6:9])
        curve_raw = app.SystemService.Evaluate(vb_helpers, 0, "vf_curve_pts", [spa.GetMeasurable(refs[0])])
        c_start = [float(curve_raw[0]), float(curve_raw[1]), float(curve_raw[2])]
        c_end = [float(curve_raw[6]), float(curve_raw[7]), float(curve_raw[8])]
        canon_start, canon_end, native_reversed = _canonicalize_edge_endpoints(c_start, c_end)

        # Partition ratio-based endpoints vs interior points
        interior_cps: list[dict[str, Any]] = []
        r_init = control_points[0]["radius"]
        vf = sf.AddNewEdgeFilletWithVaryingRadius(refs[0], 1, 1, r_init)
        for extra_ref in refs[1:]:
            try:
                vf.AddObjectToFillet(extra_ref)
            except Exception as exc:  # noqa: BLE001
                self._remove_feature(part, vf, body)
                raise CodedError(
                    f"CATIA rejected additional edge for variable fillet: {exc}",
                    code="FEATURE_REJECTED",
                    stage="execute",
                ) from exc

        if args.get("name"):
            try:
                vf.Name = str(args["name"])
            except Exception:  # noqa: BLE001
                pass

        try:
            part.Update()
        except Exception as exc:  # noqa: BLE001
            self._remove_feature(part, vf, body)
            raise CodedError(
                f"CATIA rejected variable fillet during initial vertex population: {exc}",
                code="FEATURE_REJECTED",
                stage="execute",
            ) from exc

        # Match ImposedVertices against control points
        imposed = vf.ImposedVertices
        v_count = int(imposed.Count)
        v_entries: list[tuple[Any, list[float]]] = []
        for idx in range(1, v_count + 1):
            vref = imposed.Item(idx)
            v_entries.append((vref, _pt_of_ref(vref)))

        applied_radii: list[dict[str, Any]] = []
        all_ratio = all("ratio" in cp for cp in control_points)
        if all_ratio:
            ordered = sorted(control_points, key=lambda c: float(c["ratio"]))
            cp_start = ordered[0]
            cp_end = ordered[-1]
            interior_cps = ordered[1:-1]
            if v_entries:
                v_start_ref, v_start_pt = min(v_entries, key=lambda ve: _dist3(ve[1], canon_start))
                v_end_ref, v_end_pt = min(v_entries, key=lambda ve: _dist3(ve[1], canon_end))
                vf.ImposedVertexRadius(v_start_ref).Value = float(cp_start["radius"])
                applied_radii.append({"ratio": cp_start["ratio"], "radius_mm": cp_start["radius"], "point_mm": v_start_pt})
                if v_end_ref is not v_start_ref or _dist3(v_end_pt, v_start_pt) > 1e-6:
                    vf.ImposedVertexRadius(v_end_ref).Value = float(cp_end["radius"])
                    applied_radii.append({"ratio": cp_end["ratio"], "radius_mm": cp_end["radius"], "point_mm": v_end_pt})
        else:
            # Match each control point with 'point' to nearest imposed vertex; fall back to ratio endpoints.
            assigned: set[int] = set()
            for cp in control_points:
                target_pt = cp["point"] if "point" in cp else (canon_start if float(cp["ratio"]) <= 0.5 else canon_end)
                best_i = min(range(len(v_entries)), key=lambda i: _dist3(v_entries[i][1], target_pt))
                if best_i in assigned:
                    interior_cps.append(cp)
                    continue
                assigned.add(best_i)
                vref, vpt = v_entries[best_i]
                vf.ImposedVertexRadius(vref).Value = float(cp["radius"])
                applied_radii.append({"radius_mm": cp["radius"], "point_mm": vpt})

        if interior_cps:
            hsf = part.HybridShapeFactory
            hb = None
            try:
                hb = part.HybridBodies.Item("VarFillet_Controls")
            except Exception:  # noqa: BLE001
                hb = part.HybridBodies.Add()
                hb.Name = "VarFillet_Controls"
            for cp in interior_cps:
                try:
                    if "ratio" in cp:
                        native_ratio = (1.0 - float(cp["ratio"])) if native_reversed else float(cp["ratio"])
                        pt_feat = hsf.AddNewPointOnCurveFromPercent(refs[0], None, native_ratio, False)
                    else:
                        px, py, pz = cp["point"]
                        pt_feat = hsf.AddNewPointCoord(px, py, pz)
                    hb.AppendHybridShape(pt_feat)
                    part.UpdateObject(pt_feat)
                    pt_ref = part.CreateReferenceFromObject(pt_feat)
                    vf.AddImposedVertex(pt_ref, float(cp["radius"]))
                    applied_radii.append({"ratio": cp.get("ratio"), "radius_mm": cp["radius"]})
                except Exception as exc:  # noqa: BLE001
                    self._remove_feature(part, vf, body)
                    raise CodedError(
                        f"CATIA rejected interior variable-fillet control point {cp!r}: {exc}",
                        code="FEATURE_REJECTED",
                        stage="execute",
                    ) from exc

        update_error = self._try_update(part, vf)
        self.conn.refresh_display()
        self._clear_selection()
        if update_error is not None:
            gone = self._remove_feature(part, vf, body)
            raise CodedError(
                "CATIA rejected the variable fillet"
                + (" and it was removed from the tree." if gone else " (could not remove dead feature).")
                + f" Edges: {labels}. Original error: {update_error}",
                code="FEATURE_REJECTED",
                stage="execute",
            ) from update_error

        after_volume = self._mass_probe(part, body)[0]
        delta = (after_volume - before_volume) if (before_volume is not None and after_volume is not None) else None
        return success_result(
            "catia_var_fillet",
            f"Variable fillet created on {', '.join(labels)}. Feature: '{vf.Name}'",
            data={
                "feature": str(vf.Name),
                "edges": labels,
                "radii": applied_radii,
                "before_volume_mm3": before_volume,
                "after_volume_mm3": after_volume,
                "delta_volume_mm3": delta,
            },
            modified=True,
        )

