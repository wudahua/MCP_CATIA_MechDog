"""Sketch constraints, dimensions, geometry query, edit, and delete methods."""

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


class SketcherConstraintsMixin:
    """Sketch constraints, dimensions, geometry query, edit, and delete methods."""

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
