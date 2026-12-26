"""Assembly transform, alignment solver, batch placement, and pose table tools."""

from __future__ import annotations

import json
import math
import os
from typing import Any

from catia_mcp.colours import hex_of, is_default, read_rgb
from catia_mcp.connection import CATIAConnection
from catia_mcp.results import (
    ArgumentOutOfRange,
    ArgumentRejected,
    CodedError,
    ComponentNotFound,
    PreconditionRejected,
    operation_result,
    success_result,
)
from catia_mcp.tools.assembly.helpers import POSITION_SCRIPT, batch_positions, position_components


class AssemblyPlacementMixin:
    """Placement and pose methods for AssemblyTools."""

    _POSITION_SCRIPT = POSITION_SCRIPT

    def _position_components(self, position: Any) -> list[float]:
        return position_components(self.conn.app, position)

    @staticmethod
    def _rotation_components(rows: list[list[float]],
                             convention: str = "matrix") -> list[float]:
        """Flatten `rotation_rows` into CATIA's nine placement numbers.

        CATIA keeps the placement as the three basis vectors: the first three
        numbers are where local X points in global, then Y, then Z. Those vectors
        are the *columns* of A in ``P_asm = A · P_local + T``.

        Two ways of writing the same 3x3 are in circulation, so the caller says
        which one it means:

        ``convention="matrix"`` (default, unchanged since 0.3.0)
            ``rows`` is A read row-major, i.e. the maths form
            ``P_asm = A · P_local + T``.
        ``convention="basis"``
            ``rows[i]`` is where local axis i points in global — the form CATIA
            prints, and the form a spec table gives when it says
            ``P_asm = Rᵀ · P_local + T`` with R's rows being those axes. The nine
            numbers then go in verbatim and ``get → set`` round-trips.
        """
        if convention == "basis":
            return [float(value) for row in rows for value in row]
        return [float(rows[r][c]) for c in range(3) for r in range(3)]

    @staticmethod
    def _matrix_report(components9: list[float]) -> dict[str, Any]:
        """Describe nine placement values in both conventions."""
        i_vec, j_vec, k_vec = components9[0:3], components9[3:6], components9[6:9]
        # rows = A (P_asm = A · P_local + T), whose columns are the three axes.
        rows = [[components9[0], components9[3], components9[6]],
                [components9[1], components9[4], components9[7]],
                [components9[2], components9[5], components9[8]]]
        det = (
            rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
            - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
            + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0])
        )
        ortho = max(
            abs(sum(rows[a][b] * rows[c][b] for b in range(3)) - (1.0 if a == c else 0.0))
            for a in range(3)
            for c in range(3)
        )
        transposed = AssemblyPlacementMixin._transposed_reading_deg(components9)
        return {
            "basis_columns": {
                "local_x_maps_to": [round(v, 9) for v in i_vec],
                "local_y_maps_to": [round(v, 9) for v in j_vec],
                "local_z_maps_to": [round(v, 9) for v in k_vec],
            },
            "basis_rows": [[round(v, 9) for v in row] for row in (i_vec, j_vec, k_vec)],
            "rotation_rows": [[round(v, 9) for v in row] for row in rows],
            "matrix_a": [[round(v, 9) for v in row] for row in rows],
            "checks": {
                "det": round(det, 9),
                "right_handed": abs(det - 1.0) < 1e-6,
                "orthogonality_error": round(ortho, 12),
                "orthogonal": ortho < 1e-6,
            },
            # The 2026-11-19 report's P1: a transposed feed is invisible in the
            # reply, because every number in it is then self-consistent. It is
            # visible HERE - the angle between this placement and its transpose -
            # so a caller can check a 13-tuple before trusting a whole table. 0
            # deg means the placement is symmetric (180 deg rotations, mirrors)
            # and the convention cannot be verified from this instance at all.
            "if_read_transposed": {
                "differs_by_deg": round(transposed, 6),
                "verdict": (
                    "the two readings coincide for this instance, so it cannot "
                    "tell you which convention was used - check one that is not "
                    "symmetric"
                    if transposed < 1e-6 else
                    "a transposed feed would have put this instance this many "
                    "degrees away from the placement reported here"),
            },
        }

    _TRANSLATION_UNITS = {"mm": 1.0, "m": 1000.0, "cm": 10.0}

    def _from_transform_13(self, values: Any,
                           unit: str = "mm") -> tuple[list[float], list[float]]:
        """``(CATIA's nine placement numbers, translation_mm)`` from a 13-tuple.

        ``values[0:9]`` are the COLUMNS of the rotation, i.e. the images of the
        local x, y and z axes, in that order; ``values[9:12]`` is the translation
        in ``unit``; ``values[12]`` is the scale and must be 1.

        Those nine numbers go in VERBATIM: CATIA's own order is the same one -
        "where does local X point, then Y, then Z" - so a column-major 13-tuple
        needs a unit conversion and a scale check, not a transpose. Measured on
        B30 2026-11-19 (acceptance v0486, cell A): transposing here put the
        instance 180 deg out on a 90 deg turn, and the only reason it was noticed
        is that the reply reports where local X actually ended up.
        """
        if not isinstance(values, (list, tuple)) or len(values) != 13:
            raise ArgumentRejected(
                "transform_13 must hold exactly thirteen numbers: nine rotation "
                "entries in COLUMN order, three translation, one scale"
            )
        try:
            numbers = [float(v) for v in values]
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"transform_13 must hold numbers, got {values!r}"
            ) from None
        if unit not in self._TRANSLATION_UNITS:
            raise ArgumentRejected(
                f"translation_unit must be one of "
                f"{', '.join(sorted(self._TRANSLATION_UNITS))} - got {unit!r}"
            )
        scale = numbers[12]
        if abs(scale - 1.0) > 1e-9:
            raise ArgumentRejected(
                f"transform_13 carries scale {scale:g}; this tool places a rigid "
                "body, so the scale must be 1 (scale the geometry in the part, not "
                "the instance)"
            )
        factor = self._TRANSLATION_UNITS[unit]
        translation = [round(v * factor, 9) for v in numbers[9:12]]
        return [round(v, 12) for v in numbers[0:9]], translation

    @staticmethod
    def _transposed_reading_deg(components9: list[float]) -> float:
        """How far apart the two readings of these nine numbers are, in degrees.

        The difference between A and Aᵀ is the rotation A·A (A and Aᵀ are both
        rotations, and A⁻¹·Aᵀ = Aᵀ·Aᵀ = (A·A)ᵀ), so its trace gives the angle: a
        90 deg turn about Z comes out 180 deg, the identity 0 deg, and a 180 deg
        turn about Z 0 deg - because that one IS its own transpose, which is the
        case the reply has to call out rather than report as agreement.
        """
        a = [[components9[0], components9[3], components9[6]],
             [components9[1], components9[4], components9[7]],
             [components9[2], components9[5], components9[8]]]
        product = [[sum(a[i][k] * a[k][j] for k in range(3)) for j in range(3)]
                   for i in range(3)]
        trace = product[0][0] + product[1][1] + product[2][2]
        cosine = max(-1.0, min(1.0, (trace - 1.0) / 2.0))
        return math.degrees(math.acos(cosine))

    def _get_component_transform(self, name: str) -> str:
        product = self.conn.get_active_product()
        component = self._resolve_component(product, name)
        values = self._position_components(component.Position)
        report = {
            "component": component.Name,
            "position_components": [round(v, 9) for v in values],
            "translation": [round(v, 6) for v in values[9:12]],
            **self._matrix_report(values[:9]),
            "note": (
                "position_components is CATIA's native order: the three basis vectors — "
                "where local X, then Y, then Z point in global — followed by the origin. "
                "`basis_rows` repeats them as a 3x3 and is what a spec table lists when it "
                "writes P_asm = Rᵀ·P_local + T; pass that back with "
                "rotation_convention='basis'. `rotation_rows` is the maths matrix A of "
                "P_asm = A·P_local + T (the default convention), i.e. basis_rowsᵀ."
            ),
        }
        t = report["translation"]
        return success_result(
            "catia_get_component_transform",
            f"Transform for '{report['component']}': translation=[{t[0]}, {t[1]}, {t[2]}] mm.",
            data=report,
            modified=False,
        )

    def _pose_from_args(self, pose_arg: Any, name_arg: Any,
                        position_unit: str) -> tuple[dict[str, Any], str]:
        """Build a relative-module pose from a literal pose or a CATIA component."""
        from catia_mcp import relative as rel

        if pose_arg is not None:
            if not isinstance(pose_arg, dict):
                raise ArgumentRejected(
                    "reference_pose/target_pose must be an object with "
                    "rotation_rows and translation")
            checked = rel.validate_pose(pose_arg)
            return {
                "rotation_rows": checked["rotation_rows"],
                "translation": checked["translation"],
                "translation_unit": "mm",
            }, "literal pose"

        if name_arg is None:
            raise ArgumentRejected(
                "give both components (basis + target), or both literal poses "
                "(reference_pose + target_pose)")
        # NO_SESSION spares the literal-pose path from the server's gate; a
        # component name has to be read from CATIA, so connect here, now that
        # there is something to read. Nothing below this line runs on the
        # literal path, which is what keeps that path exportable to a machine
        # with no CATIA at all.
        #
        # The server's gate is skipped for this tool, so a failure HERE is the
        # tool's own first contact with CATIA — declare stage="connect", or the
        # envelope says `execute` and a caller reads "CATIA ran and the result
        # was not what was asked" about a session that never opened (the same
        # mis-reporting the server's own gate avoids by setting the stage before
        # the call).
        try:
            self.conn.ensure_connected()
        except Exception as error:  # noqa: BLE001 - re-staged, not swallowed
            raise CodedError(
                f"catia_relative_placement needs a CATIA session to read the "
                f"placement of '{name_arg}': {error}. Pass literal poses "
                f"(reference_pose / target_pose) to work with no session at all.",
                stage="connect",
                modified=False,
            ) from error
        product = self.conn.get_active_product()
        component = self._resolve_component(product, name_arg)
        values = self._position_components(component.Position)
        # CATIA's nine values are the three basis vectors: columns of the maths
        # matrix A in P_world = A·P_local + t. `values[0:3]` is where local X
        # points, so basis rows are Aᵀ; A is their transpose.
        basis_rows = [values[0:3], values[3:6], values[6:9]]
        rows = [[basis_rows[c][r] for c in range(3)] for r in range(3)]
        checked = rel.validate_pose({
            "rotation_rows": rows,
            "translation": values[9:12],
            "translation_unit": position_unit,
        })
        return {
            "rotation_rows": checked["rotation_rows"],
            "translation": checked["translation"],
            "translation_unit": "mm",
        }, component.Name

    def _relative_placement(self, args: dict[str, Any]) -> dict[str, Any]:
        """Points and placements of one component in another's local frame."""
        from catia_mcp import relative as rel

        position_unit = str(args.get("position_unit", "mm") or "mm")
        reference, ref_name = self._pose_from_args(
            args.get("reference_pose"), args.get("basis"), position_unit)
        target, tgt_name = self._pose_from_args(
            args.get("target_pose"), args.get("target"), position_unit)

        rel_pose = rel.relative_pose(reference, target)
        report: dict[str, Any] = {
            "basis": ref_name,
            "target": tgt_name,
            "convention": (
                "P_world = rotation_rows · P_local + translation, in mm; "
                "rotation_rows columns are where local X/Y/Z point in world"),
            "relative": {
                "origin_of_target_in_basis_mm": [
                    round(v, 6) for v in rel_pose["origin_of_target_in_reference_mm"]],
                "rotation_rows": [
                    [round(v, 9) for v in row] for row in rel_pose["rotation_rows"]],
            },
            "pose_checks": {
                "basis": {
                    "orthogonality_error": rel.validate_pose(reference)["orthogonality_error"],
                    "determinant": rel.validate_pose(reference)["determinant"]},
                "target": {
                    "orthogonality_error": rel.validate_pose(target)["orthogonality_error"],
                    "determinant": rel.validate_pose(target)["determinant"]},
            },
        }

        points = args.get("points")
        if points:
            converted = []
            for item in points:
                if not isinstance(item, dict) or "point" not in item:
                    raise ArgumentRejected(
                        "each point needs {point: [x,y,z], frame: ..., label: ...}")
                coords = item["point"]
                if not isinstance(coords, (list, tuple)) or len(coords) != 3:
                    raise ArgumentRejected("point must hold exactly three numbers")
                frame = str(item.get("frame", "world") or "world")
                if frame not in ("world", "basis", "target"):
                    raise ArgumentRejected(
                        f"point frame must be 'world', 'basis' or 'target', got {frame!r}")
                unit = str(item.get("unit", "mm") or "mm")
                factor = rel.unit_factor(unit)
                in_world = [float(c) * factor for c in coords]
                if frame == "basis":
                    in_world = rel.world_point(reference, in_world)
                elif frame == "target":
                    in_world = rel.world_point(target, in_world)
                converted.append({
                    "label": str(item.get("label", "")),
                    "given_in": frame,
                    "world_mm": [round(v, 6) for v in in_world],
                    "in_basis_mm": [round(v, 6) for v in rel.local_point(reference, in_world)],
                    "in_target_mm": [round(v, 6) for v in rel.local_point(target, in_world)],
                })
            report["points"] = converted

        report["note"] = (
            "in_basis_mm is the point in the reference's local coordinates — "
            "compare it directly with a spec table drawn in that part's frame. "
            "Use axis/centre readings from catia_get_inertia or a literal point; "
            "a transposed basis would still pass the orthonormality checks, so "
            "the convention is stated, never inferred."
        )
        # ONE SHAPE, SUCCESS OR FAILURE. A bare json string reaches the client
        # as text with structuredContent=None and no `ok`, while every refusal
        # arrives as {ok:false, code, message, data} — the same defect 0.3.178
        # fixed for catia_face_loops (2026-12-05 report, P2), which this tool
        # then repeated (2026-12-12 report, P2). The numbers go under `data`
        # exactly where a refusal puts them.
        origin = report["relative"]["origin_of_target_in_basis_mm"]
        return {
            "ok": True,
            "code": "OK",
            "tool": "catia_relative_placement",
            "message": (
                f"{tgt_name} in the frame of {ref_name}: origin at "
                f"({origin[0]:.4f}, {origin[1]:.4f}, {origin[2]:.4f}) mm; "
                + (f"{len(report['points'])} point(s) converted"
                   if points else "no points converted")),
            "modified": False,
            "data": report,
        }

    def _solve_alignment(self, args: dict[str, Any]) -> dict[str, Any]:
        """Solve a rigid alignment pose, optionally against/onto live components."""
        from catia_mcp.alignment import solve_alignment

        position_unit = str(args.get("position_unit", "mm") or "mm")
        target_pose = args.get("target_pose")
        target_component = args.get("target_component")
        apply_to = args.get("apply_to_component")
        ref_label = "world"

        if target_component is not None:
            self.conn.ensure_connected()
            target_pose, ref_label = self._pose_from_args(
                None, target_component, position_unit)
            ref_label = str(ref_label)
        elif target_pose is not None:
            ref_label = "target_pose"

        solved = solve_alignment(
            source_origin=args["source_origin"],
            source_axis=args["source_axis"],
            target_origin=args["target_origin"],
            target_axis=args["target_axis"],
            mode=str(args.get("mode", "mate") or "mate"),
            offset_mm=float(args.get("offset_mm", 0.0)),
            spin_deg=float(args.get("spin_deg", 0.0)),
            flip=bool(args.get("flip", False)),
            source_secondary=args.get("source_secondary"),
            target_secondary=args.get("target_secondary"),
            target_pose=target_pose,
        )
        solved["reference_frame"] = ref_label

        applied = False
        apply_reply = None
        if apply_to is not None:
            self.conn.ensure_connected()
            apply_payload = {
                "component_name": apply_to,
                "rotation_rows": solved["rotation_rows"],
                "rotation_convention": "matrix",
                "translation": solved["translation"],
            }
            apply_reply = self._set_component_transform(apply_payload)
            solved["applied_to"] = str(apply_to)
            solved["apply_reply"] = apply_reply
            applied = True

        t = solved["translation"]
        msg = (
            f"Solved {solved['mode']} alignment against {ref_label} "
            f"(offset={solved['offset_mm']} mm, spin={solved['spin_deg']} deg): "
            f"translation=[{t[0]:.6f}, {t[1]:.6f}, {t[2]:.6f}] mm, "
            f"axis_err={solved['axis_alignment_error_deg']:.3e} deg, "
            f"origin_err={solved['origin_residual_mm']:.3e} mm, "
            f"det={solved['determinant']:.6f}"
            + (f". Applied to '{apply_to}'." if applied else ".")
        )
        return success_result(
            "catia_solve_alignment",
            msg,
            data=solved,
            modified=applied,
        )

    _PLACEMENT_TOLERANCE = 0.001

    def _placement_tolerance(self, value: Any) -> float:
        """Validate the tolerance, so a typo cannot silence verification."""
        if value is None:
            return self._PLACEMENT_TOLERANCE
        try:
            tolerance = float(value)
        except (TypeError, ValueError):
            raise ArgumentRejected(
                f"tolerance must be a number of millimetres, got {value!r}"
            ) from None
        if not tolerance > 0:
            raise ArgumentRejected(
                "tolerance must be greater than 0 mm - use a small one (0.001) "
                "rather than zero: 'exactly equal' is not a property a COM "
                "read-back can promise, and a zero tolerance would report every "
                "placement as failed"
            )
        return tolerance

    def _sibling_distances(self, product: Any,
                           component: Any) -> dict[str, Any] | None:
        """How far the OTHER instances sit from the assembly origin, in mm.

        ``None`` when there is nothing to compare with (a one-instance
        assembly), when CATIA will not answer, or when every sibling failed to
        read: a scale check that guesses is worse than no scale check.
        """
        try:
            products = product.Products
            count = int(products.Count)
            if count <= 1:
                return None
            poses = batch_positions(self.conn.app, products, count)
            distances = []
            for index in range(1, count + 1):
                item = products.Item(index)
                if str(getattr(item, "Name", "")) == str(getattr(component, "Name", "")):
                    continue
                pose = (poses[index - 1] if poses and index - 1 < len(poses)
                        else None)
                if pose is None:
                    try:
                        pose = self._position_components(item.Position)
                    except Exception:            # noqa: BLE001 - skip that one
                        continue
                distances.append(math.sqrt(sum(float(v) ** 2
                                               for v in pose[9:12])))
            if not distances:
                return None
            distances.sort()
            middle = len(distances) // 2
            median = (distances[middle] if len(distances) % 2
                      else 0.5 * (distances[middle - 1] + distances[middle]))
            return {"count": len(distances), "median_mm": median}
        except Exception:                        # noqa: BLE001 - the pose matters
            return None

    def _set_component_transform(self, args: dict[str, Any]) -> str:
        # Read and check the convention BEFORE the batch branch. It used to be
        # read inside the rotation_rows branch only, so `placements=[...]` plus
        # a top-level `rotation_convention` returned early and dropped it: every
        # entry fell back to 'matrix', the nine numbers went in transposed, and
        # the reply still said "convention=matrix" - true, and useless, because
        # the caller had asked for 'basis'. A spec-table assembly then placed 32
        # of 80 instances wrong with no error (reported 2026-10-29, §1), and the
        # 48 mirrored instances hid it because their rotation is symmetric.
        convention = args.get("rotation_convention")
        if convention is not None and convention not in ("matrix", "basis"):
            raise ArgumentRejected(
                "rotation_convention must be 'matrix' (P_asm = A·P_local + T, the "
                "default) or 'basis' (row i = where local axis i points in global)"
            )
        # Only the transform_13 branch sets this; None means "not a 13-tuple".
        transform_spread: float | None = None
        placements = args.get("placements")
        tolerance = self._placement_tolerance(args.get("tolerance"))
        if placements:
            return self._apply_placements(placements,
                                          verify=args.get("verify", True),
                                          convention=convention,
                                          top_level=args,
                                          tolerance=tolerance)
        product = self.conn.get_active_product()
        component = self._resolve_component(product, args["component_name"])

        rows = args.get("rotation_rows")
        components = args.get("position_components")
        # THE 12 RAW NUMBERS INCLUDE THE TRANSLATION, so a missing 'translation'
        # must not zero it. Until 0.3.173 this read `args.get("translation") or
        # [0,0,0]` and then ALWAYS wrote it over values[9:12]: a caller who passed
        # CATIA's own twelve numbers - what this tool's own replies publish, and
        # what catia_freeze_assembly writes - placed every instance at the ORIGIN,
        # and the read-back agreed with the request because both had been zeroed
        # (measured on B30 2026-12-03 while accepting the pose table: an instance
        # restored from its own capture came back at x=0 instead of x=40, with
        # worst_max_deviation 0.0 - a green light on a moved part).
        given = args.get("translation")
        translation = [float(v) for v in (given or [0.0, 0.0, 0.0])]
        if len(translation) != 3:
            raise ArgumentRejected("translation must hold exactly three numbers")
        # THE DECLARED UNIT MUST BE HONOURED ON EVERY PATH (2026-12-11 report,
        # P0-3). It was applied inside `_from_transform_13` and nowhere else, so
        # the same numbers through rotation_rows/translation landed 1000x closer
        # than the caller meant when the unit was 'm', and the reply said
        # "matches_request: true" because it compared CATIA's read-back with the
        # numbers it had just written. CATIA's Position is in MILLIMETRES -
        # measured 2026-12-12: writing 20 moved a 20 mm cube's world box to
        # x 20..40, not 20 000 - so every route converts into mm here, once.
        unit = str(args.get("translation_unit") or "mm").lower()
        if unit not in self._TRANSLATION_UNITS:
            raise ArgumentRejected(
                f"translation_unit must be one of "
                f"{', '.join(sorted(self._TRANSLATION_UNITS))} - got {unit!r}")
        factor = self._TRANSLATION_UNITS[unit]
        translation = [round(value * factor, 9) for value in translation]

        if components is not None:
            values = [float(v) for v in components]
            if len(values) != 12:
                raise ArgumentRejected("position_components must hold exactly twelve numbers")
            if given is not None:
                values[9:12] = translation
            else:
                # CATIA's own twelve numbers are already in mm.
                translation = [float(v) for v in values[9:12]]
            source = "position_components"
        elif args.get("transform_13") is not None:
            rotation, trans13 = self._from_transform_13(
                args["transform_13"],
                str(args.get("translation_unit") or "mm").lower())
            values = rotation + trans13
            translation = trans13
            source = (
                "transform_13 (column-major: values 0-2 / 3-5 / 6-8 are the "
                "columns of R, i.e. CATIA's own order - where local x, y and z "
                "point; 9-11 the translation in "
                f"{args.get('translation_unit') or 'mm'}; 12 the scale)")
            # A 13-tuple written ROW-major is a transpose of what this entry
            # point expects, and the result is self-consistent: positions
            # right, orientations wrong. The TXT nail-clipper table is written
            # row-major (R's columns are the local axes), so a reader feeding
            # it verbatim lands here (2026-12-12 report, §4). Measure the gap
            # now; the report below carries it BEFORE the caller trusts the
            # pose, not only in `verified.if_read_transposed` afterwards.
            transform_spread = self._transposed_reading_deg(
                [float(v) for v in args["transform_13"]][:9])
        elif rows is not None:
            if len(rows) != 3 or any(len(row) != 3 for row in rows):
                raise ArgumentRejected("rotation_rows must be a 3x3 array")
            convention = convention or "matrix"
            values = self._rotation_components(rows, convention) + translation
            source = (
                "rotation_rows, convention=basis (row i = where local axis i points "
                "in global)"
                if convention == "basis"
                else "rotation_rows, convention=matrix (row-major A with "
                     "P_asm = A·P_local + T)"
            )
        elif translation != [0.0, 0.0, 0.0]:
            # Translation-only move: keep the existing orientation.
            current = self._position_components(component.Position)
            values = current[:9] + translation
            source = "translation only (orientation preserved)"
        else:
            raise ArgumentRejected(
                "Provide rotation_rows, position_components, or a non-zero translation"
            )

        component.Position.SetComponents(values)
        if args.get("refresh", True):
            self.conn.refresh_display()

        report: dict[str, Any] = {
            "component": component.Name,
            "source": source,
            # 0.3.190: the assembly this tool delivers is placed, not
            # constrained. AddMonoEltCst answers E_FAIL on every route this
            # server can reach (four measurement rounds, the last 2026-12-03),
            # so a dragged instance does not carry its neighbours. Stated here,
            # in every write reply, because the 2026-12-12 report had to
            # discover it from a separate refusal and read the delivered
            # assembly as parametric until then.
            "parameterised": False,
            "parameterised_because": (
                "assembly constraints are unavailable on this build: the write "
                "is an absolute placement, and moving this instance will not "
                "move the parts mated to it"
            ),
            # the machine-readable predicate the 2026-12-17 report (issue 1)
            # asked for: false on this build, by the same measurement as
            # catia_diagnose.capabilities.assembly_constraints
            "constraints_available": False,
            "requested": {
                "position_components": [round(v, 9) for v in values],
                "translation": [round(v, 6) for v in translation],
                # In MILLIMETRES, whatever unit came in - the number CATIA
                # actually holds, so a 1000x is visible in the reply instead of
                # only in the viewport (2026-12-11 report, P0-3).
                "translation_mm": [round(v, 6) for v in translation],
                "translation_unit_used": unit,
                "translation_unit_factor": factor,
            },
        }
        if transform_spread is not None and transform_spread > 1e-6:
            report["transpose_risk"] = {
                "differs_by_deg": round(transform_spread, 6),
                "verdict": (
                    "reading these nine numbers as ROW-major instead of "
                    "column-major would put the orientation this many degrees "
                    "away. If the table you copied from writes R's rows as "
                    "(local-x image | local-y image | local-z image), it is "
                    "row-major and must be transposed before it reaches this "
                    "tool - the positions will look right and the orientations "
                    "will not."),
            }
        # A pose that is 1000x out is self-consistent, so `matches_request` cannot
        # see it: the report's step 2 wrote mm numbers under translation_unit='m'
        # and got `matches_request: true` on an instance parked 147 m away. The
        # read-back proves the WRITE; only a comparison with the rest of the
        # assembly can question the SCALE.
        others = None if args.get("_batch") else self._sibling_distances(
            product, component)
        if others is not None:
            mine = max(abs(v) for v in translation)
            median = others["median_mm"]
            report["scale_check"] = {
                "this_mm": round(mine, 6),
                "median_other_mm": round(median, 6),
                "others": others["count"],
            }
            far_alone = median <= 1.0 and mine > 1000.0
            far_ratio = median > 0.0 and mine > 1000.0 and mine > 100.0 * median
            if far_ratio or far_alone:
                report["scale_check"]["verdict"] = "SCALE_SUSPECT"
                report["scale_check"]["why"] = (
                    f"this instance sits {mine:.1f} mm from the assembly origin "
                    + (f"while the median of the other {others['count']} sits "
                       f"{median:.1f} mm from it - {mine / max(median, 1e-9):.0f}x "
                       "further"
                       if median > 0.0 else
                       f"while all {others['count']} other instance(s) sit at the "
                       "origin")
                    + ". A placement this far out is usually a unit mix-up - mm "
                    "numbers declared as 'm', or metres declared as 'mm' - and "
                    "`matches_request` cannot see it, because it only checks what "
                    "was written. Compare requested.translation_mm with the "
                    "numbers you meant before trusting this pose.")
            else:
                report["scale_check"]["verdict"] = "plausible"
        if args.get("verify", True):
            actual = self._position_components(component.Position)
            deviation = max(abs(a - b) for a, b in zip(actual, values))
            report["verified"] = {
                "position_components": [round(v, 9) for v in actual],
                "max_deviation": round(deviation, 12),
                # 0.3.73: a tolerance, not bit equality. The old test was
                # `deviation < 1e-6`, which answers a question nobody asked: a
                # placement whose input vectors were rounded to 4 decimals comes
                # back 1e-5…1e-4 mm off BY CONSTRUCTION, and 13 of 25 correct
                # placements were reported as not matching (reported 2026-11-06,
                # P2-4). `max_deviation` was 4.10e-05 in each of them.
                "tolerance": tolerance,
                "matches_request": deviation <= tolerance,
                **self._matrix_report(actual[:9]),
            }
            if not report["verified"]["checks"]["right_handed"]:
                report["warning"] = (
                    "det R != +1: the matrix mirrors the part. Check for a transposed or "
                    "sign-flipped row before trusting this placement."
                )
            elif deviation > tolerance:
                report["warning"] = (
                    f"CATIA did not store the requested placement within "
                    f"{tolerance:g} mm (off by {deviation:.3g} mm); inspect "
                    "verified.position_components before continuing."
                )
        warns = [report["warning"]] if report.get("warning") else None
        return success_result(
            "catia_set_component_transform",
            f"Component '{report.get('component', '?')}' transform applied.",
            data=report,
            modified=True,
            warnings=warns,
        )

    def _apply_placements(self, placements: list[Any], verify: bool = True,
                          convention: str | None = None,
                          top_level: dict[str, Any] | None = None,
                          tolerance: float | None = None) -> str:
        """Place many components in one call, and report each one's deviation.

        Reported 2026-10-25: seventy instances meant seventy calls that each
        changed twelve numbers. The verification is what makes batching safe -
        a batch that says "70 applied" without saying "all 70 read back at 0 mm"
        is exactly the claim this tool exists to avoid.

        ``convention`` is the top-level ``rotation_convention``, handed down to
        every entry that does not carry its own. It is inherited rather than
        copied because 'basis' is a property of the SPEC TABLE, not of one row:
        a caller who says "these rows are axes" means all of them. Before
        0.3.40 the batch never saw this argument, so all entries silently fell
        back to 'matrix' and a basis table was applied transposed (reported
        2026-10-29, §1).
        """
        inherited = 0
        overridden = 0
        results: list[dict[str, Any]] = []
        for index, entry in enumerate(placements, start=1):
            if not isinstance(entry, dict) or not entry.get("component_name"):
                raise ArgumentRejected(
                    f"placements[{index - 1}] must be an object with "
                    "'component_name' plus the same arguments a single call takes "
                    "(rotation_rows / position_components / translation)."
                )
            entry = dict(entry)
            # The batch compares scales once, at the end, not per entry: seventy
            # instances would otherwise pay seventy reads of all seventy poses.
            entry.setdefault("_batch", True)
            if convention is not None:
                if entry.get("rotation_convention") in (None, convention):
                    entry["rotation_convention"] = convention
                    inherited += 1
                else:
                    overridden += 1
            # The batch tolerance is the DEFAULT for every entry; an entry that
            # carries its own keeps it (setdefault, not assignment).
            if tolerance is not None:
                entry.setdefault("tolerance", tolerance)
            try:
                raw = self._set_component_transform(
                    {**entry, "verify": verify, "refresh": False})
            except Exception as error:  # noqa: BLE001 - one placement, not the batch
                results.append({
                    "component": entry.get("component_name"),
                    "ok": False,
                    "error": str(error).splitlines()[0][:200],
                })
                continue
            if isinstance(raw, dict) and "ok" in raw and isinstance(raw.get("data"), dict):
                data = raw["data"]
            else:
                data = raw if isinstance(raw, dict) else json.loads(raw)
            verified = data.get("verified") or {}
            results.append({
                "component": data.get("component"),
                "ok": True,
                "source": data.get("source"),
                "max_deviation": verified.get("max_deviation"),
                "matches_request": verified.get("matches_request"),
                # Carried up from the entry: a table written row-major into a
                # column-major entry is self-consistent (positions right,
                # orientations wrong), so `matches_request` cannot see it. The
                # batch used to drop this field, so the one call shape a spec
                # table actually uses was the one that stayed silent about it.
                **({"transpose_risk": data["transpose_risk"]}
                   if data.get("transpose_risk") else {}),
            })
        self.conn.refresh_display()
        placed = [r for r in results if r["ok"]]
        failed = [r for r in results if not r["ok"]]
        worst = None
        if verify and placed:
            deviations = [r["max_deviation"] for r in placed
                          if isinstance(r.get("max_deviation"), (int, float))]
            worst = round(max(deviations), 12) if deviations else None
        reply: dict[str, Any] = {
            "count": len(results),
            "placed": len(placed),
            "failed": len(failed),
            "worst_max_deviation": worst,
            # The single-component path carries this since 0.3.190; the batch
            # did not, and the batch is how a table is actually applied (the
            # 2026-12-12 report wrote all five instances through
            # placements=[...]). A caller reading only the batch reply was told
            # nothing about the delivery being placed rather than constrained.
            "parameterised": False,
            "parameterised_because": (
                "assembly constraints are unavailable on this build: these are "
                "absolute placements, and moving one instance will not move the "
                "parts mated to it"
            ),
            "constraints_available": False,
        }
        if convention is not None:
            reply["rotation_convention"] = {
                "value": convention,
                "from": "top level",
                "inherited_by": inherited,
                "overridden_by": overridden,
            }
        if verify:
            # The threshold every entry was judged against, published once. A
            # batch of 25 that says "worst_max_deviation: 4.9e-05" and nothing
            # else leaves the reader to guess whether that is good.
            reply["tolerance"] = (tolerance if tolerance is not None
                                  else self._PLACEMENT_TOLERANCE)
            reply["tolerance_note"] = (
                "an entry's 'matches_request' is max_deviation <= tolerance; the "
                "default is 1 micron, because a spec table rounded to 4 decimals "
                "cannot do better than 1e-5…1e-4 mm")
        ignored = [key for key in ("component_name", "rotation_rows",
                                   "position_components", "translation")
                   if (top_level or {}).get(key) not in (None, [], [0.0, 0.0, 0.0])]
        if ignored:
            reply["ignored_top_level_keys"] = ignored
        reply["placements"] = results
        # A FAILED ENTRY GETS THE FIRST SENTENCE, NOT THE SEVENTH (2026-12-06
        # report, §9). The batch already answered `failed: 1` and listed the
        # entry with its error - and the reporter, reading a 16-instance table
        # whose centroid was 10.7 mm off, had to suspect on their own that one
        # occurrence never moved. The failures asked for a top-level warning;
        # naming the components in the first line is the version of that which
        # cannot be read past.
        if failed:
            named = ", ".join(str(entry.get("component") or "?")
                              for entry in failed)
            first_error = str(failed[0].get("error") or "").splitlines()[0][:160]
            reply["failed_components"] = [str(entry.get("component") or "?")
                                          for entry in failed]
            reply["note"] = (
                f"{len(failed)} of {len(results)} placement(s) DID NOT MOVE: "
                f"{named}. Nothing was guessed about where they are - each is "
                f"still at the pose it had, and the other {len(placed)} did move. "
                f"First error: {first_error}")
        else:
            reply["note"] = ("One call, one display refresh. Every entry in "
                             "'placements' moved and was verified.")
        if ignored:
            reply["note"] += (
                f" The top-level {', '.join(ignored)} conflicted with the batch and "
                "was not used; put per-component arguments inside the entry."
            )
        # A row-major table written into column-major entries is self-consistent,
        # so `matches_request` passes on every row while every orientation is
        # wrong - and the per-entry field is easy to read past in a 70-row reply.
        # Name it at the top when any entry saw a meaningful gap.
        risks = [entry for entry in placed if entry.get("transpose_risk")]
        if risks:
            worst_deg = max(float(entry["transpose_risk"]["differs_by_deg"])
                            for entry in risks)
            reply["transpose_risk"] = {
                "entries": len(risks),
                "of": len(placed),
                "max_differs_by_deg": round(worst_deg, 6),
                "verdict": (
                    f"{len(risks)} of {len(placed)} placement(s) would land up to "
                    f"{worst_deg:.3f} deg away if the nine numbers were read "
                    "row-major rather than column-major. If your table writes R's "
                    "rows as (local-x image | local-y image | local-z image) it is "
                    "row-major and needs transposing before it reaches "
                    "transform_13 - the read-back will agree either way, because "
                    "both readings are self-consistent."),
            }
        return success_result(
            "catia_set_component_transform",
            f"Applied {len(placed)}/{len(results)} placement(s)"
            + (f" ({len(failed)} failed)." if failed else "."),
            data=reply,
            modified=bool(placed),
        )

    POSE_FORMAT = "catia_mcp_poses/1"

    def _pose_table(self, document: str, rows: list[dict[str, Any]],
                    captured: str) -> dict[str, Any]:
        """The JSON a capture writes - pure, so the shape has a test.

        ``placements`` is deliberately the argument list of
        ``catia_set_component_transform``: a restore is that call, not a second
        format that has to be kept in step with it.
        """
        return {
            "format": self.POSE_FORMAT,
            "document": document,
            "captured": captured,
            "count": len(rows),
            "placements": [
                {"component_name": row["name"],
                 "position_components": [round(float(v), 9)
                                         for v in row["position_components"]],
                 # The twelve numbers already carry it; stated separately too,
                 # because that is the key a reader looks for.
                 "translation": [round(float(v), 6)
                                 for v in row["position_components"][9:12]]}
                for row in rows
            ],
            "instances": rows,
            "note": (
                "placements is exactly what catia_set_component_transform takes; "
                "pass this file to catia_freeze_assembly(mode='restore'). No Fix "
                "constraint is involved: CATIA cannot create one here (measured "
                "four times, latest 2026-12-03), so the file IS the freeze."
            ),
        }

    def _read_pose_file(self, text: str,
                        source: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Validate a pose table and return it with its placements.

        Refuses rather than guesses: applying the wrong file moves every instance,
        which is worse than not restoring at all.
        """
        try:
            table = json.loads(text)
        except json.JSONDecodeError as error:
            raise ArgumentRejected(
                f"'{source}' is not JSON ({error.msg} at line {error.lineno}). "
                "Nothing was moved. A capture writes this file; do not hand-write "
                "one unless you keep the 'format' key."
            ) from None
        if not isinstance(table, dict):
            raise ArgumentRejected(
                f"'{source}' holds a {type(table).__name__}, not a pose table "
                "object. Nothing was moved.")
        if table.get("format") != self.POSE_FORMAT:
            raise ArgumentRejected(
                f"'{source}' says format {table.get('format')!r}; this tool reads "
                f"{self.POSE_FORMAT!r}. Nothing was moved - a file from another "
                "tool would move every instance to numbers nobody checked.")
        placements = table.get("placements")
        if not isinstance(placements, list) or not placements:
            raise ArgumentRejected(
                f"'{source}' holds no 'placements' list, so there is nothing to "
                "apply. Nothing was moved.")
        for index, entry in enumerate(placements):
            if not isinstance(entry, dict) or not entry.get("component_name"):
                raise ArgumentRejected(
                    f"'{source}' placements[{index}] has no component_name. "
                    "Nothing was moved.")
            values = entry.get("position_components")
            if not isinstance(values, list) or len(values) != 12:
                raise ArgumentRejected(
                    f"'{source}' placements[{index}] needs twelve "
                    "position_components. Nothing was moved.")
        return table, placements

    def _freeze_assembly(self, args: dict[str, Any]) -> str:
        """Capture every instance's pose to a file, or put them back from one.

        The 2026-12-02 report (F-12) asked for ``catia_fix_root`` /
        ``catia_freeze_all`` so a delivered assembly could not be dragged apart.
        A Fix constraint is not available on this build, and that is measured
        rather than assumed - four rounds (2026-10-23, twice 2026-11-19,
        2026-11-20, and today 2026-12-03 with ``force: true``): AddMonoEltCst
        answers E_FAIL for all 14 type codes, while the same call on a sketch
        works, so the assembly constraint collection is what refuses.

        What is available is the POSE, and a pose table is what a "freeze" can be
        in data: every instance's twelve numbers in one file, restorable in one
        call through the verified batch path. It does not stop a human from
        dragging an instance in CATIA - nothing on this surface does - but it
        makes the delivered pose recoverable and diffable, which is the part a
        downstream consumer can act on.
        """
        mode = str(args.get("mode") or "capture").lower()
        if mode not in ("capture", "restore"):
            raise ArgumentRejected(
                f"mode must be 'capture' or 'restore'; got {args.get('mode')!r}. "
                "Nothing was done.")
        path = args.get("file_path")
        if not isinstance(path, str) or not path.strip():
            raise ArgumentRejected(
                "file_path is required: the JSON pose table to write or read.")

        if mode == "capture":
            message = self._capture_poses(path)
            return success_result("catia_freeze_assembly", message,
                                  data={"mode": "capture", "file": path})
        payload = json.loads(self._restore_poses(path, args))
        failed = int(payload.get("failed") or 0)
        message = (f"Restored poses from '{path}': {payload.get('placed', 0)} "
                   f"of {payload.get('count', 0)} instance(s) placed, "
                   f"{failed} failed. " + str(payload.get("note") or ""))
        # A restore that placed 9 of 10 is NOT ok: the invariant this code
        # base keeps is that a partial success is a failure state, and the
        # bare JSON it used to return left the caller to notice 'failed: 1'.
        return operation_result(
            tool="catia_freeze_assembly",
            ok=failed == 0,
            code="OK" if failed == 0 else "RESTORE_PARTIAL",
            message=message,
            modified=True,
            data=payload,
        )

    def _capture_poses(self, path: str) -> str:
        import datetime

        product = self.conn.get_active_product()
        products = product.Products
        count = int(products.Count)
        if count == 0:
            raise ArgumentRejected(
                f"'{product.Name}' holds no instances, so there is no pose to "
                "freeze. Nothing was written.")
        rows: list[dict[str, Any]] = []
        for index in range(1, count + 1):
            component = products.Item(index)
            values = self._position_components(component.Position)
            rows.append({
                "name": str(component.Name),
                "part_number": str(getattr(component, "PartNumber", "") or ""),
                "position_components": [round(float(v), 9) for v in values],
                "translation": [round(float(v), 6) for v in values[9:12]],
            })
        document = str(getattr(product, "Name", "") or "")
        captured = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        table = self._pose_table(document, rows, captured)
        directory = os.path.dirname(os.path.abspath(path))
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(table, handle, indent=2, ensure_ascii=False)
        worst = max((abs(v) for row in rows for v in row["position_components"]),
                    default=0.0)
        return (
            f"Captured {count} instance pose(s) of '{document}' to '{path}' "
            f"(format {self.POSE_FORMAT}). Restore with "
            "catia_freeze_assembly(file_path=..., mode='restore'). "
            "NOTHING IN THE CATIA MODEL WAS MARKED FIXED: a Fix constraint is not "
            "available on this build (AddMonoEltCst answers E_FAIL, re-measured "
            "2026-12-03), so this file is the freeze. Largest absolute position "
            f"component written: {worst:.6f}.")

    def _restore_poses(self, path: str, args: dict[str, Any]) -> str:
        """Put every instance back from a pose table, through the batch path."""
        if not os.path.isfile(path):
            raise ArgumentRejected(
                f"'{path}' does not exist, so there is no pose table to restore. "
                "Nothing was moved.")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        table, placements = self._read_pose_file(text, path)

        product = self.conn.get_active_product()
        document = str(getattr(product, "Name", "") or "")
        captured_document = str(table.get("document") or "")
        note = ""
        if captured_document and captured_document != document:
            # NOT A REFUSAL: the same names in another document is a legitimate
            # replay (a re-published assembly). But a caller who opened the wrong
            # document must be able to see that is what happened.
            note += (f" The file was captured from '{captured_document}', not "
                     f"'{document}' - the poses were applied to the names in "
                     "THIS document.")

        wanted = {entry["component_name"] for entry in placements}
        present = set()
        products = product.Products
        for index in range(1, int(products.Count) + 1):
            present.add(str(products.Item(index).Name))
        missing = sorted(wanted - present)
        extra = sorted(present - wanted)

        reply = self._apply_placements(
            placements, verify=bool(args.get("verify", True)),
            convention="matrix", top_level=args,
            tolerance=self._placement_tolerance(args.get("tolerance")))
        data = reply if isinstance(reply, dict) else json.loads(reply)
        data["source_file"] = path
        data["captured"] = table.get("captured")
        data["captured_from"] = captured_document
        if missing:
            data["missing_instances"] = missing
        if extra:
            data["instances_not_in_file"] = extra
        data["freeze_note"] = (
            "A restore writes Poses, not constraints: this build cannot create a "
            "Fix constraint (AddMonoEltCst E_FAIL, re-measured 2026-12-03), so the "
            "assembly is 'frozen' only in that its pose is on disk and can be put "
            "back in one call." + note
            + (f" {len(missing)} instance(s) in the file are not in this document "
               "and were reported as failed by the batch." if missing else "")
        )
        return json.dumps(data, indent=2, ensure_ascii=False)

    def _move_component(self, args: dict[str, Any]) -> str:
        import math
        product = self.conn.get_active_product()
        component = self._resolve_component(product, args["component_name"])

        # Read through SystemService.Evaluate: a plain Python list would come back
        # as twelve zeros and writing it back would erase the rotation.
        position = component.Position
        matrix = self._position_components(position)

        # Apply translation (values 9, 10, 11 are tx, ty, tz)
        matrix[9] += args.get("tx", 0)
        matrix[10] += args.get("ty", 0)
        matrix[11] += args.get("tz", 0)

        # Apply rotations if specified (simplified: sequential Euler rotations)
        rx = math.radians(args.get("rx", 0))
        ry = math.radians(args.get("ry", 0))
        rz = math.radians(args.get("rz", 0))

        if rx != 0 or ry != 0 or rz != 0:
            # Build rotation matrix (Rz * Ry * Rx convention)
            cx, sx = math.cos(rx), math.sin(rx)
            cy, sy = math.cos(ry), math.sin(ry)
            cz, sz = math.cos(rz), math.sin(rz)

            # Rotation matrix components
            rot = [
                [cy * cz, cz * sx * sy - cx * sz, sx * sz + cx * cz * sy],
                [cy * sz, cx * cz + sx * sy * sz, cx * sy * sz - cz * sx],
                [-sy, cy * sx, cx * cy],
            ]

            # Apply to the current orientation. In CATIA's layout index 3*j + i is
            # A[i][j], so column j of the new matrix is rot · (column j of the old).
            old = matrix[:9]
            for j in range(3):
                for i in range(3):
                    matrix[3 * j + i] = sum(rot[i][k] * old[3 * j + k] for k in range(3))

        position.SetComponents(matrix)
        self.conn.refresh_display()

        msg = (
            f"Component '{args['component_name']}' moved: "
            f"T=({args.get('tx', 0)}, {args.get('ty', 0)}, {args.get('tz', 0)}) mm, "
            f"R=({args.get('rx', 0)}, {args.get('ry', 0)}, {args.get('rz', 0)})°"
        )
        return success_result(
            "catia_move_component",
            msg,
            data={
                "component": str(args["component_name"]),
                "translation": [args.get("tx", 0), args.get("ty", 0), args.get("tz", 0)],
                "rotation_deg": [args.get("rx", 0), args.get("ry", 0), args.get("rz", 0)],
            },
            modified=True,
        )
