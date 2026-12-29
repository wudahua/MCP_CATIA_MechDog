"""GSD geometrical sets, wireframe, planes, splines, and projection mixin."""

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


class GSDWireframeMixin:
    def _create_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        name = str(args.get("name", self.DEFAULT_GEOSET))
        parent_name = (args.get("parent") or "").strip() or None
        index = self._geoset_index(part)

        if parent_name:
            # Nested sets: without this, "create a set while another is active"
            # always landed at the root, so a set inside a set could not be
            # built at all - which made catia_set_visibility's recursive descent
            # (0.3.77) unreachable and untestable by any caller (reported
            # 2026-11-08, N5).
            matches = [item for item in index if str(item[0].Name) == parent_name]
            if not matches:
                available = [str(item[0].Name) for item in index]
                raise ArgumentRejected(
                    f"No geometrical set named '{parent_name}' to create '{name}' "
                    f"inside. Available: {available or 'none'}"
                )
            if len(matches) > 1:
                # Two sets can carry one name - this build does not enforce
                # uniqueness - and the old loop silently took the first, so
                # "create X inside OUTER" landed in an arbitrary branch of the
                # tree with no way to tell which (reported 2026-11-08, M1).
                # Numbered in catia_gsd_list_elements order, because two sets
                # with one name at the same depth are otherwise indistinguishable
                # in prose - the caller needs something to point at.
                where = ", ".join(
                    f"#{position} (depth {depth}"
                    + (f", inside '{parent}')" if parent else ", at the root)")
                    for position, (_hb, parent, depth)
                    in enumerate(matches, 1))
                raise CodedError(
                    f"'{parent_name}' is ambiguous: {len(matches)} geometrical sets "
                    f"carry that name ({where}). Nothing was created. Rename one of "
                    "them (there is no rename tool for a geometrical set - delete and "
                    "re-create the empty one), then repeat.",
                    code="GEOSET_AMBIGUOUS",
                    stage="validate",
                    modified=False,
                    data={"name": parent_name, "matches": [
                        {"parent": parent, "depth": depth}
                        for _hb, parent, depth in matches]},
                )
            parent = matches[0][0]
            try:
                hb = parent.HybridBodies.Add()
            except Exception as error:  # noqa: BLE001 - the nesting is refused
                raise PreconditionRejected(
                    f"CATIA refused to create a geometrical set inside "
                    f"'{parent_name}' ({str(error).splitlines()[0][:120]}). The "
                    "set was not created; the tree holds no nesting support on "
                    "this build for that parent."
                ) from error
        else:
            hb = part.HybridBodies.Add()
        # Checked across the WHOLE part, nested sets included: a duplicate name
        # is what makes a later Item(name) silent-wrong, and the tree does not
        # stop a caller from creating one (measured in the 2026-11-08 report:
        # two sets called OUTER, and set_visibility hid both while gsd_spline
        # drew into one of them).
        name, rename_note = self._unique_geoset_name(
            [str(item[0].Name) for item in index], name)
        hb.Name = name
        self._active_geoset_name = str(hb.Name)
        self._active_geoset_doc = self._doc_name()
        try:
            part.Update()
        except Exception:
            pass
        where = f" inside '{parent_name}'" if parent_name else " at the root of the part"
        msg = (f"Geometrical set '{hb.Name}' created{where} and set as active."
               + rename_note
               + (" A set inside a set is what catia_set_visibility recurses "
                  "into; a set holding only curves will NOT show up in a mesh "
                  "bounding box, because a curve cannot be triangulated - use a "
                  "surface to test visibility in the envelope."
                  if parent_name else ""))
        return success_result(
            "catia_gsd_create_geoset",
            msg,
            data={"name": str(hb.Name), "parent": parent_name},
            modified=True,
        )

    def _set_active_geoset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        name = args["name"]
        index = self._geoset_index(part)

        matches = [item for item in index if str(item[0].Name) == name]
        if len(matches) == 1:
            _hb, parent, depth = matches[0]
            self._active_geoset_name = name
            self._active_geoset_doc = self._doc_name()
            where = (f"depth {depth}" if depth else "at the root of the part")
            if parent:
                where += f", inside '{parent}'"
            return success_result(
                "catia_gsd_set_active_geoset",
                f"Active geometrical set: '{name}' ({where}).",
                data={"name": str(name), "parent": parent, "depth": depth},
                modified=False,
            )
        if len(matches) > 1:
            # Answering "Active geometrical set: 'OUTER'" while silently picking
            # the first of two was the reported half of M1: catia_set_visibility
            # hid BOTH, so the caller had every reason to think one set was meant.
            where = ", ".join(
                f"#{position} (depth {depth}"
                + (f", inside '{parent}')" if parent else ", at the root)")
                for position, (_hb, parent, depth) in enumerate(matches, 1))
            raise CodedError(
                f"Cannot make '{name}' active: {len(matches)} geometrical sets carry "
                f"that name ({where}), and Collection.Item(name) would answer the "
                "first one without saying so. Nothing was changed. Delete the empty "
                "duplicate (or use the set that is already active) and repeat.",
                code="GEOSET_AMBIGUOUS",
                stage="validate",
                modified=False,
                data={"name": name, "matches": [
                    {"parent": parent, "depth": depth}
                    for _hb, parent, depth in matches]},
            )

        available = [str(item[0].Name) for item in index]
        raise ArgumentRejected(
            f"Geometrical set '{name}' not found. Available: {available or 'none'}"
        )

    def _list_elements(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()

        result: dict[str, Any] = {
            "active_geoset": self._active_geoset_name,
            "geometrical_sets": [],
            "body_sketches": [],
        }

        for position, (hb, parent, depth) in enumerate(self._geoset_index(part), 1):
            shapes = []
            try:
                hs = hb.HybridShapes
                for i in range(1, hs.Count + 1):
                    shapes.append(hs.Item(i).Name)
            except Exception:
                pass
            sketches = []
            try:
                sk = hb.HybridSketches
                for i in range(1, sk.Count + 1):
                    sketches.append(sk.Item(i).Name)
            except Exception:
                pass
            # parent/depth: without them a set created inside another came back
            # flat beside it, so the ONE thing catia_gsd_create_geoset(parent=)
            # promises could not be verified by the caller - and two sets with
            # the same name could not be told apart at all (reported 2026-11-08,
            # M2).
            result["geometrical_sets"].append(
                {"index": position, "name": str(hb.Name), "parent": parent,
                 "depth": depth, "elements": shapes, "sketches": sketches}
            )

        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            body = bodies.Item(i)
            try:
                for j in range(1, body.Sketches.Count + 1):
                    result["body_sketches"].append(
                        {"body": body.Name, "sketch": body.Sketches.Item(j).Name}
                    )
            except Exception:
                pass

        return success_result(
            "catia_gsd_list_elements",
            f"{len(result.get('geometrical_sets') or [])} geometrical set(s) listed.",
            data=result,
            modified=False,
        )

    # ────────────────────────────────────────────────────────────
    # Wireframe
    # ────────────────────────────────────────────────────────────

    def _point(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        x, y, z = args["x"], args["y"], args["z"]
        point = self._factory().AddNewPointCoord(x, y, z)
        return self._finish(point, args.get("name"), f"3D point created at ({x}, {y}, {z}) mm.")

    def _line(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        # One context lookup for both points, same as catia_gsd_spline: the
        # per-point ActiveDocument round trip was 90 % of a spline's build time
        # (measured on B30 2026-11-03).
        ref1, ref2 = self._point_refs([args["point1"], args["point2"]])
        line = self._factory().AddNewLinePtPt(ref1, ref2)
        return self._finish(line, args.get("name"), "3D line created between two points.")

    def _plane_offset(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        base_ref = self._ref(args["base_plane"])
        offset = args["offset"]
        reverse = args.get("reverse", False)
        plane = self._factory().AddNewPlaneOffset(base_ref, offset, reverse)
        return self._finish(
            plane, args.get("name"),
            f"Offset plane created: {offset} mm from '{args['base_plane']}'"
            f"{' (reversed)' if reverse else ''}.",
        )

    def _plane_3points(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1, ref2, ref3 = self._point_refs(
            [args["point1"], args["point2"], args["point3"]])
        plane = self._factory().AddNewPlane3Points(ref1, ref2, ref3)
        return self._finish(plane, args.get("name"), "Plane created through 3 points.")

    _MAIN_PLANES = {"xy": "PlaneXY", "yx": "PlaneXY",
                    "yz": "PlaneYZ", "zy": "PlaneYZ",
                    "zx": "PlaneZX", "xz": "PlaneZX"}

    def _plane_ref(self, spec: str) -> tuple[Any, str]:
        """``(reference, label)`` for a reference plane or a named plane element.

        A string is either one of the three main planes or the name of a planar
        element in the tree — the same two forms ``catia_create_sketch`` takes,
        so a plane built by this tool can be fed straight back in.
        """
        key = str(spec).strip().lower()
        part = self.conn.get_active_part()
        attribute = self._MAIN_PLANES.get(key)
        if attribute is not None:
            return (part.CreateReferenceFromObject(
                getattr(part.OriginElements, attribute)), f"the {key} main plane")
        return self._ref(str(spec)), f"'{spec}'"

    def _plane_angle(self, args: dict[str, Any]) -> str:
        """A datum plane rotated about an axis — ``AddNewPlaneAngle``.

        The tutorial step this exists for ("新建两个基准面，角度取 36.00°") is the
        general way to take one 1/N sector of a revolved part, and before 0.3.84
        the only substitute was a hand-computed frame: three vectors to recompute
        whenever the angle changed, and a hidden temporary element instead of a
        reusable tree node.

        Measured on B30 2026-11-09 (scripts/b30_v0384_planeangles.py,
        _final.py), because the call has one trap that costs a whole session if
        it is not known:

          * THE AXIS HAS TO LIE IN THE REFERENCE PLANE. Rotating the XY plane
            about Z is a rotation of a plane about its own normal: the plane does
            not move, and CATIA does not say "degenerate" - ``UpdateObject``
            fails with a generic E_FAIL, which reads like a bad argument. Eight
            call shapes were refused that way before the geometry was blamed
            instead of the arguments.
          * The angle is in DEGREES. 72 landed 0.0000 mm from a point at 72
            degrees on the rotated plane; 1.2566 (the same angle in radians) put
            the plane 0.1355 mm away, i.e. it was read as 1.2566 degrees.
          * ``orientation`` made no difference on that geometry (0 and 1 and -1
            all produced the same plane), so it is passed through rather than
            interpreted.
        """
        self.conn.ensure_connected()
        angle = float(args["angle"])
        if abs(angle) < 1e-9:
            raise ArgumentOutOfRange(
                f"angle must be non-zero; got {angle}. A plane rotated by 0 "
                "degrees is the reference plane itself.")
        plane_ref, plane_label = self._plane_ref(str(args["plane"]))
        axis_ref, axis_note = self._axis_ref(args["axis"], "PlaneAngle")
        orientation = int(args.get("orientation", 0))

        plane = self._factory().AddNewPlaneAngle(plane_ref, axis_ref,
                                                angle, orientation)
        try:
            reply = self._finish(
                plane, args.get("name"),
                f"Datum plane created {angle:g} degrees from {plane_label} about "
                f"the axis given{axis_note}. This is a TREE ELEMENT, so it can be "
                "referenced by later sketches and features - unlike a frame "
                "sketch, which carries no name and cannot be picked.",
            )
        except RuntimeError as error:
            raise PreconditionRejected(
                f"CATIA rejected the {angle:g}-degree plane from {plane_label} "
                f"({str(error).splitlines()[0][:120]}). The plane was removed "
                "from the tree again. The one cause measured on B30 is "
                "GEOMETRY, not the arguments: the rotation axis has to LIE IN "
                "the reference plane. Rotating a plane about its own normal "
                "does not move it, and this build answers with a generic "
                "failure rather than 'degenerate'. For the usual case - a "
                "sector of a revolved part - pass a plane and an axis that "
                "share a direction, e.g. plane='yz' with axis='z', or "
                "plane='zx' with axis='x'.",
                code="PLANE_ANGLE_REJECTED", stage="execute",
            ) from error
        remembered = self._remember_plane_angle(plane, args, angle)
        reply["message"] += remembered
        return reply

    def _remember_plane_angle(self, shape: Any, args: dict[str, Any],
                              angle: float) -> str:
        """Remember the rotation this plane was built from, so a sketch on it can
        be placed in 3D later.

        The plane's own frame cannot be read back on this build: a typeinfo dump
        of ``HybridShapePlaneAngle`` (44 members, 2026-11-09) shows
        ``GetFirstAxis`` / ``GetSecondAxis`` / ``GetPosition`` / ``GetOrigin``,
        and every one of them answers 「方法 … 失败」 because they take by-ref
        out-parameters - the same wall as ``Sketch.GetAbsoluteAxisData``. What IS
        readable is what it was built from, so that is recorded: the reference
        plane's frame rotated about this axis by this angle. Callers that publish
        coordinates check that claim against a measurement before trusting it
        (``_verify_frame``), because a reconstruction is not a reading.
        """
        base = str(args.get("plane", "")).strip().lower()
        axis = str(args.get("axis", "")).strip().lower()
        if base not in ("xy", "yz", "zx") or axis not in ORIGIN_AXIS:
            return (" The sketch-frame record for this plane is NOT available: "
                    "its reference has to be one of xy/yz/zx and its axis one of "
                    "'x'/'y'/'z' for the frame to be reconstructible, so a sketch "
                    "drawn on it will refuse to give global coordinates.")
        try:
            name = str(shape.Name)
        except Exception:  # noqa: BLE001 - no name, nothing to key on
            return ""
        store = getattr(self.conn, "datum_plane_angles", None)
        if store is None:
            store = {}
            self.conn.datum_plane_angles = store
        store[name] = {"base": base, "axis": list(ORIGIN_AXIS[axis]),
                       "angle": float(angle), "axis_name": axis}
        return (f" Its frame is recorded as the {base} plane rotated {angle:g} "
                f"degrees about {axis}, so a sketch drawn on it can be turned "
                "back into global XYZ (checked against a measurement when it is "
                "used).")

    _CLOSE_EPS = 1e-6

    @staticmethod
    def _as_xyz(spec: Any) -> list[float] | None:
        """``[x, y, z]`` as floats, or None when the point is named, not given."""
        if not isinstance(spec, (list, tuple)) or len(spec) != 3:
            return None
        try:
            return [float(value) for value in spec]
        except (TypeError, ValueError):
            return None

    #: A section file is read whole into memory, so it has a ceiling. 8 MB is
    #: roughly 400 000 points - far past any loft chain - and small enough that a
    #: wrong path pointing at a video fails in a second instead of hanging.
    _SPLINE_FILE_MAX_BYTES = 8 * 1024 * 1024
    _SPLINE_FILE_SUFFIXES = (".json", ".csv", ".txt")

    @classmethod
    def _entries_from_file(cls, path: Any) -> tuple[list[Any], str]:
        """Read ``catia_gsd_splines`` entries from a JSON or CSV file.

        Asked for by the 2026-11-13 report (P1-4): 17 sections and 380 coordinates
        had to be pasted into one tool call, and a 15-section flare body was
        1 440 more. The coordinates are the caller's own data, so the file has to
        be readable, and the FORMAT has to be stated rather than guessed - an
        ambiguous section file is exactly the kind of thing that produces a
        plausible solid with the wrong profile.

        Two formats, both reduced to the same entries list and then put through
        the same validation as inline ``entries`` (unknown keys, repeated names,
        a repeated closing point) - so nothing here can accept what the inline
        form rejects.

        JSON, either shape::

            {"entries": [{"name": "S01", "points": [[0, 0, 0], ...], "closed": true}]}
            [{"name": "S01", "points": [[0, 0, 0], ...]}]
            [[[0, 0, 0], [10, 0, 0]], ...]     # bare point lists are wrapped

        CSV, one point per row, blank line between sections, ``#`` starts a
        comment. Three columns are ``x,y,z``; four are ``name,x,y,z`` and a run of
        rows sharing a name is one section::

            # handle dome, 3 stations
            S01, 0, 0, 0
            S01, 10, 0, 0
            <blank>
            S02, 0, 0, 30
            S02, 12, 0, 30

        A section is CLOSED when its last point repeats its first, or when the
        file carries a ``# closed`` line (``# closed: false`` turns it off again).
        CSV has no boolean column, and a ring read as an open spline lofts to
        nothing - that is how this rule came to exist.
        """
        text_path = os.path.abspath(os.fspath(path))
        if not os.path.isfile(text_path):
            raise ArgumentRejected(
                f"source_file '{text_path}' does not exist. Nothing was created.",
                code="FILE_NOT_FOUND", stage="validate")
        suffix = os.path.splitext(text_path)[1].lower()
        if suffix not in cls._SPLINE_FILE_SUFFIXES:
            raise ArgumentRejected(
                f"source_file must be one of "
                f"{', '.join(cls._SPLINE_FILE_SUFFIXES)}; got '{suffix or 'no suffix'}'. "
                "Nothing was created.", code="UNSUPPORTED_FILE", stage="validate")
        size = os.path.getsize(text_path)
        if size > cls._SPLINE_FILE_MAX_BYTES:
            raise ArgumentOutOfRange(
                f"source_file is {size} bytes; the limit is "
                f"{cls._SPLINE_FILE_MAX_BYTES}. That is far more points than any "
                "section chain needs. Nothing was created.",
                code="FILE_TOO_LARGE", stage="validate")
        try:
            with open(text_path, "r", encoding="utf-8-sig") as handle:
                text = handle.read()
        except OSError as error:
            raise PreconditionRejected(
                f"source_file '{text_path}' could not be read: "
                f"{str(error).splitlines()[0][:120]}. Nothing was created.",
                code="FILE_UNREADABLE", stage="validate") from error

        if suffix == ".json":
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as error:
                raise ArgumentRejected(
                    f"source_file '{text_path}' is not valid JSON: {error.msg} at "
                    f"line {error.lineno} column {error.colno}. Nothing was created.",
                    code="BAD_FILE", stage="validate") from error
            raw = payload.get("entries") if isinstance(payload, dict) else payload
            if not isinstance(raw, list) or not raw:
                raise ArgumentRejected(
                    f"source_file '{text_path}' holds no entries: a JSON object "
                    "needs an 'entries' list, or the file must be the list itself. "
                    "Nothing was created.", code="BAD_FILE", stage="validate")

            def is_point(value: Any) -> bool:
                return (isinstance(value, (list, tuple)) and len(value) == 3
                        and all(isinstance(item, (int, float))
                                and not isinstance(item, bool) for item in value))

            # [[0,0,0],[5,0,0]] is ambiguous on its face: one section of two
            # points, or two sections of one point each. The SHAPE decides - a
            # list whose elements are all points is ONE section - so the
            # unambiguous way to write two sections is one more level of nesting.
            # Guessing the other way would turn a 12-point ring into 12 splines
            # and still answer ok.
            if all(is_point(item) for item in raw):
                return ([{"points": list(raw)}],
                        f"read 1 section from '{text_path}' (JSON, one bare point list)")
            entries: list[Any] = []
            for index, item in enumerate(raw, start=1):
                if isinstance(item, list):
                    entries.append({"points": item})
                elif isinstance(item, dict):
                    entries.append(item)
                else:
                    raise ArgumentRejected(
                        f"source_file entry {index} is {type(item).__name__}; "
                        "each entry must be an object or a bare list of points. "
                        "Nothing was created.", code="BAD_FILE", stage="validate")
            return entries, f"read {len(entries)} entries from '{text_path}' (JSON)"

        # CSV: a run of rows with the same name is one section, and a blank line
        # closes one whatever its name - so both named groups and unnamed blocks
        # work without a header deciding which mode you are in.
        #
        # CLOSED, because a section usually is and CSV has no boolean column: a
        # section whose LAST point repeats its FIRST is marked closed (catia_
        # gsd_splines then drops the repeat and says so), and a '# closed' line
        # marks every section closed without the repeat. Without one of these a
        # CSV ring builds as an OPEN spline, which lofts to nothing - measured on
        # B30 2026-11-14: three 18-point rings read as "18 point(s), open", and
        # catia_solid_loft refused the chain.
        entries = []
        file_closed = False
        current: dict[str, Any] = {"name": None, "points": []}

        def close_current() -> None:
            points = current["points"]
            if not points:
                return
            repeats = (len(points) >= 3
                       and all(abs(a - b) <= 1e-9
                               for a, b in zip(points[0], points[-1])))
            entry: dict[str, Any] = {"points": points}
            if current["name"]:
                entry["name"] = current["name"]
            if file_closed or repeats:
                entry["closed"] = True
            entries.append(entry)

        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                close_current()
                current = {"name": None, "points": []}
                continue
            if stripped.startswith("#"):
                lowered = stripped.lstrip("#").strip().lower()
                if lowered.startswith("closed"):
                    value = (lowered.split(":", 1)[1].strip()
                             if ":" in lowered else "")
                    file_closed = value not in ("false", "0", "no", "off")
                close_current()
                current = {"name": None, "points": []}
                continue
            parts = [part.strip() for part in stripped.split(",")]
            if len(parts) == 3:
                name, coords = None, parts
            elif len(parts) == 4:
                name, coords = (parts[0] or None), parts[1:]
            else:
                raise ArgumentRejected(
                    f"source_file line {lineno} has {len(parts)} column(s); a CSV "
                    "row is 'x,y,z' or 'name,x,y,z'. Nothing was created.",
                    code="BAD_FILE", stage="validate")
            try:
                point = [float(value) for value in coords]
            except ValueError as error:
                raise ArgumentRejected(
                    f"source_file line {lineno} is not numeric: {coords!r}. "
                    "Nothing was created.", code="BAD_FILE", stage="validate") from error
            if current["points"] and name and current["name"] != name:
                close_current()
                current = {"name": None, "points": []}
            if name and not current["name"]:
                current["name"] = name
            current["points"].append(point)
        close_current()
        if not entries:
            raise ArgumentRejected(
                f"source_file '{text_path}' holds no coordinate rows. Nothing was "
                "created.", code="BAD_FILE", stage="validate")
        closed_count = sum(1 for entry in entries if entry.get("closed"))
        return entries, (f"read {len(entries)} sections from '{text_path}' (CSV"
                         + (f", {closed_count} closed" if closed_count else "")
                         + ")")

    #: The keys one entry of catia_gsd_splines may carry - exactly the arguments
    #: catia_gsd_spline takes, so the batch cannot grow a private vocabulary.
    _SPLINE_ENTRY_KEYS = ("name", "points", "element", "closed", "create_points")

    def _splines(self, args: dict[str, Any]) -> str:
        """N independent splines, one per entry - the loop, with the checks.

        Asked for by the 0.3.120 acceptance report (P2-3): its 17-section handle
        dome was 17 calls and 380 hand-fed coordinates. This is not a new CATIA
        capability and does not pretend to be one: every entry goes through
        ``_spline`` itself, so a section this call accepts is a section that call
        accepts.

        Two things are deliberately NOT batched into silence:

        * a closed ring whose last point repeats the first loses that repeat (a
          closed spline already joins back), and the count is reported - a
          21-point ring silently built from 20 points is the kind of difference
          that only shows up in a volume;
        * a mid-chain refusal does not roll back. Deleting a coordinate spline
          leaves its points behind (measured on B30 2026-11-03: six points stayed
          after the spline went), so a rollback trades a named partial chain for
          unnamed clutter. The error carries what exists and what failed instead.
        """
        source = args.get("source_file")
        file_note = ""
        if source and args.get("entries"):
            raise ArgumentRejected(
                "Pass 'entries' or 'source_file', not both - which one wins would "
                "be a coin toss, and the losing one would look like it was used. "
                "Nothing was created.", code="ENTRIES_OR_FILE",
                stage="validate")
        if source:
            entries, file_note = self._entries_from_file(source)
        else:
            entries = args.get("entries")
        if not isinstance(entries, (list, tuple)) or not entries:
            raise ArgumentRejected(
                "'entries' must be a non-empty list, one object per spline: "
                "{name?, points?|element?, closed?, create_points?} - or pass "
                "'source_file' (JSON or CSV) instead. Nothing was created.",
                code="ENTRIES_REQUIRED", stage="validate")

        # EVERY ENTRY IS CHECKED BEFORE ANY CURVE IS BUILT. A typo in entry 12
        # would otherwise cost eleven splines and a partial-failure report, when
        # what the caller needs to read is which entry is wrong.
        cleaned: list[dict[str, Any]] = []
        names: set[str] = set()
        for index, entry in enumerate(entries, start=1):
            where = f"entry {index}"
            if not isinstance(entry, dict):
                raise ArgumentRejected(
                    f"{where} must be an object like "
                    '{"name": "S01", "points": [[0,0,0], ...], "closed": true}; '
                    f"got {entry!r}. Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            unknown = sorted(set(entry) - set(self._SPLINE_ENTRY_KEYS))
            if unknown:
                raise ArgumentRejected(
                    f"{where} carries key(s) {', '.join(unknown)} that "
                    "catia_gsd_splines does not take. Allowed: "
                    + ", ".join(self._SPLINE_ENTRY_KEYS)
                    + ". Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            points = entry.get("points")
            element = entry.get("element")
            if bool(points) == bool(element):
                raise ArgumentRejected(
                    f"{where} needs exactly one of 'points' or 'element'; got "
                    + ("neither" if not points and not element else "both")
                    + ". Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            closed = bool(entry.get("closed", False))
            name = entry.get("name")
            if name is not None:
                name = str(name)
                if name in names:
                    raise ArgumentRejected(
                        f"{where} reuses the name '{name}' - two elements with one "
                        "name make every later call by name ambiguous, and the "
                        "build would silently rename the second. Nothing was "
                        "created.", code="NAME_REPEATED", stage="validate")
                names.add(name)
            effective = list(points or [])
            dropped = 0
            if points and closed:
                effective, _note = self._drop_closing_point(list(points))
                dropped = len(points) - len(effective)
            if points and len(effective) < 2:
                raise ArgumentRejected(
                    f"{where} has {len(effective)} usable point(s) left; a spline "
                    "needs at least two. Nothing was created.",
                    code="BAD_ENTRY", stage="validate")
            cleaned.append({
                "index": index, "name": name, "element": element,
                "points": effective, "closed": closed,
                "create_points": bool(entry.get("create_points", False)),
                "dropped": dropped, "sent": len(points or []),
            })

        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        made: list[dict[str, Any]] = []
        failed: tuple[dict[str, Any], Exception] | None = None
        for item in cleaned:
            call: dict[str, Any] = {"closed": item["closed"],
                                    "create_points": item["create_points"]}
            if item["element"]:
                call["element"] = item["element"]
            else:
                call["points"] = item["points"]
            if item["name"]:
                call["name"] = item["name"]
            try:
                self._spline(call)
            except Exception as error:  # noqa: BLE001 - reported with the partial
                failed = (item, error)
                break
            made.append(item)

        def exists(name: str | None) -> bool | None:
            if not name:
                return None
            try:
                return part.FindObjectByName(name) is not None
            except Exception:  # noqa: BLE001 - unreadable is not "gone"
                return None

        for item in made:
            item["in_tree"] = exists(item["name"])

        def describe(item: dict[str, Any]) -> str:
            shape = "closed" if item["closed"] else "open"
            if item["points"]:
                body = f"{len(item['points'])} point(s), {shape}"
            else:
                body = f"from '{item['element']}', {shape}"
            label = f"'{item['name']}'" if item["name"] else f"entry {item['index']}"
            return f"{label} ({body})"

        listing = ", ".join(describe(item) for item in made)
        verified = [item for item in made if item.get("in_tree")]
        missing = [item for item in made if item.get("in_tree") is False]
        checks = (
            f" All {len(verified)} are in the tree by name after the update."
            if made and len(verified) == len(made) else
            f" {len(verified)} of {len(made)} could be found in the tree by name"
            + (f"; MISSING: {', '.join(describe(item) for item in missing)}"
               if missing else
               "; the rest have no name to look up, so their presence was not "
               "verified"))
        dropped = sum(item["dropped"] for item in made)
        drop_note = (
            f" {dropped} closing point(s) that repeated their first point were "
            "dropped - a closed spline already joins back to its start, and the "
            "repeat makes CATIA refuse the whole curve." if dropped else "")
        points_note = ""
        if any(item["points"] for item in made) and not any(
                item["create_points"] for item in made):
            points_note = (" Coordinates did not become tree elements: each spline "
                           "references its points and the part saves them, but the "
                           "set lists one element per curve (create_points=true "
                           "changes that per entry). Because they are NOT tree "
                           "features, deleting the spline later leaves nothing "
                           "behind - measured on B30 2026-11-16, six coordinates, "
                           "one element, and 0 after the curve was deleted - so "
                           "cascade=true has nothing to remove in this case.")

        if failed is not None:
            item, error = failed
            code = getattr(error, "code", "") or "SPLINE_FAILED"
            raise CodedError(
                f"Built {len(made)} of {len(cleaned)} spline(s): {listing or 'none'}"
                f".{checks} Entry {item['index']}"
                + (f" ('{item['name']}')" if item["name"] else "")
                + f" was refused: {str(error).splitlines()[0][:220]} "
                "NOTHING WAS ROLLED BACK, on purpose: deleting a coordinate spline "
                "leaves its points behind (measured on B30 2026-11-03, six points "
                "after the spline went), so the curves that exist are kept and "
                "named. Fix that entry and call again for it, or remove the built "
                "ones with catia_delete_feature.",
                code="SPLINES_PARTIAL", stage="execute", modified=bool(made),
                data={"created": [item["name"] or item["index"] for item in made],
                      "failed_entry": item["index"],
                      "failed_name": item["name"],
                      "failed_code": code},
                next_actions=[
                    "Fix the named entry and pass it alone (one entry is a legal "
                    "list), then continue with the rest",
                    "Or delete the built curves by name with catia_delete_feature "
                    "before rebuilding the chain from scratch",
                ]) from error

        msg = (
            (file_note + ". " if file_note else "")
            + f"Built {len(made)} spline(s) in one call: {listing}.{checks}"
            f"{drop_note}{points_note} NEXT: catia_solid_loft(sections=[...]) takes "
            "them as the section chain.")
        return success_result(
            "catia_gsd_splines",
            msg,
            data={"count": len(made), "splines": [item.get("name") for item in made]},
            modified=True,
        )

    def _drop_closing_point(self, points: list[Any]) -> tuple[list[Any], str]:
        """Remove a trailing repeat of the first point from a CLOSED spline.

        Closing a ring is the intuitive thing to do and it is wrong here: the
        spline's own ``SetClosing(1)`` already joins the last point to the
        first, so repeating the start makes the curve pass through one point
        twice and CATIA refuses the WHOLE spline. It does not say "duplicate
        point" either - it raises a generic invalid-parameter error, which
        reads like "your coordinates are bad" and sends you counting decimals
        (reported 2026-11-04: a hand-built ten-point section, written the
        obvious way, was rejected until the repeat came out).
        """
        if len(points) < 4:
            return points, ""
        first = self._as_xyz(points[0])
        last = self._as_xyz(points[-1])
        if first is None or last is None:
            return points, ""
        if max(abs(a - b) for a, b in zip(first, last)) > self._CLOSE_EPS:
            return points, ""
        kept = list(points[:-1])
        return kept, (
            f" The last point you gave repeats the first to within "
            f"{self._CLOSE_EPS:g} mm and was dropped: a closed spline already "
            f"joins back to its start, and keeping the repeat makes CATIA refuse "
            f"the whole spline. {len(points)} points in, {len(kept)} on the curve."
        )

    def _spline(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        element = args.get("element")
        closed = bool(args.get("closed", False))
        # Coordinates become Point FEATURES by default when the caller asks for
        # it, and tree-less otherwise. See _point_refs for the save/reopen
        # measurement that makes the default safe.
        in_tree = bool(args.get("create_points", False))
        self._coordinate_points = 0

        if element and args.get("points"):
            raise ArgumentRejected(
                "Pass either 'points' or 'element', not both: 'element' takes the "
                "corners of a sketch this server drew, 'points' takes them from you."
            )
        if element:
            coords, note = self._outline_points(str(element), closed)
            refs = self._point_refs(coords, in_tree)
            count = len(coords)
        else:
            points = args.get("points")
            if not points:
                raise ArgumentRejected(
                    "catia_gsd_spline needs 'points' (element names or [x, y, z]) "
                    "or 'element' (a sketch whose outline this server drew)."
                )
            closing_note = ""
            if closed:
                points, closing_note = self._drop_closing_point(points)
            refs = self._point_refs(points, in_tree)
            count = len(points)
            note = closing_note

        spline = self._factory().AddNewSpline()
        for ref in refs:
            spline.AddPoint(ref)
        if closed:
            spline.SetClosing(1)

        # A spline holds REFERENCES to points. With create_points=false those
        # points are objects the part saves but does not list, which is the
        # difference between "one sweep" and a geometrical set holding 636
        # elements that takes 21+ minutes to delete one by one (reported
        # 2026-11-03 across two rounds, with 636 points for ten sections).
        created = self._coordinate_points
        if created and in_tree:
            points_note = (
                f" {created} of them were coordinate lists, and each one is a separate "
                f"Point feature in the geometrical set (create_points=true): expect "
                f"{created} extra tree elements."
            )
        elif created:
            points_note = (
                f" {created} of them were coordinate lists and did NOT become tree "
                f"elements: the spline references them and the part saves them, but "
                f"the geometrical set lists one element (this spline). Pass "
                f"create_points=true if you want the Point features visible."
            )
        else:
            points_note = ""
        text = self._finish(
            spline, args.get("name"),
            f"3D spline created through {count} points"
            f"{' (closed)' if closed else ''}.{note}{points_note}",
        )
        # 0.3.204 (2026-12-23 report A1): remember whether a CLOSED spline's
        # through-point loop is convex, so an extrusion of it can be flagged at
        # split time. CATIA offers no reverse dependency query, so the creator
        # is the only one that knows which spline an extrusion came from.
        if closed:
            sample = coords if element else points
            self._note_gsd_shape(
                self._result_element_name(text, args.get("name")),
                {"kind": "spline", "closed": True,
                 "convex": self._closed_points_convex(sample),
                 "point_count": count})

        # AFTER the build, because the measurement is taken against the finished
        # curve: midpoints of the ORIGINAL sides, which is where an interpolating
        # spline bulges, plus three corners it must pass through (the calibration
        # reading). Only for 'element' - a caller who typed 'points' already knows
        # what they typed.
        if (element and closed and len(coords) >= 3
                and args.get("deviation", True)):
            midpoints, calibration = fidelity.outline_probes(coords)
            try:
                summary = fidelity.probe_points(self.conn, spline, midpoints,
                                                calibration)
            except Exception as error:  # noqa: BLE001 - reported, not raised
                summary = {"error": str(error).splitlines()[0][:140],
                           "samples": 0}
            text["message"] += fidelity.deviation_sentence(
                summary,
                remedy="pass the corners as 'points' and measure them yourself")
        return text

    # Matching tolerance when chaining a sketch's lines back into a loop.
    # The recorded numbers are the caller's own, so they agree exactly; the
    # slack is for CATIA snapping a typed endpoint onto an existing point.
    _LOOP_TOL = 1e-3

    def _outline_points(self, name: str, closed: bool
                        ) -> tuple[list[list[float]], str]:
        """Global coordinates of a sketch's outline corners, in loop order.

        Exists because a loft section is ONE curve and a polygon outline is
        several: ``catia_sketch_rectangle`` is four curves, so it cannot be
        lofted, and neither can the Extract of it (measured on B30 2026-10-25).
        The way through is a curve through the same corners, which needs their
        coordinates - and a sketch cannot give them back, because a CATIA
        Point2D exposes no readable X/Y through automation. So the corners come
        from what this server drew, and the sketch's placement turns them into
        global XYZ.
        """
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001 - no document, no record either
            document = "?"
        # A rebuild records the outline under the NEW name and keeps the old
        # record, so both keys can hit; the alias covers the case where only the
        # new one does (reported 2026-10-28: gsd_spline(element='草图.2') said
        # "No outline recorded" while pad and get_geometry both resolved it).
        alias = self._sketch_alias(name)
        recorded = outlines.get(f"{document}::{name}")
        if not recorded and alias and alias != name:
            recorded = outlines.get(f"{document}::{alias}")
        if not recorded:
            raise ArgumentRejected(
                f"No outline recorded for sketch '{name}' in '{document}'. This "
                "server remembers the outlines it drew in THIS session and THIS "
                "document - reopening a file does not restore them, and a sketch "
                "drawn in CATIA's own UI never had one. Pass the corners as "
                "'points' instead, or draw the outline again in this session. "
                "(Falling back to the sketch's own geometry is not possible: a "
                "CATIA Point2D exposes no readable X/Y through automation, which "
                "is why the numbers are remembered at drawing time.)"
                + (f" ('{name}' was re-created as '{alias}' after a rollback; no "
                   "outline was recorded for either name.)" if alias else "")
            )
        if not self._sketch_exists(name):
            raise ArgumentRejected(
                f"Sketch '{name}' is not in '{document}', although this session "
                "drew an outline under that name - the sketch was renamed or "
                "deleted. Run catia_list_features and read its 'sketches' array "
                "(each entry lists the aliases a rebuild gave it), or pass "
                "'points'."
                + (f" '{name}' was re-created as '{alias}', which is not in the "
                   "tree either." if alias and alias != name else "")
            )
        placement = recorded.get("placement")
        if not placement:
            raise ArgumentRejected(
                f"'{name}' has no recorded frame here, so its 2D coordinates "
                "cannot be turned into global XYZ. This covers three cases and "
                "they need different answers: (a) the sketch sits on a FACE - "
                "the frame of a face cannot be read back on this build, so "
                "rebuild on an offset datum plane; (b) the sketch sits on a datum "
                "plane BY NAME (catia_gsd_plane_offset / _plane_angle / "
                "_3points and so on) - the plane exists and is correct, but this "
                "server only carries a frame for the three main planes, and "
                "CATIA's own Sketch.GetAbsoluteAxisData needs an out-array that "
                "pywin32's late binding cannot deliver (the same wall as "
                "Measurable.GetPoint). One exception since 0.3.87: a plane built "
                "by catia_gsd_plane_angle IN THIS SESSION does carry a frame, "
                "reconstructed from its rotation (reference plane xy/yz/zx plus "
                "axis 'x'/'y'/'z') and checked against a measured distance before "
                "any coordinate is handed over; a plane that came from disk, or "
                "one rotated about a NAMED element, still has none. (c) the sketch "
                "was made in an earlier session, when nothing was recorded. "
                "WHAT TO DO INSTEAD for (b): the placement is checkable without "
                "reading it back - catia_measure_distance between the copy and "
                "the original equals the chord between the two support planes, "
                "which is computable (a copy onto a plane rotated by A degrees "
                "moves a point at radius r by 2*r*sin(A/2); measured 2026-11-09: "
                "7.0534 mm against 7.053 for r=6 at 72 degrees). Or pass the "
                "corners as 'points' explicitly, which needs no frame at all."
            )

        try:
            loop = self._chain_outline(recorded.get("elements") or [], name)
        except ArgumentRejected as error:
            # A sketch that already holds a SPLINE is one curve, so wrapping it
            # in a 3D spline is refused - correctly, and that refusal used to be
            # the end of the road: gsd_spline(element=...) was the only readback
            # this server had, and the tutorial's sections are exactly the
            # single-spline sketches. The frame is already reconstructed by this
            # point, so hand the coordinates over WITH the refusal instead of
            # keeping them to ourselves (2026-11-09 report, §4.1).
            world = self._recorded_spline_points(recorded, placement)
            if not world:
                raise
            listed = "; ".join("(%g, %g, %g)" % tuple(round(c, 4) for c in point)
                               for point in world[:8])
            more = (f" and {len(world) - 8} more" if len(world) > 8 else "")
            raise ArgumentRejected(
                f"{error} Its points, in global XYZ, so the placement can be "
                f"checked without building anything: {listed}{more} mm "
                f"(frame{self._placement_note(placement)}). Nothing was created."
                + self._verify_frame(name, max(world, key=lambda p: sum(c * c
                                                                      for c in p)),
                                     placement)
            ) from None
        if len(loop) < 2:
            raise ArgumentRejected(
                f"'{name}' holds {len(loop)} usable corner(s); a spline needs at "
                "least 2."
            )
        coords = [self._to_global(placement, u, v) for u, v in loop]
        label = (f"'{name}'" if not alias or alias == name
                 else f"'{name}' (rebuilt as '{alias}')")
        listed = "; ".join(
            "(%g, %g, %g)" % tuple(round(c, 4) for c in point)
            for point in (coords if len(coords) <= 3 else [coords[0], coords[-1]]))
        return coords, (f" Corners taken from sketch {label}"
                        f"{self._placement_note(placement)}: {listed} mm."
                        + self._verify_frame(name, self._far_corner(coords),
                                             placement))

    @staticmethod
    def _far_corner(coords: list[list[float]]) -> list[float]:
        """The corner FARTHEST from the plane's origin.

        This is the point the frame check probes with, and it has to be that one:
        the first corner of most profiles is the sketch origin, which lies on any
        sketch through it - a probe there would answer 0.0000 mm for a frame that
        is wrong by 90 degrees, which is exactly the failure the check exists to
        catch.
        """
        return max(coords, key=lambda point: sum(c * c for c in point))

    def _recorded_spline_points(self, recorded: dict[str, Any],
                                placement: dict[str, Any]) -> list[list[float]]:
        """Every control point of a recorded spline, in global XYZ."""
        for element in recorded.get("elements") or []:
            if str(element.get("kind")) != "spline":
                continue
            points = []
            for pair in element.get("pts") or []:
                try:
                    points.append(self._to_global(placement, float(pair[0]),
                                                  float(pair[1])))
                except (IndexError, TypeError, ValueError):
                    continue
            if points:
                return points
        return []

    @staticmethod
    def _placement_note(placement: dict[str, Any]) -> str:
        """How the frame was obtained, in the caller's terms."""
        base = str(placement.get("base") or "xy").lower()
        if base == "frame":
            derived = placement.get("derived")
            return (f" in the frame of {derived}" if derived
                    else " in the frame it was drawn in")
        return (f" in {base} plane order, "
                f"z={float(placement.get('distance') or 0.0):g}")

    def _verify_frame(self, name: str, point: list[float],
                      placement: dict[str, Any]) -> str:
        """Check a RECONSTRUCTED sketch frame against CATIA before trusting it.

        A frame taken from the plane's construction arguments is a claim about
        where CATIA put the sketch, and a wrong claim does not error - it puts
        every coordinate in the wrong place. So one corner is turned into a real
        point element at the position the frame predicts, and the distance from
        that point to the sketch itself is measured: on a correct frame it is
        0.0000 mm, because that point IS on the sketch.

        Only reconstructed frames are checked (a datum plane's frame is measured,
        not derived), the answer is cached on the placement, and the probe point
        is deleted again either way.
        """
        if not placement.get("derived"):
            return ""
        cached = placement.get("verified")
        if isinstance(cached, str):
            return cached
        part = self.conn.get_active_part()
        probe = None
        gap: float | None = None
        try:
            sketch = part.FindObjectByName(str(name))
            if sketch is None:
                return ""
            sketch_ref = part.CreateReferenceFromObject(sketch)
            probe = self._factory().AddNewPointCoord(float(point[0]),
                                                     float(point[1]),
                                                     float(point[2]))
            self._get_geoset().AppendHybridShape(probe)
            part.UpdateObject(probe)
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            gap = float(spa.GetMeasurable(
                part.CreateReferenceFromObject(probe)).GetMinimumDistance(sketch_ref))
        except Exception:  # noqa: BLE001 - an unchecked frame says so
            gap = None
        finally:
            if probe is not None:
                self._drop_element(probe)
        if gap is None:
            note = (" The frame was reconstructed from the plane's construction "
                    "(this build cannot read it back) and could not be checked "
                    "here - if the placement matters, measure the result.")
        elif gap > 0.01:
            raise PreconditionRejected(
                f"The frame recorded for '{name}' does not match the sketch: a "
                f"probe point placed where that frame predicts one corner lies "
                f"{gap:.4f} mm from the sketch itself, and on a correct frame it "
                "would be 0.0000 mm (the point would BE on the sketch). Nothing "
                "was changed - the probe point has been deleted again. The frame "
                "is reconstructed from the datum plane's rotation arguments, so "
                "this means this build oriented the sketch differently from the "
                "reconstruction. Pass the corners as 'points' explicitly, or call "
                "catia_measure_distance between the sketch and a known reference.",
                code="SKETCH_FRAME_MISMATCH", stage="validate", modified=False,
            )
        else:
            note = (f" The frame was reconstructed from the plane's construction "
                    f"(this build cannot read it back) and CHECKED: a probe point "
                    f"placed at the predicted position of one corner lies "
                    f"{gap:.4f} mm from the sketch itself.")
        placement["verified"] = note
        return note

    def _sketch_exists(self, name: str) -> bool:
        """Whether the active part still holds a sketch by that name.

        Cheap guard against a record outliving its sketch: the outline is keyed
        by document and name, and CATIA renumbers sketches when one is deleted,
        so a hit in memory is not proof that the sketch is still there.

        A rebuilt sketch is in the tree under a new name with the old one aliased
        to it, so "by that name" has to mean the same thing here as it means in
        `catia_pad` - otherwise this guard turned a live sketch into
        "the sketch was renamed or deleted" (reported 2026-10-28).
        """
        wanted = {name}
        alias = self._sketch_alias(name)
        if alias:
            wanted.add(alias)
        try:
            body = self.conn.get_active_part_body()
            sketches = body.Sketches
            for i in range(1, sketches.Count + 1):
                if str(sketches.Item(i).Name) in wanted:
                    return True
        except Exception:  # noqa: BLE001 - cannot check, do not block the call
            return True
        return False

    def _chain_outline(self, elements: list[dict[str, Any]],
                       name: str) -> list[list[float]]:
        """Order a sketch's drawn elements into one loop of 2D corners."""
        kinds = {str(e.get("kind")) for e in elements}
        if kinds == {"rectangle"} and len(elements) == 1:
            e = elements[0]
            x1, y1, x2, y2 = (float(e["x1"]), float(e["y1"]),
                              float(e["x2"]), float(e["y2"]))
            return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
        if kinds == {"line"}:
            return self._chain_lines(elements, name)

        already = kinds & {"circle", "arc"}
        if already:
            raise ArgumentRejected(
                f"'{name}' holds a {sorted(already)[0]}, which is already ONE "
                "curve - pass the sketch itself as the loft section; it needs no "
                "3D spline."
            )
        if "spline" in kinds:
            raise ArgumentRejected(
                f"'{name}' already holds a spline, which is one curve: pass the "
                "sketch itself as the section instead of wrapping it in a 3D "
                "spline."
            )
        raise ArgumentRejected(
            f"Cannot turn '{name}' into a corner list: it holds "
            f"{sorted(kinds) or 'nothing'}. Only a rectangle or a chain of lines "
            "is supported; pass 'points' for anything else."
        )

    def _chain_lines(self, elements: list[dict[str, Any]], name: str
                     ) -> list[list[float]]:
        """Walk a set of drawn lines into one ordered loop (reversing as needed)."""
        tol = self._LOOP_TOL

        def near(a: list[float], b: list[float]) -> bool:
            return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol

        remaining = []
        for e in elements:
            remaining.append([[float(e["x1"]), float(e["y1"])],
                              [float(e["x2"]), float(e["y2"])]])
        first = remaining.pop(0)
        loop = [first[0], first[1]]
        while remaining:
            tail = loop[-1]
            for index, seg in enumerate(remaining):
                if near(seg[0], tail):
                    loop.append(seg[1])
                elif near(seg[1], tail):
                    loop.append(seg[0])
                else:
                    continue
                remaining.pop(index)
                break
            else:
                raise ArgumentRejected(
                    f"The lines in '{name}' do not form one chain: after "
                    f"{len(loop)} corner(s) nothing continues from "
                    f"({tail[0]:g}, {tail[1]:g}). Draw them end to end, or pass "
                    "'points' in the order you want the spline to run."
                )
        if len(loop) > 2 and near(loop[0], loop[-1]):
            loop.pop()          # a closed polygon: the spline closes it
        return loop

    @staticmethod
    def _to_global(placement: dict[str, Any], u: float, v: float) -> list[float]:
        """Sketch (u, v) to global XYZ, per the plane it was drawn on.

        Measured on B30 2026-10-25: a 20 x 6 rectangle on each datum plane at
        offset 25 padded to the box xy -> (0..20, 0..6, 25), yz -> (25, 0..20,
        0..6), zx -> (0..6, 25, 0..20). So zx maps u to Z and v to X, which is
        the mapping everybody gets wrong once - the table now lives in
        catia_mcp.sketch_frames so this side and the sketcher cannot drift.
        """
        mapped = point_world(placement, u, v)
        if mapped is not None:
            return mapped
        return [float(u), float(v), float(placement.get("distance") or 0.0)]

    def _circle(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        center_ref = self._point_ref(args["center"])
        support_ref = self._ref(args["support_plane"])
        radius = args["radius"]
        start_a = args.get("start_angle")
        end_a = args.get("end_angle")

        if start_a is not None and end_a is not None:
            circle = self._factory().AddNewCircleCtrRadWithAngles(
                center_ref, support_ref, False, radius, float(start_a), float(end_a)
            )
            desc = (
                f"3D arc created: radius {radius} mm "
                f"({float(start_a):g}..{float(end_a):g} deg) on '{args['support_plane']}'."
            )
        else:
            # AddNewCircleCtrRad(center, support, geodesic, radius); limitation 1 = whole circle
            circle = self._factory().AddNewCircleCtrRad(center_ref, support_ref, False, radius)
            circle.SetLimitation(1)
            desc = f"3D circle created: radius {radius} mm on '{args['support_plane']}'."

        return self._finish(circle, args.get("name"), desc)

    def _sketch_outline_length_mm(
            self, element_name: str) -> tuple[float, int, int] | None:
        """Length of a SKETCH's outline, measured element by element.

        A sketch has no measurable ``Length`` of its own - ``GetMeasurable`` on a
        sketch raises on B30 (2026-11-10) - and the session record only exists
        for a sketch THIS server drew. So a sketch that came back with a
        reopened file used to answer "I cannot tell you", and the projection's
        completeness check quietly did nothing in exactly the case users hit
        (reopen yesterday's part and keep working) - reported 2026-11-11.

        The curves INSIDE the sketch can be measured one at a time. Measured on
        B30 2026-11-11, all against hand values: a 40x10 rectangle (100.000)
        read 100.0000 from four lines; a circle r=10 read 62.8319
        (2*pi*r=62.8319); a 90-degree arc r=10 read 15.7080; an open 4-point
        spline read 73.7960; a closed spline through a 30x20 rectangle read
        113.760. The absolute axis and the points refused, and a CONSTRUCTION
        line measured 10.000 but is excluded here because it is not part of the
        outline.

        Returns ``(total, curves_read, curves_unread)``, or None when the part
        holds no such sketch. ``curves_unread`` is not cosmetic: an unread curve
        makes the total a LOWER bound, which makes the projected share an UPPER
        bound - the direction that hides a fragment - so the caller must not
        present the ratio as exact when this is non-zero.
        """
        part = self.conn.get_active_part()
        try:
            sketch = part.FindObjectByName(str(element_name))
        except Exception:  # noqa: BLE001 - an unresolvable name is not a sketch
            return None
        if sketch is None or not hasattr(sketch, "GeometricElements"):
            return None
        try:
            count = int(sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001
            return None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001
            return None
        total = 0.0
        read = unread = 0
        for index in range(1, count + 1):
            try:
                element = sketch.GeometricElements.Item(index)
            except Exception:  # noqa: BLE001 - skip what will not be read
                continue
            # A CURVE ANSWERS StartPoint/EndPoint AND A POINT DOES NOT - measured
            # 2026-11-11 on a sketch holding a line, a circle, an arc and a
            # spline: all four curves answered both, the absolute axis and the
            # four spline control points answered neither. A CLOSED spline
            # answers them too, so this is not a test for "open".
            try:
                element.StartPoint
                element.EndPoint
            except Exception:  # noqa: BLE001 - axis or point: not the outline
                continue
            try:
                if element.Construction:
                    continue
            except Exception:  # noqa: BLE001 - unknown reads as "count it"
                pass
            try:
                reference = part.CreateReferenceFromObject(element)
                total += float(spa.GetMeasurable(reference).Length)
                read += 1
            except Exception:  # noqa: BLE001 - told, not hidden
                unread += 1
        return (total, read, unread) if read else None

    def _source_length_mm(
            self, element_name: str) -> tuple[float | None, str, bool]:
        """Length of the element being projected, where it came from, and whether
        it is exact.

        Three sources, in the order that trusts the model most:

        1. the element measures directly (a GSD curve, a line) - exact;
        2. the element is a SKETCH, and its own curves measure one by one -
           exact only when every curve answered (``exact`` False otherwise: the
           sum is then a lower bound and the share an upper bound);
        3. the coordinates this session recorded while drawing it - exact, but
           only for a sketch drawn here, which is the case the 2026-11-11 report
           showed to be the RARE one in real use.

        None (and ``exact`` False) when none of them answers. Never a guess.
        """
        name = str(element_name)
        try:
            reference = self._ref(name)
        except Exception:  # noqa: BLE001 - not resolvable here; the call reports it
            reference = None
        if reference is not None:
            length = self._curve_length_mm(reference)
            if length is not None:
                return length, "measured on the curve itself", True
        measured = self._sketch_outline_length_mm(name)
        if measured is not None:
            total, read, unread = measured
            if total > 0:
                where = ("measured on the sketch's %d curve%s"
                         % (read, "" if read == 1 else "s"))
                return total, where, unread == 0
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            return None, "", False
        outlines = getattr(self.conn, "sketch_outlines", None) or {}
        record = outlines.get(f"{document}::{name}") or {}
        total = 0.0
        found = False
        for element in record.get("elements") or []:
            kind = str(element.get("kind"))
            try:
                if kind == "line":
                    total += math.hypot(float(element["x2"]) - float(element["x1"]),
                                        float(element["y2"]) - float(element["y1"]))
                    found = True
                elif kind == "circle":
                    total += 2.0 * math.pi * float(element["radius"])
                    found = True
            except (KeyError, TypeError, ValueError):
                continue
        return ((total, "the outline this session drew", True)
                if found and total > 0 else (None, "", False))

    def _project(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        elem_ref = self._ref(args["element"])
        support_ref = self._ref(args["support"])

        # TWO PASSES, AND THE FIRST ONE IS THROWN AWAY. Measured on B30
        # 2026-11-11, eight projections in a row in one document, same source and
        # same target (probe L):
        #
        #   a sketch, 8 times   2.200 / 32.111 / 32.111 ... 32.111 mm
        #   a copy,   8 times   2.316 / 2.316 ... 2.316 mm
        #   copy after the sketch was projected: 29.951 mm, all eight
        #
        # So the FIRST projection in a document is a fragment and every later one
        # repeats its value - the second pass is not "warming up", it is the
        # answer. Eight repeats is what makes that a rule rather than a lucky
        # sample: three separate runs of the two-call experiment had disagreed,
        # because a probe run of eight is the only shape that shows the plateau.
        #
        # A translated copy is the exception: it stays at its fragment value even
        # after eight tries, and only becomes usable once the SKETCH it came from
        # has been projected. That is why the warning below now tells callers not
        # to reach for catia_gsd_translate - 0.3.100 suggested exactly that, and
        # measured, it makes the curve worse, not better.
        #
        # The probe goes through _completed (InWorkObject, update, refresh) and
        # the source is measured BEFORE the second pass: a hand-rolled
        # UpdateObject with the measurement afterwards produced 2.200 mm twice
        # (probe J, 2026-11-11). Both are kept because they are the version that
        # was measured to work, not because the mechanism is understood.
        probe = None
        probe_name = ""
        probe_length: float | None = None
        part = None
        try:
            factory = self._factory()
            geoset = self._get_geoset()
            part = self.conn.get_active_part()
            probe = factory.AddNewProject(elem_ref, support_ref)
            geoset.AppendHybridShape(probe)
            probe_name = str(getattr(probe, "Name", "") or "")
            try:
                self._completed(probe, None, "", geoset)
                probe_length = self._curve_length_mm(
                    part.CreateReferenceFromObject(probe))
            except Exception:  # noqa: BLE001 - a probe, not the call itself
                pass
            source, origin, exact = self._source_length_mm(str(args["element"]))
            projection = factory.AddNewProject(elem_ref, support_ref)
            reply = self._finish(
                projection, args.get("name"),
                f"Projection of '{args['element']}' onto '{args['support']}' "
                "created.",
            )
            # HOW MUCH OF IT LANDED. A projection that keeps 6 % of the element
            # is not a projection, it is a fragment - and every downstream tool
            # measures THAT fragment: engrave sweeps a tube along it, split cuts
            # with it, fill closes with it. Measured on the 2026-11-10 bottle
            # report: a 63.96 mm glyph outline onto a lofted bottle face gave a
            # 4.000 mm curve, distance-to-face 0.0000 mm (a MINIMUM, so it only
            # says "touches somewhere"), and catia_surface_engrave then found no
            # material - correctly, because the tube was 4 mm long.
            part = self.conn.get_active_part()
            try:
                projected = self._curve_length_mm(
                    part.CreateReferenceFromObject(projection))
            except Exception:  # noqa: BLE001 - an unreadable length is not 0 mm
                projected = None
            probe_gone = self._drop_probe(part, probe, probe_name)
            passes = ""
            if probe_length is not None and projected is not None:
                if probe_length < projected * 0.95:
                    passes = (f" This call projected TWICE and kept the second: "
                              f"the first pass measured {probe_length:.3f} mm, the "
                              f"second {projected:.3f} mm. Measured on B30 "
                              "2026-11-11 over eight projections of one sketch: "
                              "2.200 mm, then 32.111 mm eight times - the first "
                              "projection in a document is a fragment and every "
                              "later one repeats the real value.")
                else:
                    passes = (" Both passes of this projection measured the same, "
                              f"{probe_length:.3f} mm.")
            if not probe_gone:
                passes += (" NOTE: the first pass could not be removed again and "
                           "may still be in the tree - delete the shorter of the "
                           "two if you see it.")
            warning = ""
            if projected is None:
                warning = (" WARNING: COMPLETENESS UNKNOWN - the projection's own "
                           "length could not be measured. ")
                note = (" This call cannot say how much of the element landed, and "
                        "everything downstream uses THIS curve: catia_surface_engrave "
                        "sweeps a tube along it and finds no material when it is only "
                        "a fragment. Measure it against the support before relying "
                        "on it.")
            else:
                note = f" MEASURED: the projected curve is {projected:.3f} mm long"
                if source and exact:
                    share = projected / source * 100.0
                    note += (f", {share:.1f} % of the {source:.3f} mm it was "
                             f"projected from ({origin}).")
                    if share < _PROJECT_FRAGMENT_SHARE:
                        # BEFORE the success sentence, because a caller that
                        # reads the first line and stops would otherwise take
                        # "created" for "usable" - which is what happened in the
                        # 2026-11-10 report.
                        warning = (" WARNING: ONLY PART OF THE ELEMENT LANDED - "
                                   f"{share:.1f} % of it. ")
                        note += (" A projection lands only where the support "
                                 "faces the element, and on a curved support most "
                                 "of an outline can miss it entirely. Downstream "
                                 "tools use THIS curve, not the one you drew: "
                                 "catia_surface_engrave sweeps a tube along it and "
                                 "will then find no material, and the 0.0000 mm "
                                 "distance is a MINIMUM, so it only says the "
                                 "fragment touches. Do NOT reach for "
                                 "catia_gsd_translate here: measured on B30 "
                                 "2026-11-11, projecting a translated COPY of a "
                                 "sketch landed 3.5 % of it while the sketch itself "
                                 "landed 48.2 % on the same face, and the copy "
                                 "stayed a fragment through eight tries. 0.3.100 "
                                 "suggested moving the element closer, and that was "
                                 "measured to make the curve worse. Project the "
                                 "SKETCH onto the face, or onto a surface that "
                                 "wraps the target more fully.")
                elif source:
                    # SOME of the element's curves answered and some did not, so
                    # the total is a LOWER bound - which makes this share an
                    # UPPER bound. The direction matters: a share that is too
                    # high HIDES a fragment, so it cannot be reported as a
                    # measurement, only as a ceiling.
                    share = projected / source * 100.0
                    warning = (" WARNING: COMPLETENESS UNKNOWN - at most "
                               f"{share:.1f} % of the element landed. ")
                    note += (f", at most {share:.1f} % of the {source:.3f} mm in "
                             f"the parts of it that could be measured ({origin}); "
                             "a curve that would not answer makes that source a "
                             "LOWER bound, so the real share can be smaller and the "
                             "fragment bigger. Everything downstream uses THIS "
                             "curve, not the one you drew - catia_surface_engrave "
                             "sweeps a tube along it and finds no material when it "
                             "is a fragment. Measure the projected curve against "
                             "the support, or reproject from an element whose "
                             "length this server can read (a GSD curve), before "
                             "relying on the groove.")
                else:
                    warning = (" WARNING: COMPLETENESS UNKNOWN - the element's own "
                               "length could not be read at all. ")
                    note += (" This call therefore cannot say how much of the "
                             "element landed: a sketch has no measurable Length of "
                             "its own, none of the curves inside it answered, and "
                             "this session did not draw it. Everything downstream "
                             "uses THIS curve - catia_surface_engrave sweeps a tube "
                             "along it and finds no material when it is a "
                             "fragment - so check the groove's depth and length in "
                             "its reply rather than assuming the whole element "
                             "landed.")
            reply["message"] = warning + reply["message"] + note + passes
            return reply

        except Exception as error:  # noqa: BLE001 - the diagnostic is the point
            # Whatever went wrong the probe must not survive it, including a
            # failure before the second pass was even attempted.
            if probe is not None and part is not None:
                self._drop_probe(part, probe, probe_name)
            # A PROJECTION RUNS ALONG THE SUPPORT'S NORMAL, AND A PLANAR ELEMENT
            # NEEDS A SUPPORT THAT CROSSES IT AT AN ANGLE (0.3.97). The first
            # draft of this message blamed the PARALLEL case only - which the
            # audit then disproved in one run: the same rectangle failed onto
            # 'yz' and 'zx' too. Measured on B30 2026-11-10, 40x40 rectangle on
            # an XY plane offset 40 mm: xy FAIL, yz FAIL, zx FAIL, the block's
            # own top face FAIL, a plane tilted 45 deg about X OK. Parallel
            # collapses the curve to a point, perpendicular collapses it to a
            # line, and CATIA reports both as 方法 UpdateObject 失败.
            gap = self._cutter_gap(support_ref, elem_ref)
            measured = (
                f"Measured after the refusal: '{args['element']}' is {gap:.4f} mm "
                f"from '{args['support']}' at its closest point."
                if gap is not None else
                "The distance could not be measured after the refusal (once an "
                "update fails, new elements in that document refuse to update too "
                "- measured 2026-11-09)."
            )
            raise PreconditionRejected(
                f"CATIA created the projection of '{args['element']}' onto "
                f"'{args['support']}' and then refused it at update. A projection "
                "runs along ONE normal of the support, so the support has to be a "
                "surface or a plane. Measured on B30 2026-11-12, one document, one "
                "40x40 sketch, four supports: the face the sketch LIES ON (0.0000 mm "
                "away) took it at 100 %, that same face EXTRACTED as a SURFACE at "
                "100 %, a plane PARALLEL to the sketch at 100 %, and one of that "
                "face's edges EXTRACTED as a CURVE was refused - the only refusal "
                "of the four. So COPLANAR and PARALLEL are not what fails: an "
                "earlier note (2026-11-10) said they were, and these four cells "
                "could not reproduce it. If the support is a curve, project onto "
                "the surface it belongs to, or put the points on that face directly "
                "with catia_curve_on_surface. " + measured +
                " Nothing this call created was left behind.",
                code="PROJECT_FAILED", stage="execute", modified=False,
                next_actions=[
                    "CHECK THE SUPPORT'S KIND BEFORE ANYTHING ELSE. A surface or a "
                    "plane is accepted even when it is COPLANAR with the element: "
                    "measured 2026-11-12, the face the sketch lies on (0.0000 mm "
                    "away) took it at 100 %, the same face extracted as a surface "
                    "at 100 %, and a parallel plane at 100 %. An EDGE extracted as a "
                    "curve was refused in the same run. The likely reason is that a "
                    "curve has no single normal to project along, but that is NOT measured "
                    "- what IS measured is that the same geometry extracted "
                    "as a surface works. So use the surface the curve belongs to, or "
                    "put the points on that face directly with "
                    "catia_curve_on_surface.",
                    "A non-planar support works, but READ THE SHARE BEFORE USING "
                    "IT. The same 26.164 mm glyph kept 13.6 % on a padded "
                    "cylinder's side face, 15.1 % from a frame sketch and 16.0 % "
                    "from zx, against one loft (measured 2026-11-11). A projection "
                    "lands only where the surface FACES the element, so most of a "
                    "planar outline can miss a curved face entirely - and a "
                    "fragment under 25 % engraves as nothing (0.3.100)",
                    "If the share is small and you need a groove, the only route "
                    "measured to work on a non-analytic lofted face is to compute "
                    "the curve ON that surface: catia_gsd_spline(points=..., "
                    "closed=false) from the section geometry you know, OPEN "
                    "because a closed spline's projection refuses a parameter, "
                    "then catia_surface_engrave it. That removed 2.054 mm3 where "
                    "projecting made none (2026-11-11). Moving the element closer "
                    "with catia_gsd_translate does NOT help - the same report "
                    "measured a translated copy at 3.5 % where the sketch itself "
                    "kept 48.2 % (0.3.102)",
                    "If the target is a PLANE parallel to the element, the "
                    "projection is a plain translation and it works - measured "
                    "2026-11-12 at 100 %. Read the share and move on; do not "
                    "extrude just to reach a parallel plane.",
                ],
            ) from error

    def _extract(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        extract = self._factory().AddNewExtract(self._ref(args["element"]))
        propagation = int(args.get("propagation", 1))
        try:
            # CatPropagationType: 1 none, 2 point, 3 tangent, 4 curvature.
            extract.PropagationType = propagation
        except Exception:
            pass
        return self._finish(
            extract, args.get("name"),
            f"Extract of '{args['element']}' (propagation {propagation}) created.",
        )

    def _heal(self, args: dict[str, Any]) -> str:
        """Stitch surfaces: AddNewHealing + AddBodyToHeal per element + merge distance.

        Measured on B30 2026-11-04, every state isolated in its own STL export:

            two lofts 0.05 mm apart, no heal          48 open seam edges, 0 interior
            heal C1, merging 0.5                      0 open, 24 interior, 112 tris
            heal C1, merging 0.001                    48 open (nothing merged)
            two lofts sharing a section, 0.52 deg     C1 and C2 identical to the join
            two walls at 90 deg                       C1 and C2 identical, 90.0 stays

        So this closes gaps and changes nothing about continuity. The reason the
        0.3.51 note said "healing does nothing" is that the feature had NO body
        registered: HybridShapeHealing with an empty body list is a pass-through
        that reports success, which is why the numbers never moved. Registering
        every element is therefore the whole job of this wrapper.
        """
        self.conn.ensure_connected()
        elements = args.get("elements") or args.get("surfaces")
        if not elements:
            raise ArgumentRejected(
                "catia_gsd_heal needs 'elements': the list of surfaces to stitch, "
                "e.g. {\"elements\": [\"A\", \"B\"]}.")
        if isinstance(elements, str):
            elements = [elements]
        continuity = int(args.get("continuity", 1))
        if continuity not in (0, 1, 2):
            raise ArgumentOutOfRange(
                f"continuity must be 0 (threshold), 1 (tangent) or 2 (curvature); "
                f"got {continuity}.")
        distance = float(args.get("merging_distance", 0.1))
        if distance <= 0:
            raise ArgumentOutOfRange(
                f"merging_distance must be positive; got {distance}. A gap of "
                f"0.05 mm needed more than 0.001 to close (measured).")

        part = self.conn.get_active_part()
        refs = [self._ref(name) for name in elements]
        healed = self._factory().AddNewHealing(refs[0])
        healed.Continuity = continuity
        for ref in refs:
            # THE load-bearing call: without it the feature heals nothing and
            # still updates cleanly.
            healed.AddBodyToHeal(ref)
        try:
            healed.SetMergingDistance(distance)
        except Exception as error:  # noqa: BLE001 - the default may still work
            raise RuntimeError(
                f"CATIA refused merging_distance {distance}: "
                f"{str(error).splitlines()[0]}") from error

        registered = None
        try:
            registered = int(healed.NoOfBodiesToHeal)
        except Exception:  # noqa: BLE001 - advisory only
            pass
        reply = self._finish(
            healed, args.get("name"),
            f"Heal of {len(elements)} element(s) at Continuity {continuity}, "
            f"merging distance {distance} mm"
            + (f" ({registered} body/bodies registered with CATIA)" if registered
               else "")
            + ". This closes gaps up to that distance. It does NOT change "
              "continuity: measured on B30 2026-11-03, a 0.52 deg seam stayed "
              "0.52 deg at Continuity 1 and 2, and a 90 deg fold stayed 90.0. "
              "Check the result with catia_check_surface.",
        )
        return reply

    # One pair out of four is what CATIA accepts on a straight corner, and
    # which pair it is does not depend on how the supports were built: a 90/60/
    # 120 deg wedge and a floor-and-wall corner built in a different direction
    # all took (-1, +1) (measured on B30 2026-11-03). So the wrapper searches
    # instead of exposing a pair the caller cannot predict.
    _FILLET_ORIENTATIONS = ((1, 1), (-1, 1), (1, -1), (-1, -1))

    def _drop(self, shape: Any) -> None:
        """Delete one element by selection, immediately.

        A fillet whose ``UpdateObject`` failed stays in the tree in ERROR, and
        every later ``part.Update()`` on that document then fails too - measured
        on B30 2026-11-03, and it is what made the first probe write its
        orientation matrix and its geometry check into two different documents.
        A search therefore has to remove each losing attempt before the next,
        or it hands the caller a part that cannot be updated at all.
        """
        selection = self.conn.hso
        try:
            selection.Clear()
            selection.Add(shape)
            selection.Delete()
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - the delete already happened
                pass

    def _fillet_surface(self, args: dict[str, Any]) -> str:
        """Rolling-ball fillet between two surfaces, by searching the orientations.

        Measured on B30 2026-11-03 (scripts/b30_v0356_fillet_geom.py and
        _fillet_scope.py), with the walls hidden so the STL carried the fillet
        alone:

        90 deg wedge, r=5, 40 mm edge   every vertex exactly 5.0000 mm from the
                                        rolling-ball axis (min = max), area
                                        314.159 mm2 = (pi/2)*5*40, and 0 mm from
                                        both walls
        60 deg / 120 deg, same radius   radius min = max = 5.0000, areas 418.879
                                        and 209.440 mm2 = (pi - theta)*r*L
        floor z=0 + wall x=0, r=5       same: 5.0000 mm, 465.874 mesh / 471.239
                                        exact, 0 deg from both walls

        So the surviving call is a real fillet, not merely a surface that
        happened to update. What it is NOT: a guaranteed unique answer. The disc
        with a cylinder standing on it built TWO different surfaces, which is
        why more than one survivor is a refusal here instead of a pick.
        """
        self.conn.ensure_connected()
        radius = float(args["radius"])
        if radius <= 0:
            raise ArgumentOutOfRange(
                f"radius must be positive; got {radius} mm")
        first = str(args["surface1"])
        second = str(args["surface2"])
        part = self.conn.get_active_part()
        ref1 = self._ref(first)
        ref2 = self._ref(second)
        factory = self._factory()
        geoset = self._get_geoset()

        failed: list[str] = []
        kept: list[tuple[int, int, Any]] = []
        for o1, o2 in self._FILLET_ORIENTATIONS:
            shape = None
            try:
                shape = factory.AddNewFilletBiTangent(ref1, ref2, radius,
                                                      o1, o2, 0, 0)
                geoset.AppendHybridShape(shape)
                # Named before the update so a failure can be reported by name.
                shape.Name = f"FilletTry_{o1:+d}{o2:+d}"
                part.UpdateObject(shape)
            except Exception as error:  # noqa: BLE001 - the search is the point
                failed.append(f"(o1={o1:+d}, o2={o2:+d}): "
                              f"{str(error).splitlines()[0][:90]}")
                if shape is not None:
                    try:
                        self._drop(shape)
                    except Exception:  # noqa: BLE001 - report the search, not this
                        pass
                continue
            kept.append((o1, o2, shape))

        if not kept:
            raise CodedError(
                f"CATIA refused a {radius} mm fillet between '{first}' and "
                f"'{second}' in all four orientations, so nothing was created:\n  "
                + "\n  ".join(failed)
                + "\nA rolling ball needs the two surfaces to form a CORNER - "
                  "sharing an edge, with the ball fitting between them. Two "
                  "surfaces that merely exist fail every orientation (measured: "
                  "two disjoint parallel cylinders, 0 of 9 combinations). Check "
                  "that they meet with catia_measure_distance; if the wall is "
                  "thick enough, catia_fillet rounds a solid edge."
            , code="FEATURE_REJECTED", stage="execute")

        if len(kept) > 1:
            # Different survivors are different surfaces, not variants of one:
            # measured on a disc with a cylinder standing on it, (+1,+1) gave
            # 573.4 mm2 and (+1,-1) gave 391.3 mm2. Picking one would be a guess
            # dressed as a result, so all of them go.
            built = ", ".join(f"(o1={o1:+d}, o2={o2:+d})" for o1, o2, _s in kept)
            for _o1, _o2, shape in kept:
                try:
                    self._drop(shape)
                except Exception:  # noqa: BLE001 - the refusal is the message
                    pass
            raise ArgumentRejected(
                f"{len(kept)} orientations built a fillet between '{first}' and "
                f"'{second}': {built}. When more than one survives they are "
                "DIFFERENT surfaces, not one surface found twice - measured on a "
                "disc with a cylinder standing on it, (+1,+1) produced 573.4 mm2 "
                "and (+1,-1) 391.3 mm2. This tool will not choose for you, and "
                "has removed all of them, so the part is unchanged. Build the "
                "fillet into the geometry instead (an arc in the profile), or "
                "round a solid edge with catia_fillet."
            )

        o1, o2, shape = kept[0]
        return self._completed(
            shape, args.get("name"),
            f"Fillet of radius {radius} mm between '{first}' and '{second}', "
            f"built with orientation (o1={o1:+d}, o2={o2:+d}) - the only pair "
            f"CATIA accepted out of four. Supports are NOT trimmed (trimMode 0), "
            f"so '{first}' and '{second}' are unchanged; check the result with "
            f"catia_check_surface or catia_get_bounding_box.",
            geoset,
        )

    def _spine(self, args: dict[str, Any]) -> str:
        """The curve normal to a set of section curves: ``AddSection`` per section.

        0.3.53 wrote that the typelib names no way to add sections. It does:
        HybridShapeSpine declares 40 members including AddSection(iSection),
        AddGuide(iGuide), GetNumberOfSections() and ModifySectionCurve. The old
        probe looked at ``dir(spine)`` filtered for "Add"/"ection", which for a
        late-bound COM object returns almost nothing - declared was read as
        absent.

        Measured on B30 2026-11-03 (scripts/b30_v0356_spine.py, _spine2.py,
        _spine3.py): AddSection moves GetNumberOfSections, UpdateObject succeeds
        with two or more sections and fails with one, and the result really is a
        spine - three parallel rings 40 mm apart gave 40.0000 mm along their
        common axis and did NOT bend when one centre was offset 30 mm sideways
        (a spine follows the normals), while a second ring tilted 45 deg turned
        it into a 37.9224 mm curve that leaves that axis by 7.05 mm at z=10.
        """
        self.conn.ensure_connected()
        sections = args.get("sections") or []
        if isinstance(sections, str):
            sections = [sections]
        if len(sections) < 2:
            raise ArgumentRejected(
                f"catia_gsd_spine needs at least TWO sections; got {len(sections)}. "
                "Measured on B30 2026-11-03: a spine carrying one section fails at "
                "UpdateObject, so passing one would only leave an element in error "
                "in the tree."
            )
        guides = args.get("guides") or []
        if isinstance(guides, str):
            guides = [guides]

        part = self.conn.get_active_part()
        geoset = self._get_geoset()
        spine = self._factory().AddNewSpine()
        geoset.AppendHybridShape(spine)
        spine.Name = "Spine"
        try:
            for name in sections:
                spine.AddSection(self._ref(name))
            registered = int(spine.GetNumberOfSections())
            # The healing lesson: a call that returns without raising can still
            # be a no-op. Count, do not assume.
            if registered != len(sections):
                raise CodedError(
                    f"CATIA kept {registered} of the {len(sections)} sections "
                    f"({', '.join(sections)}). Sections have to be curves the "
                    "spine can run normal to; a point or a surface is accepted by "
                    "AddSection and then silently dropped.", code="FEATURE_INCOMPLETE", stage="execute")
            for name in guides:
                spine.AddGuide(self._ref(name))
            guide_count = int(spine.GetNumberOfGuides())
            if guides and guide_count != len(guides):
                raise CodedError(
                    f"CATIA kept {guide_count} of the {len(guides)} guides "
                    f"({', '.join(guides)}).", code="FEATURE_INCOMPLETE", stage="execute")
        except Exception:
            # Same rule as the fillet search: never leave an element in error.
            try:
                self._drop(spine)
            except Exception:  # noqa: BLE001 - the original error matters more
                pass
            raise

        message = f"Spine across {registered} sections"
        if guides:
            message += f" with {guide_count} guide(s)"
        message += (". The curve runs NORMAL to the sections, not through their "
                    "centres - parallel sections give a straight spine, tilted "
                    "ones bend it.")
        reply = self._completed(spine, args.get("name") or "Spine", message, geoset)
        try:
            measurable = (self.conn.active_document.GetWorkbench("SPAWorkbench")
                          .GetMeasurable(
                              part.CreateReferenceFromObject(spine)))
            reply["message"] += f" Length {float(measurable.Length):.4f} mm."
        except Exception:  # noqa: BLE001 - the spine exists either way
            pass
        return reply

    def _boundary(self, args: dict[str, Any]) -> str:
        """The boundary curve of a surface: ``AddNewBoundaryOfSurface(Surface)``.

        Measured on B30 2026-11-03: the typelib declares it with ONE parameter,
        and it updates - on a 30 mm extrusion of a r=10 circle the boundary
        measured 125.664 mm, i.e. exactly the two circles (2 x 2*pi*10). That
        makes it the cheap way to rebuild a patch from its border, which is what
        "delete this face, keep its outline" needs.

        No propagation argument: unlike Extract, the boundary of a surface is one
        curve and there is nothing to propagate along. The two-argument overload
        some documentation mentions is not reachable here (measured: passing two
        arguments raises "takes from 1 to 2 positional arguments but 3 were
        given" from the wrapper).
        """
        self.conn.ensure_connected()
        element = args["surface"]
        if args.get("edge") is not None:
            return self._boundary_loop(args)
        boundary = self._factory().AddNewBoundaryOfSurface(self._ref(element))
        return self._finish(
            boundary, args.get("name"),
            f"Boundary of '{element}' created. ONE curve carries EVERY loop of "
            "the surface: on a surface with a hole that is the outer border and "
            "the hole's border in a single element. That matters before the next "
            "step - handing this curve to catia_gsd_fill rebuilds the WHOLE face "
            "over the original, and the duplicate surfaces then break a "
            "thickening (measured on a caller's five-lobe base, 2026-11-09: 1714 "
            "edges shared by more than two triangles). There is no loop selector "
            "to ask for one of them: AddNewBoundaryOfSurface takes exactly one "
            "argument on this build. TO CAP A HOLE, cut instead of filling the "
            "border - catia_gsd_split(element=surface, cutter=<a circle or curve "
            "on the hole>) keeps the outer piece with that curve as its inner "
            "border, then catia_gsd_fill(boundaries=[that curve]) and "
            "catia_gsd_join share the edge by construction. Measured end to end "
            "on B30 2026-11-09: 1600.000 -> split 1486.903 -> fill 113.097 -> "
            "join 1600.000 mm2, then thickness 0.5 gave 800.0 mm3.",
        )

    def _boundary_loop(self, args: dict[str, Any]) -> str:
        """One loop of a surface's border, chosen by index.

        ``AddNewBoundaryOfSurface(surface)`` takes one argument and returns ONE
        curve carrying every loop, which is why the 2026-11-09 report could not
        cap a hole: filling that curve rebuilds every loop as a separate flat
        face stacked on the original. ``AddNewBoundary(edge, support,
        propagation)`` takes three, and the third one is the loop selector the
        report asked for - measured on B30 2026-11-09 on a cone whose two border
        circles have different lengths:

            propagation 0 -> 188.496 mm   both loops
            propagation 1 -> 62.832 mm    the r=10 loop only
            propagation 1 -> 125.664 mm   the r=20 loop only
            propagation 2 -> the same as 1 on a smooth border

        (0 is "the whole border", so passing 0 is the same as omitting 'edge'.)

        WHERE IT DOES NOT WORK, and this is the part worth knowing before trying
        it on an array: on a JOIN of five patches all 30 border edges refused at
        ``UpdateObject`` (same day, scripts/b30_v0385_cap.py), while the
        one-argument version on the same joined surface was fine (border 205.725
        mm). So the selector is a single-feature tool. On an array result, pick
        the loop BEFORE the join, or cap with the source edge rotated (what
        catia_gsd_circ_pattern's cap_center does).

        Which index belongs to the surface is decided by CATIA rather than by us:
        the factory REJECTS an edge that is not on the given support (measured),
        so the edges are offered to it one by one and the ones it refuses are not
        this surface's. The rows are only OFFERED, never updated, so a wrong
        guess costs nothing but a COM object.

        A fill built on the loop covers only that loop: the same measurements gave
        1256.637 mm2 for the r=20 loop and 314.159 for the r=10 one, against
        1570.796 - the two discs ADDED - for a fill of both.
        """
        self.conn.ensure_connected()
        element = str(args["surface"])
        index = int(args["edge"])
        if index < 1:
            raise ArgumentOutOfRange(
                f"edge={index} - the index counts loops from 1 (measured: a cone "
                "exposes 2 surface-border edges).", code="EDGE_OUT_OF_RANGE",
                stage="validate")
        propagation = int(args.get("propagation", 1))
        if propagation not in (0, 1, 2):
            raise ArgumentOutOfRange(
                f"propagation={propagation} is not a CATIA mode: 0 returns the "
                "whole border (all loops), 1 the loop of the chosen edge, 2 the "
                "tangent chain from it.", code="PROPAGATION_OUT_OF_RANGE",
                stage="validate")
        surface_ref = self._ref(element)
        factory = self._factory()
        part = self.conn.get_active_part()
        geoset = self._get_geoset()
        sel, rows = self._geoset_border_edges()
        offered: list[tuple[Any, float | None]] = []
        try:
            if not rows:
                raise PreconditionRejected(
                    "The active geometrical set exposes no surface-border edges, "
                    "so there is no loop to choose. Build the surface first, or "
                    "pass no 'edge' to get the whole border as one curve.",
                    code="NO_BORDER_EDGES", stage="validate")
            for _cell, reference, length in rows:
                try:
                    feature = factory.AddNewBoundary(reference, surface_ref,
                                                     propagation)
                except Exception:  # noqa: BLE001 - not this surface's edge
                    continue
                offered.append((feature, length))
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        if not offered:
            raise ArgumentOutOfRange(
                f"None of the {len(rows)} surface-border edge(s) in "
                f"'{geoset.Name}' belongs to '{element}', so there is no loop to "
                "cut out of it. Name the surface whose border you mean, or pass "
                "no 'edge' to take its whole border as one curve.",
                code="BOUNDARY_EDGE_NOT_ON_SURFACE", stage="validate")
        if index > len(offered):
            listed = ", ".join(
                f"{n}" + (f" ({length:.4f} mm)" if length is not None else "")
                for n, (_f, length) in enumerate(offered, start=1))
            raise ArgumentOutOfRange(
                f"edge={index} is out of range: '{element}' exposes "
                f"{len(offered)} surface-border edge(s) - {listed}. Which loop is "
                "the inner one is a question of length and distance to the axis, "
                "not of index order.", code="EDGE_OUT_OF_RANGE", stage="validate")
        chosen, length = offered[index - 1]
        geoset.AppendHybridShape(chosen)
        # What came back is described by a MEASUREMENT, not by a word. "One loop"
        # was wrong on a four-sided flat sector: the reply called a 25.0000 mm
        # radial straight edge "Loop #1 ... THIS loop only" while the border is
        # 91.1450 mm in all four sides (reported 2026-11-09).
        #
        # The total is summed over the edges the FACTORY accepted for THIS
        # surface, not over every border edge in the set: a datum plane's border
        # carries the same Selection_BorderREdge label as a surface's, and its
        # length is 8e7 mm (CATIA's idea of an infinite plane), which turned
        # "91.1450" into "80000091.1450" the first time this was written.
        lengths = [length for _feature, length in offered if length is not None]
        total = sum(lengths) if lengths else None
        if length is not None and total:
            share = (f"{length:.4f} mm of this surface's {total:.4f} mm of border "
                     f"edges")
            if abs(length - total) < 1e-4:
                shape = ("that is the WHOLE border in one curve - a closed "
                         "surface's single loop")
            else:
                shape = ("so it is PART of the border, not necessarily a closed "
                         "loop: a straight side of a flat sector is an open "
                         "segment, and a fill on one of those does not fail - it "
                         "builds a degenerate face that only shows up at a "
                         "thickening or an export. Check the endpoints before "
                         "filling it")
        elif length is not None:
            share = f"{length:.4f} mm of border"
            shape = "whether it closes was not measured (no per-edge lengths)"
        else:
            share = "length not readable"
            shape = "whether it closes was not measured (the measurable refused)"
        try:
            message = self._completed(
                chosen, args.get("name"),
                f"Border curve #{index} of '{element}' created"
                f" ({share}), propagation={propagation}. {shape}.",
                geoset)
        except Exception as error:  # noqa: BLE001 - keep the measurement
            raise PreconditionRejected(
                "CATIA accepted the edge and refused the feature at update "
                f"({str(error).splitlines()[0][:140]}). Two DIFFERENT situations "
                "produce this, and this message will not pretend to know which "
                "one you hit: (a) the surface is a JOIN result - measured on B30 "
                "2026-11-09, all 30 border edges of a five-patch array refused at "
                "UpdateObject while the whole-border call on that same surface "
                "worked; (b) the surface is a single feature and the build still "
                "refuses the selector - the 2026-11-09 report hit this on a "
                "single multi-section surface (a loft), which is NOT a join. What "
                "is measured to work: the one-argument whole-border boundary "
                "(omit 'edge'), and catia_gsd_circ_pattern(cap_center=true, "
                "cap_curve=...) for closing a ring's centre. Take the loop from "
                "the piece before the join where there is one.",
                code="BOUNDARY_LOOP_FAILED", stage="execute") from error
        return message

    def _intersection(self, args: dict[str, Any]) -> str:
        self.conn.ensure_connected()
        ref1 = self._ref(args["element1"])
        ref2 = self._ref(args["element2"])
        inter = self._factory().AddNewIntersection(ref1, ref2)
        return self._finish(
            inter, args.get("name"),
            f"Intersection of '{args['element1']}' and '{args['element2']}' created.",
        )

    def _plane_normal_to_curve(self, args: dict[str, Any]) -> str:
        """A datum plane normal to a curve, with its origin ON that curve.

        The 2026-11-08 report needed the tutorial's "Normal to Curve + Set Origin
        on Curve" and had to fake it with a frame sketch, which gives a sketch but
        no plane element for later features to reference. Both halves exist in the
        type library and were read out of it on B30 (2026-11-08):
        ``AddNewPlaneNormal(iCurve, iPt)`` and
        ``AddNewPointOnCurveFromPercent(iCurve, ...)``, so nothing is guessed
        here except the point's parameter convention - and that one is reported
        back from the measurement rather than asserted.
        """
        self.conn.ensure_connected()
        curve = args["curve"]
        position = float(args.get("position", 0.5))
        if not 0.0 <= position <= 1.0:
            raise ArgumentOutOfRange(
                "position is a FRACTION of the curve's length: 0 is its start, 1 "
                f"its end, 0.5 the middle. Got {position}. Compose with a curve "
                "whose direction you know (catia_gsd_line or catia_gsd_spline).",
                code="POSITION_OUT_OF_RANGE", stage="validate")

        part = self.conn.get_active_part()
        factory = self._factory()
        geoset = self._get_geoset()
        curve_ref = self._ref(curve)

        # Three arguments, not two: the type library names them
        # (iCrv, iLong, iOrientation) and a two-argument call answers
        # "无效的参数数目 / invalid number of arguments" - measured on B30
        # 2026-11-08, after the same two-argument guess had been reported as if
        # the plane call were the one refusing.
        point = factory.AddNewPointOnCurveFromPercent(curve_ref, position, 0)
        geoset.AppendHybridShape(point)
        point_name, _ = self._free_name(part, f"{curve}_at{position:g}")
        point.Name = point_name
        try:
            part.UpdateObject(point)
        except Exception as error:  # noqa: BLE001 - the point is the blocker
            # THE POINT IS ALREADY IN THE TREE WHEN THIS RAISES. It was appended
            # and named a few lines up, so a caller that only sees the exception
            # is left with an element that cannot update - and CATIA stops every
            # later update at it. The 2026-11-11 report hit exactly this: the
            # engrave said "Nothing this call created was left behind", the point
            # stayed, and catia_update_part then named it as the blocker, 2/2.
            self._drop_element(point)
            gone = self._name_gone(part, point_name)
            raise PreconditionRejected(
                f"CATIA refused a point at {position:g} along '{curve}' "
                f"({str(error).splitlines()[0][:120]}). A plane normal to a curve "
                "needs a point ON that curve, so the plane was not attempted. "
                + (f"The point this call had already added ('{point_name}') was "
                   "removed again, so the tree is as it was."
                   if gone else
                   f"THE POINT THIS CALL ADDED ('{point_name}') COULD NOT BE "
                   "REMOVED or could not be checked for - if it is still in the "
                   "tree it will stop every later update. Look for it and delete "
                   "it with catia_delete_feature if present.")
                + " '" + curve + "' may not be a curve - a surface or a plane "
                "cannot carry a parameter.",
                code="POINT_ON_CURVE_FAILED", stage="execute",
                modified=not gone,
            ) from error

        where = self._on_curve_note(part, curve_ref, position)
        plane = factory.AddNewPlaneNormal(curve_ref,
                                         part.CreateReferenceFromObject(point))
        return self._finish(
            plane, args.get("name"),
            f"Plane normal to '{curve}' at {position:g} of its length "
            f"(origin '{point_name}'{where}). This is the 'Normal to Curve, origin "
            "on curve' plane - unlike a frame sketch it is a tree element, so "
            "later features can reference it directly.",
        )

    def _on_curve_note(self, part: Any, curve_ref: Any, position: float) -> str:
        """``" on a 100.000 mm curve, 50.000 mm along it"`` - measured.

        The point's own coordinates cannot be read back (`GetPoint` answers
        「方法 GetPoint 失败」 on this build: it wants a by-ref array), so the
        position is reported from the curve's measured LENGTH instead - and that
        length is what makes ``position`` mean something specific. Measured on B30
        2026-11-08: the parameter is a FRACTION, not a length in mm - a point at
        0.5 on a 100 mm line put the plane 0.000 mm from a datum point at z=50,
        and 49.5 mm would be what a length would have given.
        """
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            length = float(spa.GetMeasurable(curve_ref).Length)
        except Exception:  # noqa: BLE001 - a curve with no length reports nothing
            return ""
        if not length:
            return ""
        return (f" - which is {position * length:.3f} mm along a {length:.3f} mm "
                "curve, because position is a fraction of the length")


# ── RFC-003 P0-A5-2 reusable associative GSD builders ────────────────────


def build_point_on_curve_percent(
    part: Any,
    geoset: Any,
    curve_ref: Any,
    ratio: float,
    *,
    name: str | None = None,
) -> Any:
    """Create and update a ``PointOnCurveFromPercent`` at normalized ``ratio`` in ``[0, 1]``."""
    r = float(ratio)
    if not 0.0 <= r <= 1.0:
        raise ArgumentOutOfRange(
            f"ratio must be in [0.0, 1.0], got {ratio!r}.",
            code="POSITION_OUT_OF_RANGE",
            stage="validate",
        )
    factory = part.HybridShapeFactory
    point = factory.AddNewPointOnCurveFromPercent(curve_ref, r, 0)
    if name:
        point.Name = name
    geoset.AppendHybridShape(point)
    part.UpdateObject(point)
    return point


def build_associative_plane_on_curve(
    part: Any,
    geoset: Any,
    curve_ref: Any,
    ratio: float,
    *,
    mode: str = "curve_normal",
    ref_plane: Any = None,
    normal_offset_mm: float = 0.0,
    name: str | None = None,
) -> dict[str, Any]:
    """Build a curve-attached associative datum plane (``curve_normal`` or ``point_on_curve``).

    Matches RFC-003 ``sketch.ref.attach`` semantics verified on B30 SP0.
    """
    if mode not in ("curve_normal", "point_on_curve"):
        raise ArgumentRejected(
            f"Unsupported attach mode {mode!r}; expected 'curve_normal' or 'point_on_curve'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if mode == "point_on_curve" and ref_plane is None:
        raise ArgumentRejected(
            "mode='point_on_curve' requires ref_plane.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    factory = part.HybridShapeFactory
    pt = build_point_on_curve_percent(
        part, geoset, curve_ref, ratio, name=f"{name}_pt" if name else None
    )
    pt_ref = part.CreateReferenceFromObject(pt)
    if mode == "curve_normal":
        base_plane = factory.AddNewPlaneNormal(curve_ref, pt_ref)
        if name:
            base_plane.Name = name
        geoset.AppendHybridShape(base_plane)
        part.UpdateObject(base_plane)
        return {"point": pt, "base_plane": base_plane, "plane": base_plane}

    base_ref = (
        ref_plane
        if hasattr(ref_plane, "DisplayName") and not hasattr(ref_plane, "Parent")
        else part.CreateReferenceFromObject(ref_plane)
    )
    base_plane = factory.AddNewPlaneOffsetPt(base_ref, pt_ref)
    if name:
        base_plane.Name = f"{name}_base" if abs(float(normal_offset_mm)) > 1e-9 else name
    geoset.AppendHybridShape(base_plane)
    part.UpdateObject(base_plane)

    offset = float(normal_offset_mm)
    if abs(offset) <= 1e-9:
        return {"point": pt, "base_plane": base_plane, "plane": base_plane}

    final_plane = factory.AddNewPlaneOffset(
        part.CreateReferenceFromObject(base_plane),
        abs(offset),
        offset < 0.0,
    )
    if name:
        final_plane.Name = name
    geoset.AppendHybridShape(final_plane)
    part.UpdateObject(final_plane)
    return {"point": pt, "base_plane": base_plane, "plane": final_plane}


def build_point_on_plane_ref(
    part: Any,
    geoset: Any,
    plane_ref: Any,
    ref_point_ref: Any,
    u_mm: float,
    v_mm: float,
    *,
    name: str | None = None,
) -> Any:
    """Create a ``PointOnPlaneWithReference`` anchored to an associative plane origin."""
    factory = part.HybridShapeFactory
    pt = factory.AddNewPointOnPlaneWithReference(
        plane_ref, ref_point_ref, float(u_mm), float(v_mm)
    )
    if name:
        pt.Name = name
    geoset.AppendHybridShape(pt)
    part.UpdateObject(pt)
    return pt


def build_plane3pts(
    part: Any,
    geoset: Any,
    origin_mm: tuple[float, float, float] | list[float],
    u_dir: tuple[float, float, float] | list[float],
    v_dir: tuple[float, float, float] | list[float],
    *,
    name: str | None = None,
) -> Any:
    """Create a datum plane via ``AddNewPlane3Points`` locking exact ``(origin, u_dir, v_dir)``.

    On CATIA V5 B30 SP0, ``OriginElements.PlaneYZ`` / ``PlaneZX`` silently ignore
    ``Sketch.SetAbsoluteAxisData``; constructing the support via ``AddNewPlane3Points``
    preserves exact ``(O, H, V)`` orientation.
    """
    factory = part.HybridShapeFactory
    o = [float(x) for x in origin_mm]
    u = [float(x) for x in u_dir]
    v = [float(x) for x in v_dir]
    u_norm = math.sqrt(sum(c * c for c in u))
    v_norm = math.sqrt(sum(c * c for c in v))
    if u_norm < 1e-9 or v_norm < 1e-9:
        raise ArgumentRejected(
            "u_dir and v_dir must be non-zero vectors.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    cross = (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )
    if math.sqrt(sum(c * c for c in cross)) < 1e-9:
        raise ArgumentRejected(
            "u_dir and v_dir must not be parallel.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    pts = []
    for coords in (
        o,
        [o[i] + u[i] / u_norm * 10.0 for i in range(3)],
        [o[i] + v[i] / v_norm * 10.0 for i in range(3)],
    ):
        pt = factory.AddNewPointCoord(*coords)
        geoset.AppendHybridShape(pt)
        part.UpdateObject(pt)
        pts.append(part.CreateReferenceFromObject(pt))
    pln = factory.AddNewPlane3Points(pts[0], pts[1], pts[2])
    if name:
        pln.Name = name
    geoset.AppendHybridShape(pln)
    part.UpdateObject(pln)
    return pln

