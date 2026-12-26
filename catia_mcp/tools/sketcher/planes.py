"""Support plane, frame, copy, rebuild, and sketch-creation methods."""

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


class SketcherPlanesMixin:
    """Support plane, frame, copy, rebuild, and sketch-creation methods."""

    def _ensure_sketch_open(self) -> None:
        if self._active_sketch is None:
            raise PreconditionRejected(
                "No active sketch. Use catia_create_sketch first to open a sketch."
            )

    def _reference_plane(self, part: Any, body: Any, plane_key: str,
                         offset: float | None) -> Any:
        """Reference to the sketch support: a main plane, or one offset from it.

        The offset plane is inserted into the body, not into a geometrical set:
        AddNewPad refuses a sketch whose support lives outside the body (E_FAIL
        from the factory), which is not an error message that points anywhere
        useful. Without offsets at all, every feature that sits at z=0 can be
        modelled and nothing else can - which is the wall a spec like a cylinder
        with a counterbore at z=352.5 hits immediately.
        """
        origin = part.OriginElements
        ref = part.CreateReferenceFromObject(getattr(origin, PLANE_MAP[plane_key]))
        if offset is None or abs(offset) < 1e-9:
            return ref

        factory = part.HybridShapeFactory
        # Negative offsets go the other way along the plane normal.
        plane = factory.AddNewPlaneOffset(ref, abs(offset), offset < 0)
        plane.Name = f"Datum_{plane_key}_{offset:g}"
        body.InsertHybridShape(plane)
        part.UpdateObject(plane)
        return part.CreateReferenceFromObject(plane)

    _PLANE_LABELS = {"xy": "XY (front)", "yz": "YZ (right)", "zx": "ZX (top)"}

    _AXES = {
        "xy": "H = X, V = Y, normal = Z",
        "yz": "H = Y, V = Z, normal = X",
        "zx": "H = Z, V = X, normal = Y",
    }

    @staticmethod
    def _origin_note(placement: dict[str, Any] | None) -> str:
        """World origin of a datum-support sketch, from the recorded placement.

        0.3.203 (2026-12-23 report B2): the reply already stated the H/V/normal 
        RULE ('zx: H = Z, V = X, normal = Y'); the origin is the other half a 
        caller needs to check a coordinate mapping before drawing. The sketch's 
        own GetAbsoluteAxisData takes by-ref arguments that this automation 
        interface cannot call (measured, same wall as Plane.GetFirstAxis), so 
        the origin is computed from the placement this server itself applied."""
        if not isinstance(placement, dict):
            return ""
        if str(placement.get("base")) == "frame":
            origin = placement.get("origin")
            if isinstance(origin, (list, tuple)) and len(origin) == 3:
                return (f" Origin in world coordinates: ({float(origin[0]):g}, "
                        f"{float(origin[1]):g}, {float(origin[2]):g}) mm.")
            return ""
        base = str(placement.get("base") or "").lower()
        try:
            distance = float(placement.get("distance") or 0.0)
        except (TypeError, ValueError):
            return ""
        origins = {"xy": (0.0, 0.0, distance), "yz": (distance, 0.0, 0.0),
                   "zx": (0.0, distance, 0.0)}
        origin = origins.get(base)
        if origin is None:
            return ""
        return (f" Origin in world coordinates: ({origin[0]:g}, {origin[1]:g}, "
                f"{origin[2]:g}) mm.")

    @classmethod
    def _axis_note(cls, plane: Any, placement: dict[str, Any] | None = None) -> str:
        """What H/V mean here - and for a rotated plane, the actual vectors.

        A reconstructed frame is known at creation time (0.3.87 recorded it), so
        answering "unknown for this support" here while `catia_gsd_spline` hands
        over a checked frame two calls later was this server contradicting
        itself: a caller read the first sentence and gave up on the readback that
        would have worked (reported twice, 2026-11-09).
        """
        if isinstance(placement, dict) and placement.get("derived"):
            u = [float(c) for c in placement.get("u") or (1.0, 0.0, 0.0)]
            v = [float(c) for c in placement.get("v") or (0.0, 1.0, 0.0)]
            normal = [u[1] * v[2] - u[2] * v[1],
                      u[2] * v[0] - u[0] * v[2],
                      u[0] * v[1] - u[1] * v[0]]
            return (
                f"H/V/normal: H = {_vector_text(u)}, V = {_vector_text(v)}, normal = "
                f"{_vector_text(normal)} - reconstructed from {placement['derived']} "
                "(this build cannot read a sketch frame back), and checked "
                "against a measured distance the first time coordinates are asked "
                "for")
        if isinstance(plane, str) and plane.lower() in cls._AXES:
            return "H/V/normal: " + cls._AXES[plane.lower()]
        if isinstance(plane, dict):
            kind = str(plane.get("type", "")).lower()
            if kind == "frame":
                return ("H/V/normal: H = your u, V = your v, normal = u x v")
            if kind == "face":
                return ("H/V/normal: the face's own frame, which automation cannot "
                        "read back - prefer an offset datum plane")
            base = str(plane.get("base", "")).lower()
            if base in cls._AXES:
                return "H/V/normal: " + cls._AXES[base]
        return "H/V/normal: unknown for this support (see catia_sketch_get_geometry)"

    def _frame_plane(self, part: Any, body: Any, plane: dict[str, Any]) -> Any:
        """A datum plane from origin + two directions, so (u, v) mean what they say.

        Measured on B30 2026-10-25: a sketch on such a plane takes its H axis from
        ``u`` and its V axis from ``v`` exactly - a rectangle drawn at
        u 0..10 / v 0..4 with origin (17.525, 185.862, 0), u (0.995584, -0.093875,
        0), v (0, 0, -1) padded to x 17.525..27.6686, y 184.9233..187.8532,
        z -4..0, which is O + 10u + 4v plus 2 mm along u x v. That is the point of
        the form: a spec's numbers go in unchanged, with no frame conversion.

        Two traps, both measured: ``HybridShapeFactory.AddNewPlane`` does not
        exist (the three-point form is ``AddNewPlane3Points``), and everything the
        plane depends on has to be inserted INTO THE BODY. A plane in a geometrical
        set still lets the sketch be drawn, but the pad built on it cannot be
        filleted afterwards (measured 2026-10-26), and on B32 SP6 the pad itself
        creates and then fails to update - so the points go into the body too.
        """
        origin = plane.get("origin")
        first = plane.get("u")
        second = plane.get("v")
        for label, value in (("origin", origin), ("u", first), ("v", second)):
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ArgumentRejected(
                    f"plane of type 'frame' needs '{label}' as [x, y, z], got {value!r}."
                )
        o = [float(v) for v in origin]
        u = [float(v) for v in first]
        v = [float(v) for v in second]
        if max(abs(c) for c in u) < 1e-9 or max(abs(c) for c in v) < 1e-9:
            raise ArgumentRejected("'u' and 'v' must be direction vectors, not zero.")
        cross = [u[1] * v[2] - u[2] * v[1],
                 u[2] * v[0] - u[0] * v[2],
                 u[0] * v[1] - u[1] * v[0]]
        if max(abs(c) for c in cross) < 1e-9:
            raise ArgumentRejected("'u' and 'v' are parallel, so they span no plane.")

        def unit(vector: list[float], length: float = 10.0) -> list[float]:
            norm = sum(component * component for component in vector) ** 0.5
            return [component / norm * length for component in vector]

        # The three points are O, O + 10*u-hat and O + 10*v-hat. Ten millimetres
        # rather than one: a plane built on a 1 mm baseline is numerically the
        # same plane, but the sketch frame derived from it is less stable.
        along_u, along_v = unit(u), unit(v)
        corners = [
            o,
            [o[i] + along_u[i] for i in range(3)],
            [o[i] + along_v[i] for i in range(3)],
        ]
        factory = part.HybridShapeFactory
        # Points, plane and sketch all live in the BODY. A geometrical set looks
        # tidier and is what 0.3.20 did, but it poisons everything built on the
        # sketch: measured on B30 2026-10-26, a pad on a frame sketch with its
        # points in a set built 400 mm3 and then REFUSED a R1 fillet on its own
        # edge ("AddNewSolidEdgeFilletWithConstantRadius failed"), while the same
        # pad with points and plane inserted into the body took the fillet
        # ([applied Edge.1@R1]). One tree means one update order, and the B32 SP6
        # report of a frame pad that creates and never updates is the same fault
        # one step earlier.
        part.InWorkObject = body
        features = []
        points = []
        for coords in corners:
            point = factory.AddNewPointCoord(*coords)
            body.InsertHybridShape(point)
            part.UpdateObject(point)
            features.append(point)
            points.append(part.CreateReferenceFromObject(point))
        plane_feature = factory.AddNewPlane3Points(points[0], points[1], points[2])
        # A name of its own, not the same string for every frame in the body. On
        # B30, P04 of the 2026-11-06 build held FOUR features called
        # 'Datum_frame': the name is the only handle a caller has, and
        # Collection.Item(name) cannot tell four identical names apart.
        plane_name = self._free_feature_name(body, "Datum_frame")
        plane_feature.Name = plane_name
        body.InsertHybridShape(plane_feature)
        part.UpdateObject(plane_feature)
        features.append(plane_feature)
        # Hide the scaffolding. A datum plane and its three points are drawn as a
        # white diamond and three crosses ON TOP of the solid, and a finished
        # part's screenshot then reads as if it had geometry defects. The
        # 2026-11-07 report could not get rid of them at all: kind='construction'
        # /'sketch'/'datum_plane' returned success and left the picture
        # byte-identical, because that walk covers sketches and the three origin
        # planes and this plane lives in the body's HybridShapes; hiding by name
        # answered ARGUMENT_REJECTED for '平面.1' (its name, on a Chinese build,
        # is the one this server set - and there were four of them). So the
        # features are hidden where they are created, and the reply names them so
        # catia_set_visibility can bring one back.
        hidden = self._hide_datum(part, features)
        # The four objects go to _create_sketch, which knows the sketch's name
        # and can therefore give them a name that SAYS WHOSE THEY ARE. Nothing
        # else can: measured on B30 2026-11-18 (probe v0454), the sketch has no
        # Plane / Support property, and the plane answers no FirstPoint /
        # SecondPoint / ThirdPoint - so "which datum belongs to this sketch"
        # cannot be asked afterwards. A name can be read afterwards, and it
        # survives a save and reopen.
        self._last_frame_scaffold = {"plane": plane_feature,
                                     "plane_name": plane_name,
                                     "points": list(features[:-1])}
        # THEY OUTLIVE THE SKETCH, and the reply used to leave that out: the
        # 2026-11-12 report deleted 草图.6 and found the plane and its three
        # points still in the tree, with nothing said about what delete_feature
        # does to them. Hidden is not absent, and a frame is a tree element, not
        # an internal datum - so say so where the caller reads it.
        note = (f"; its datum plane '{plane_name}' and the 3 construction points "
                "behind it are hidden (show one again with "
                f"catia_set_visibility(name='{plane_name}', show=true))"
                if hidden else
                "; its datum plane and the 3 construction points behind it stayed "
                "VISIBLE - this build refused the visibility call, so hide them "
                f"with the CATIA UI (catia_set_visibility(name='{plane_name}') "
                "may work once the part has been saved and reopened)")
        # THE NAME ABOVE IS PROVISIONAL: _create_sketch renames these four to
        # '<sketch>_FRAME*' once the sketch exists, and rewrites this sentence
        # with that name - the frame is built before the sketch, so the sketch's
        # name cannot be known here yet.
        note += (". They are tree elements, not an internal datum: deleting this "
                 "sketch does NOT take them with it, so "
                 f"'{plane_name}' and its "
                 "three points stay until you delete them by name - either pass "
                 "cleanup_frame_datum=true to catia_delete_feature with this "
                 "sketch, or delete them with names=['"
                 f"{plane_name}', ...]).")
        return part.CreateReferenceFromObject(plane_feature), note

    @staticmethod
    def _free_feature_name(body: Any, base: str) -> str:
        """``base``, or the first free ``base.N``, inside one body."""
        taken: set[str] = set()
        for collection in ("Shapes", "Sketches", "HybridShapes"):
            try:
                items = getattr(body, collection)
            except Exception:     # noqa: BLE001 - a body without that collection
                continue
            for index in range(1, int(getattr(items, "Count", 0)) + 1):
                try:
                    taken.add(str(items.Item(index).Name).casefold())
                except Exception:  # noqa: BLE001 - one unreadable member
                    continue
        if base.casefold() not in taken:
            return base
        suffix = 2
        while f"{base}.{suffix}".casefold() in taken:
            suffix += 1
        return f"{base}.{suffix}"

    def _hide_datum(self, part: Any, features: list[Any]) -> bool:
        """Hide datum features in the part's own document; True when it took.

        ``SetShow`` is 0 = show / 1 = hide on B30 (2 is accepted and does
        nothing, which is how a set of GSD surfaces once stayed on screen while
        the tool reported hiding them). The selection is the DOCUMENT's, so this
        works whoever is in front.
        """
        try:
            selection = self.conn.active_document.Selection
        except Exception:  # noqa: BLE001 - no selection, nothing to hide with
            return False
        done = 0
        try:
            for feature in features:
                try:
                    selection.Clear()
                    selection.Add(feature)
                    selection.VisProperties.SetShow(1)
                    done += 1
                except Exception:  # noqa: BLE001 - one feature, not the rest
                    continue
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001 - a selection left behind
                pass
        self.conn.refresh_display()
        return done > 0

    @staticmethod
    def _describe_frame(plane: dict[str, Any]) -> str:
        o = ", ".join(f"{float(value):g}" for value in plane["origin"])
        return (f"datum plane through ({o}) with H = your u, V = your v, "
                "normal = u x v - sketch (u, v) coordinates are the numbers you "
                "gave, unchanged")

    def _describe_plane(self, plane_key: str, offset: float | None) -> str:
        where = self._PLANE_LABELS.get(plane_key, plane_key)
        if offset is not None and abs(offset) > 1e-9:
            where += f" offset {offset:g} mm"
        return where

    @staticmethod
    def _named_element(part: Any, name: str) -> Any:
        """The part-tree element called ``name``, or None.

        ``FindObjectByName`` reaches into the geometrical sets, which is why the
        same call is used for name collisions in gsd.py: a name it could not see
        would never report as taken.
        """
        try:
            found = part.FindObjectByName(name)
        except Exception:  # noqa: BLE001 - no such name, or the call is unsupported
            return None
        return found

    @staticmethod
    def _element_type_name(element: Any) -> str | None:
        """The automation type behind a tree node, or None if it will not say."""
        try:
            info = element._oleobj_.GetTypeInfo()
            return str(info.GetDocumentation(-1)[0])
        except Exception:  # noqa: BLE001 - not every node exposes type information
            return None

    def _datum_plane_names(self, part: Any) -> list[str]:
        """Names of the datum planes in this part, for an error message.

        A caller who passed a name needs to see what names exist - "Unknown
        plane" alone sends him looking for a spelling mistake that is not there.
        """
        found: list[str] = []

        def collect(container: Any) -> None:
            """Every hybrid shape in one collection whose type is a plane."""
            try:
                count = container.Count
            except Exception:  # noqa: BLE001
                return
            for index in range(1, count + 1):
                try:
                    node = container.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                name = str(getattr(node, "Name", ""))
                kind = self._element_type_name(node) or ""
                if "Plane" in kind and name:
                    found.append(name)

        def walk(geosets: Any, depth: int) -> None:
            if depth > 4:
                return
            try:
                count = geosets.Count
            except Exception:  # noqa: BLE001
                return
            for index in range(1, count + 1):
                try:
                    geoset = geosets.Item(index)
                except Exception:  # noqa: BLE001
                    continue
                # A datum plane is a HybridShape INSIDE the set, not a child set:
                # walking HybridBodies alone found nothing and the message said
                # "Datum planes here: none" for a part that held two of them.
                try:
                    collect(geoset.HybridShapes)
                except Exception:  # noqa: BLE001 - a set with no shapes
                    pass
                try:
                    walk(geoset.HybridBodies, depth + 1)
                except Exception:  # noqa: BLE001 - not a nested set
                    pass

        try:
            walk(part.HybridBodies, 1)
        except Exception:  # noqa: BLE001 - a part with no geosets
            return []
        return found

    def _resolve_support(self, part: Any, body: Any, plane: Any,
                         offset: float | None) -> tuple[Any, str]:
        """Turn the `plane` argument into (reference, human description).

        Two shapes are accepted, because two different needs show up in a
        spec: 'on the z=530 face' is really an offset from xy (robust, and the
        sketch survives a rebuild), while a face that is not parallel to a
        main plane can only be reached through the solid's own topology.
        """
        if isinstance(plane, str):
            from catia_mcp.topo_search import is_face_alias, is_face_fingerprint

            if is_face_fingerprint(plane) or is_face_alias(plane):
                return self._resolve_face_support(part, body, plane.strip())
            key = plane.lower()
            if key in PLANE_MAP:
                return (
                    self._reference_plane(part, body, key, offset),
                    self._describe_plane(key, offset),
                )
            # A datum plane (or any planar element) by NAME. 0.3.82's
            # catia_sketch_copy advertised "or the name of a datum plane" and
            # refused every one of them - so the two tools added that day could
            # not be chained: plane_normal_to_curve built a plane, and
            # sketch_copy answered "Unknown plane", which reads as a typo
            # (reported 2026-11-09, P1). The lookup is the same one every other
            # tool uses for an element name.
            element = self._named_element(part, plane)
            if element is not None:
                type_name = self._element_type_name(element) or ""
                if "Plane" not in type_name:
                    raise ArgumentRejected(
                        f"'{plane}' is a {type_name or 'element'} in this part, not "
                        "a plane, so a sketch cannot be supported by it. Pass a "
                        "datum plane, or a frame {type:'frame', origin:[..], "
                        "u:[..], v:[..]}.",
                        code="SUPPORT_NOT_PLANAR", stage="validate",
                    )
                return (part.CreateReferenceFromObject(element),
                        f"the datum plane '{plane}'")
            planes = self._datum_plane_names(part)
            raise ArgumentRejected(
                f"Unknown plane '{plane}': not 'xy'/'yz'/'zx', and no datum plane "
                f"with that name is in this part. Datum planes here: "
                f"{planes or 'none'} - build one with catia_gsd_plane_offset, "
                "catia_gsd_plane_normal_to_curve or catia_gsd_plane_3points, then "
                "pass its name.",
                code="PLANE_NOT_FOUND", stage="validate",
            )

        if not isinstance(plane, dict):
            raise ArgumentRejected(
                "plane must be 'xy'/'yz'/'zx' or an object with a 'type' of "
                f"'offset' or 'face', got {type(plane).__name__}."
            )

        kind = str(plane.get("type", "")).strip().lower()

        if kind == "frame":
            reference, datum_note = self._frame_plane(part, body, plane)
            return reference, self._describe_frame(plane) + datum_note

        if kind == "face":
            fp_sel = plane.get("fingerprint") or plane.get("selector") or (
                f"@{str(plane['alias']).lstrip('@')}" if plane.get("alias") else None
            )
            if fp_sel is not None:
                return self._resolve_face_support(part, body, fp_sel)
            index = plane.get("index")
            if isinstance(index, bool) or not isinstance(index, int):
                raise ArgumentRejected(
                    "plane of type 'face' needs an integer 'index' - a 1-based "
                    "Face.N from catia_list_faces. The face order is CATIA's "
                    "own, so read the list before choosing."
                )
            found = topology_reference(
                self.conn, body, "Face", index,
                hint="Call catia_list_faces on this body and pick one of its indices.",
            )
            # Coordinates drawn on a face are in that face's own frame, and the
            # frame cannot be read back through automation (measuring the
            # 2D axis origin fails). Say so, because a wrong guess does not
            # error - the pocket simply removes nothing.
            return found.reference, (
                f"Face.{index} of the solid (sketch coordinates are in that "
                "face's own frame, not global - prefer the offset form when the "
                "face is parallel to a datum plane)"
            )

        if kind == "offset":
            base = str(plane.get("base", "xy")).strip().lower()
            if base not in PLANE_MAP:
                raise ArgumentRejected(
                    f"Unknown offset base '{plane.get('base')}'. Use 'xy', 'yz', or 'zx'."
                )
            distance = plane.get("distance", plane.get("offset", 0))
            if isinstance(distance, bool) or not isinstance(distance, (int, float)):
                raise ArgumentRejected(
                    "plane of type 'offset' needs a numeric 'distance' in mm "
                    f"(it may be negative), got {distance!r}."
                )
            distance = float(distance)
            return (
                self._reference_plane(part, body, base, distance),
                self._describe_plane(base, distance),
            )

        raise ArgumentRejected(
            f"Unknown plane type {plane.get('type')!r}. Use 'offset', 'face', or "
            "pass plane='xy' | 'yz' | 'zx'."
        )

    def rebuild_lost_sketch(self, part: Any, body: Any,
                            sketch_name: str | None) -> tuple[str | None, str]:
        """Re-create a sketch from the record made when it was drawn.

        A failed pad/pocket/hole rolls back, and whether CATIA takes the input
        sketch with it depends on the document's history: three failures of
        *identical* geometry in one acceptance run left the sketch in place twice
        and deleted it once (reported 2026-10-27). Disclosing that is not enough -
        the same error code then has two different recoveries, and a retry with
        the same name answers ``SKETCH_NOT_FOUND`` instead of ``NO_MATERIAL``. So
        the sketch is redrawn here from its recorded placement and drawing calls,
        the old name is aliased onto the new one, and a retry behaves exactly as
        it does in the case where the sketch survived.

        Returns ``(new name, "")`` or ``(None, why not)``. Nothing is guessed: a
        sketch whose support is not a datum plane, or which held an element this
        server cannot redraw from numbers alone, is left to the caller with the
        coordinates in the message.

        Since 0.3.193 an ARC is redrawn too. The record has held cx / cy /
        radius / start_rad / sweep_rad since 0.3.156, which is exactly what
        ``CreateCircle(cx, cy, r, start, end)`` takes - so the old "an arc,
        whose start angle is not in the record" reason was false, and the
        2026-12-13 report paid for it by redrawing a 9-segment outline by hand
        (P1-3).
        """
        name = str(sketch_name or "")
        try:
            document = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            document = "?"
        if not name:
            return None, "which sketch was lost could not be read back"
        record = (getattr(self.conn, "sketch_outlines", None) or {}).get(
            f"{document}::{name}") or {}
        elements = record.get("elements") or []
        placement = record.get("placement")
        if not elements:
            return None, ("this session holds no drawing record for it - a sketch "
                          "that came from a reopened file has none")
        if not placement:
            return None, ("it was drawn on a support that is not a datum plane, and "
                          "whose frame this server cannot reproduce")
        for element in elements:
            kind = str(element.get("kind"))
            if kind == "spline":
                # Replayable only from 0.3.81 on, when the record started keeping
                # the control points. An older record says how many points the
                # spline had and nothing about where they were, and guessing a
                # profile is worse than saying it cannot be done.
                if len(element.get("pts") or []) < 2:
                    return None, ("it held a spline whose record kept the point "
                                  "COUNT but not the coordinates (records written "
                                  "before 0.3.81), so there is nothing to redraw it "
                                  "from")
                continue
            if kind not in ("line", "rectangle", "circle", "point", "arc"):
                return None, (f"it held a {kind}, which cannot be redrawn from a "
                              "record")
        try:
            if str(placement.get("base")) == "frame":
                # The record stores the frame as ``base: "frame"`` (the form the
                # GSD side replays), while _resolve_support reads ``type``. It
                # used to be forwarded as-is, so re-creating a frame sketch
                # answered "Unknown plane type None" about a sketch whose
                # creation had just been accepted - the recovery path refusing a
                # plane type the creating path documents (reported 2026-11-07,
                # P5, on a 109-step run where the side section was a frame).
                support_ref = self._resolve_support(part, body, {
                    "type": "frame",
                    "origin": placement.get("origin"),
                    "u": placement.get("u"),
                    "v": placement.get("v"),
                }, None)[0]
            else:
                support_ref = self._resolve_support(
                    part, body, placement["base"], placement.get("distance"))[0]
        except Exception as exc:  # noqa: BLE001 - nothing was changed
            return None, f"its plane could not be re-created: {str(exc)[:90]}"
        sketch = None
        try:
            sketch = body.Sketches.Add(support_ref)
            factory = sketch.OpenEdition()
            for element in elements:
                self._replay_element(factory, element)
            sketch.CloseEdition()
            # Update the SKETCH, not the whole part (0.3.93). This runs on a part
            # that has just failed a feature - the reason the sketch is missing -
            # so `part.Update()` can still fail on whatever else is wrong, and it
            # did: the 2026-11-10 reply said "it could NOT be re-created ...
            # 方法 Update 失败" about a sketch whose drawing calls had all worked.
            # The rebuild is worth keeping even when the tree is still broken; the
            # sketch's own update is the one that says whether IT is sound.
            try:
                part.UpdateObject(sketch)
            except Exception:  # noqa: BLE001 - the part may be in error elsewhere
                # Nothing to lose by asking for the whole update: if it succeeds
                # the sketch is updated as well, and if it fails the caller learns
                # that from the feature that broke, not from this rebuild.
                try:
                    part.Update()
                except Exception:  # noqa: BLE001 - reported by the caller
                    pass
        except Exception as exc:  # noqa: BLE001
            try:
                if sketch is not None:
                    sketch.CloseEdition()
            except Exception:  # noqa: BLE001
                pass
            return None, f"redrawing it failed: {str(exc).splitlines()[0][:90]}"
        new_name = str(sketch.Name)
        # Keep the record under the new name too, so a second rollback on the
        # rebuilt sketch can rebuild it again instead of running out of record.
        fresh = self._outline_record(self._sketch_key(new_name))
        if fresh is not None:
            fresh["placement"] = placement
            fresh["elements"] = [dict(element) for element in elements]
        # `_drawn` is a SECOND store, and it is the one catia_sketch_get_geometry
        # reads for drawn_this_session. It was not migrated, so after a rebuild
        # the record stayed under the dead name: the read tool found nothing, the
        # loft's per-section point count (which can only come from this record -
        # CATIA cannot read a spline's points back) silently stopped comparing,
        # and the 0.3.77 safeguard was off exactly on the sections that had been
        # through a rollback (reported 2026-11-08, M6).
        self._drawn[self._sketch_key(new_name)] = [dict(element)
                                                   for element in elements]
        # One writer, one rule: every name that pointed at the sketch CATIA just
        # deleted is re-pointed at the rebuild, so a caller that still holds
        # 草图.2 keeps resolving however many rebuilds happen (reported 2026-10-27:
        # the mapping only held one hop, so the third retry answered
        # SKETCH_NOT_FOUND while the sketch was in the tree as 草图.4).
        linker = getattr(self.conn, "note_sketch_alias", None)
        if linker is not None:
            try:
                linker(name, new_name, document=document)
            except Exception:  # noqa: BLE001 - the mapping is a convenience
                pass
        else:
            aliases = getattr(self.conn, "sketch_aliases", None)
            if aliases is None:
                aliases = {}
                try:
                    self.conn.sketch_aliases = aliases
                except Exception:  # noqa: BLE001
                    aliases = None
            if aliases is not None:
                aliases[f"{document}::{name}"] = new_name
        try:
            self.conn.last_sketch = sketch
        except Exception:  # noqa: BLE001
            pass
        return new_name, ""

    @staticmethod
    def _replay_element(factory: Any, element: dict[str, Any]) -> None:
        """Redraw one recorded element. Only the kinds the record is exact for."""
        kind = str(element.get("kind"))
        if kind == "line":
            factory.CreateLine(element["x1"], element["y1"],
                               element["x2"], element["y2"])
        elif kind == "rectangle":
            x1, y1 = element["x1"], element["y1"]
            x2, y2 = element["x2"], element["y2"]
            for ax, ay, bx, by in ((x1, y1, x2, y1), (x2, y1, x2, y2),
                                   (x2, y2, x1, y2), (x1, y2, x1, y1)):
                factory.CreateLine(ax, ay, bx, by)
        elif kind == "circle":
            factory.CreateClosedCircle(element["cx"], element["cy"],
                                       element["radius"])
        elif kind == "arc":
            # ARC IS REPLAYABLE AND WAS NOT (2026-12-13 report, P1-3). The
            # record has carried cx / cy / radius / start_rad / sweep_rad since
            # 0.3.156, and an arc is drawn by exactly the same call _draw_arc
            # makes: CreateCircle with start and end left open. Leaving it out
            # meant a lost sketch whose only curved element was an arc answered
            # "it held a arc, which cannot be redrawn from a record" and quoted
            # the centre and radius it had just declined to use - the report's
            # 9-segment outline had to be redrawn by hand.
            start = float(element["start_rad"])
            sweep = float(element.get("sweep_rad") or 0.0)
            if sweep == 0.0:
                raise PreconditionRejected(
                    "the record holds no sweep for this arc, so it cannot be "
                    "redrawn")
            factory.CreateCircle(element["cx"], element["cy"], element["radius"],
                                 start, start + sweep)
        elif kind == "point":
            point = factory.CreatePoint(element["x"], element["y"])
            try:
                point.Construction = bool(element.get("construction", False))
            except Exception:  # noqa: BLE001 - construction is the default
                pass
        elif kind == "spline":
            control = [[float(x), float(y)] for x, y in element.get("pts") or []]
            if len(control) < 2:
                raise PreconditionRejected(
                    "the record holds no control points for this spline, so it "
                    "cannot be redrawn")
            # Same closure rule as the drawing call: repeating the first point
            # keeps it ONE curve. Appending a line back to the start makes two
            # entities, and a loft section has to be a single curve.
            if element.get("closed") and len(control) >= 3:
                control.append(list(control[0]))
            points = [factory.CreatePoint(x, y) for x, y in control]
            factory.CreateSpline(points)

    @staticmethod
    def _shift_element(element: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
        """A copy of a recorded element moved by (dx, dy) in the sketch plane."""
        moved = dict(element)
        if dx == 0 and dy == 0:
            return moved
        kind = str(moved.get("kind"))
        if kind in ("line", "rectangle"):
            moved["x1"] = float(moved["x1"]) + dx
            moved["y1"] = float(moved["y1"]) + dy
            moved["x2"] = float(moved["x2"]) + dx
            moved["y2"] = float(moved["y2"]) + dy
        elif kind == "circle":
            moved["cx"] = float(moved["cx"]) + dx
            moved["cy"] = float(moved["cy"]) + dy
        elif kind == "arc":
            moved["cx"] = float(moved["cx"]) + dx
            moved["cy"] = float(moved["cy"]) + dy
        elif kind == "point":
            moved["x"] = float(moved["x"]) + dx
            moved["y"] = float(moved["y"]) + dy
        elif kind == "spline":
            moved["pts"] = [[float(x) + dx, float(y) + dy]
                            for x, y in moved.get("pts") or []]
        return moved

    def _copy_sketch(self, args: dict[str, Any]) -> str:
        """Replay one sketch's recorded geometry into a new sketch on a plane.

        The tutorial step this exists for is "copy the profile, paste it on the
        next plane, 72 degrees round". The coordinates have to come from the
        RECORD: a Point2D exposes no readable X/Y on this build, so the sketch
        cannot be interrogated, only replayed. That is also why the limits are
        stated in the reply instead of being discovered later - a reopened sketch
        has no record, and a constraint that moved a point is not reproduced.
        """
        self.conn.ensure_connected()
        source = str(args["source"])
        plane = args["plane"]
        raw_offset = args.get("offset") or [0, 0]
        dx, dy = float(raw_offset[0]), float(raw_offset[1])

        elements = self._drawn.get(self._sketch_key(source))
        if not elements:
            recorded = sorted({key.split("::", 1)[-1] for key in self._drawn
                               if self._drawn.get(key)})
            raise ArgumentRejected(
                f"No drawn geometry is recorded for '{source}', so there is nothing "
                "to replay. The record only covers sketches drawn by these tools in "
                "THIS session: a sketch reopened from disk cannot be read back (a "
                "Point2D has no readable coordinates on this build), and copying it "
                "would mean inventing the geometry. "
                f"Sketches with a record now: {recorded or 'none'}.",
                code="SKETCH_NOT_RECORDED", stage="validate",
            )

        # A sketch still open for editing has to be closed first: creating the
        # copy opens a new edition, and two simultaneous OpenEdition sessions in
        # one body are not something this server tracks (the second would take
        # over _active_sketch and the first would be left open).
        source_note = ""
        active = getattr(self, "_active_sketch", None)
        if active is not None:
            try:
                if str(active.Name) == source:
                    self._close_sketch()
                    source_note = (" (the source was open for editing and was "
                                   "closed first)")
            except Exception:  # noqa: BLE001 - the copy is still worth trying
                source_note = ""

        # WHERE THE COPY LANDS (0.3.94). _create_sketch builds in the ACTIVE body,
        # so copying a profile meant for another solid put it back in the one you
        # were already in - the "label on its own body" case needed a
        # catia_set_active_body detour whose side effect (which body is active
        # afterwards) the caller then had to track. Here the body is named up
        # front and read back after the fact.
        body_note = ""
        wanted_body = args.get("target_body")
        if wanted_body:
            part = self.conn.get_active_part()
            body = self._named_body(part, str(wanted_body))
            try:
                part.InWorkObject = body
            except Exception:  # noqa: BLE001 - the parent read below is the check
                pass
            self.conn.active_body = body
            body_note = " in body '%s'" % body.Name

        self._create_sketch(plane=plane)
        if wanted_body:
            # ASK THE BODY, NOT THE SKETCH (0.3.95). 0.3.94 read
            # `sketch.Parent.Name` and compared it to the body's - but on B30
            # `Sketch.Parent` is the **Sketches collection**, whose Name is
            # literally "Sketches" (measured 2026-11-10: 草图.1 -> Sketches ->
            # 零件几何体 -> Bodies -> Part -> document), so the comparison could
            # never match and every single call ended with "the copy is in the
            # wrong body" while the copy was exactly where it was asked to go
            # (reported 2/2, with the pad landing in the right body at the right
            # volume). The question is membership - "is it in THIS body" - so it
            # is asked of that body's own collection.
            owner = self._body_holding(self.conn.get_active_part(),
                                       self._active_sketch)
            if owner is not None and owner != str(body.Name):
                body_note = (
                    " in body '%s' - WARNING: the copy is in '%s' instead, so the "
                    "switch did not take; do not pad from it until it is moved"
                    % (body.Name, owner)
                )
        target = str(self._active_sketch.Name)
        rename_note = ""
        wanted = args.get("name")
        if wanted:
            before = target
            try:
                self._active_sketch.Name = str(wanted)
                target = str(self._active_sketch.Name)
                rename_note = self._make_sketch_name_unique(
                    self.conn.get_active_part(), self._active_sketch)
                target = str(self._active_sketch.Name)
                self._rekey_records(before, target)
            except Exception as error:  # noqa: BLE001 - the copy keeps its name
                rename_note = (f" Could not rename it to '{wanted}' "
                               f"({str(error).splitlines()[0][:60]}).")

        factory = self._active_factory
        count = 0
        for element in elements:
            moved = self._shift_element(dict(element), dx, dy)
            self._replay_element(factory, moved)
            # Record it again, so the copy can itself be copied and used as a
            # loft section - a record that stops at the original makes the second
            # copy impossible for no reason.
            self._note_element(**moved)
            count += 1

        closed = self._close_sketch()
        where = f"offset by ({dx:g}, {dy:g}) mm" if (dx or dy) else "unchanged"
        msg = (
            f"Sketch '{target}' created as a copy of '{source}' "
            f"({count} element(s), 2D coordinates {where}) on the new plane"
            f"{body_note}{source_note}{rename_note}. " + str(closed)
            + self._copy_placement_note(target)
            + " The copy holds the coordinates that were PASSED IN, not the ones "
            "CATIA solved to: constraints on the original are not carried over, so "
            "if the source was constrained after drawing, check the copy with "
            "catia_sketch_get_geometry before using it as a loft section."
        )
        return success_result(
            "catia_sketch_copy",
            msg,
            data={"sketch_name": str(target), "source": str(source), "elements": count},
            modified=True,
        )

    def _copy_placement_note(self, target: str) -> str:
        """Where the copy landed in global XYZ, when the frame is known.

        The 2026-11-09 report had to derive this by hand - a copy onto a plane
        rotated by 72 degrees moves a point at radius r by 2*r*sin(36), and the
        measured 7.0534 mm was the only evidence the copy landed on the right
        side. Printing the coordinates is cheaper than that derivation, and the
        reply says which frame they came from, because a reconstructed frame is
        a claim that has to be checked (the GSD side does that with a probe
        point when it hands coordinates over).
        """
        outlines = getattr(self.conn, "sketch_outlines", None)
        if not isinstance(outlines, dict):
            return ""
        record = outlines.get(self._sketch_key(target)) or {}
        placement = record.get("placement")
        if not isinstance(placement, dict):
            return (" Its 2D coordinates cannot be turned into global XYZ here "
                    "(no frame for that plane), so check the placement by "
                    "measuring the copy against the original.")
        points: list[list[float]] = []
        for element in record.get("elements") or []:
            for x, y in self._element_points(dict(element))[:2]:
                world = point_world(placement, x, y)
                if world:
                    points.append(world)
            if len(points) >= 3:
                break
        if not points:
            return ""
        listed = "; ".join(
            "(%g, %g, %g)" % tuple(round(c, 4) for c in point) for point in points)
        derived = placement.get("derived")
        if derived:
            return (f" Where it landed, computed from {derived}: {listed} mm. "
                    "That frame is reconstructed from the plane's construction, "
                    "not read back (this build cannot read a sketch frame), so "
                    "check it with catia_measure_distance against the original "
                    "before relying on it.")
        return f" Key points in global XYZ: {listed} mm."

    def _create_sketch(self, plane: Any = "xy", offset: float | None = None,
                       name: str | None = None) -> str:
        # Checked before the session is opened: a name that is already in use has
        # to be a refusal, not a silent 草图.1#2 - a plan written against a name
        # the caller chose is exactly what this parameter exists for.
        wanted = None
        if name is not None:
            wanted = str(name).strip()
            if not wanted:
                raise ArgumentRejected(
                    "name was given but is empty. Pass the sketch name you want, "
                    "or leave it out to let CATIA number it. Nothing was created.",
                    code="BAD_ARGUMENT", stage="validate")
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()

        # Built by _resolve_support (below) when the support is a frame. Cleared
        # here so a sketch on 'xy' after a frame sketch does not inherit the
        # previous sketch's scaffolding names.
        self._last_frame_scaffold = None
        ref, where = self._resolve_support(part, body, plane, offset)

        # Create the sketch on the plane
        sketches = body.Sketches
        sketch = sketches.Add(ref)
        request_note = ""
        if wanted is not None:
            taken = self._all_sketch_names(part)
            # A hit means somebody else already holds it: this sketch has just
            # arrived under CATIA's own number.
            if any(existing == wanted for existing in taken):
                # The empty sketch goes. 0.3.135 left it and said "Nothing was
                # kept" - and the next list_features showed 'TopSection_new' in
                # the tree (2026-11-15 report N4), which is a rollback contract
                # regressing on the one path that exists to keep the model clean.
                removed = self._discard_sketch(sketch)
                leftover = "" if removed else (
                    " The sketch just created could NOT be deleted and is still "
                    f"in the tree as '{getattr(sketch, 'Name', '?')}' - remove it "
                    "with catia_delete_feature.")
                raise ArgumentRejected(
                    f"This part already holds a sketch named '{wanted}' - every "
                    "by-name tool (loft sections, pad, delete_feature, "
                    "sketch_edit) would reach one of the two at random, which is "
                    "the bug that made new sketches rename themselves. "
                    + ("The empty sketch this call had just created was DELETED "
                       "again, so the part is unchanged."
                       if removed else "Nothing was drawn, but the model is NOT "
                                       "unchanged:")
                    + leftover
                    + " Pick another `name`, or read the ones in use with "
                      "catia_list_features (its 'sketches' array).",
                    code="SKETCH_NAME_TAKEN", stage="execute",
                    modified=not removed,
                    data={"name": wanted, "sketches": taken[:40],
                          "removed": removed})
            try:
                sketch.Name = wanted
                part.UpdateObject(sketch)
                request_note = f" Named '{wanted}' as asked."
            except Exception as error:  # noqa: BLE001 - reported, not hidden
                request_note = (f" WARNING: the name '{wanted}' could not be "
                                f"applied ({str(error).splitlines()[0][:80]}); the "
                                f"sketch is called '{sketch.Name}'.")
        rename_note = self._make_sketch_name_unique(part, sketch)

        # Open the sketch for editing
        self._active_sketch = sketch
        self._sketch_part = part
        self._active_factory = sketch.OpenEdition()
        # Where this sketch sits, so GSD can place its outline in 3D later.
        # Keyed by document too, and reset here: a record that is not cleared
        # would carry the previous sketch's elements into this one's echo.
        key = self._sketch_key(str(sketch.Name))
        self._drawn[key] = []
        try:
            self._last_geom_count = int(sketch.GeometricElements.Count)
        except Exception:  # noqa: BLE001 - spans are then simply unknown
            self._last_geom_count = None
        placement = self._placement_of(plane, offset)
        if placement is None:
            placement = self._angled_placement(plane)
        # Kept on the instance as well as in the outline record: a caller that
        # draws a sketch and then wants to turn its 2D points into world XYZ
        # (the deviation probes do) needs the frame of the sketch it just made,
        # and reading it back out of the record means knowing the record's key.
        self._last_placement = placement
        record = self._outline_record(key)
        if record is not None:
            record["placement"] = placement
            record["elements"] = []
        # Remember it by identity: body.Sketches is ordered by tree position,
        # not by creation, so a later feature cannot find "the sketch I just
        # made" by index. Recording it here is what makes pad/pocket/shallow
        # features land on the intended profile in a multi-sketch part.
        self.conn.last_sketch = sketch
        # The sketch is now in edit mode, and CATIA will not delete an open
        # sketch (0.3.113). Recorded on the CONNECTION because the delete lives
        # in another tool class.
        self.conn.open_sketch = str(sketch.Name)
        self._profile_ends = []
        # How many CLOSED curves were drawn (a circle, or a spline closed on
        # itself). They have no free end, so they contribute nothing to the
        # pairing - which is why a sketch holding only one circle answered
        # closed:null ("nothing recorded") instead of "closed". Reported
        # 2026-11-08, P1-1, as the same "the pairing does not see this kind of
        # element" problem.
        self._profile_closed_curves = 0
        # The frame's datum plane and its 3 points now take the sketch's name, so
        # a later delete can find them by name alone (see _rename_frame_scaffold).
        if getattr(self, "_last_frame_scaffold", None):
            provisional = str(self._last_frame_scaffold.get("plane_name") or "")
            final = self._rename_frame_scaffold(sketch)
            if provisional and provisional != final:
                where = where.replace(provisional, final)

        msg = (f"Sketch '{sketch.Name}' created on {where}. "
               f"{self._axis_note(plane, placement)}."
               + self._origin_note(placement)
               + " Ready for geometry."
               + request_note + rename_note)
        return success_result(
            "catia_create_sketch",
            msg,
            data={"sketch_name": str(sketch.Name), "plane": str(plane)},
            modified=True,
        )

    def _resolve_face_support(self, part: Any, body: Any, selector: Any) -> tuple[Any, str]:
        """Resolve a face fingerprint/selector to a planar Face reference."""
        from catia_mcp.tools.part_design import PartDesignTools

        pd = PartDesignTools(self.conn)
        res = pd._resolve_face({"selector": selector, "body_name": getattr(body, "Name", None)})
        if not isinstance(res, dict) or not res.get("ok"):
            msg = res.get("message", f"Could not resolve face {selector!r}.") if isinstance(res, dict) else str(res)
            code = res.get("code", "SELECTOR_NO_MATCH") if isinstance(res, dict) else "SELECTOR_NO_MATCH"
            raise ArgumentRejected(msg, code=code, stage="validate", modified=False)
        data = res["data"]
        face_info = data.get("face") or {}
        if face_info.get("kind") != "planar" and not face_info.get("normal"):
            raise ArgumentRejected(
                f"Resolved face {data.get('resolved')} is {face_info.get('kind', 'non-planar')}, "
                "not planar, so a sketch cannot be supported by it.",
                code="SUPPORT_NOT_PLANAR", stage="validate", modified=False,
            )
        idx = int(data["index"])
        found = topology_reference(
            self.conn, body, "Face", idx,
            hint="Call catia_list_faces to refresh current face fingerprints.",
        )
        return found.reference, (
            f"Face.{idx} ({data.get('fingerprint')}) of the solid "
            "(resolved by fingerprint; sketch coordinates are in that face's own frame)"
        )

    def _rename_frame_scaffold(self, sketch: Any) -> str:
        """Name a frame's datum plane and its three points after the sketch.

        WHY A NAME AND NOT A LOOKUP (measured on B30 2026-11-18, probe v0454):
        the ownership cannot be asked afterwards. ``Sketch.Plane`` and
        ``Sketch.Support`` do not exist ('Add.Plane'), ``AbsoluteAxis`` answers
        no GetAxisData / Origin, and the plane built by ``AddNewPlane3Points``
        has no FirstPoint / SecondPoint / ThirdPoint ('Item.FirstPoint'). The
        three points come out of ``AddNewPointCoord`` unnamed, as 点.1..点.3.
        So every frame sketch used to leave four anonymous tree elements that
        nothing could tie back to it - which is why the 2026-11-17 report's 20+
        frame sketches accumulated and could not be cleaned in a batch.

        A name survives a save and reopen, and it is what the delete path reads
        (``catia_delete_feature(..., cleanup_frame_datum=true)``). The name is
        read back after writing it: the value in the reply is the one CATIA
        kept, not the one we asked for.
        """
        scaffold = getattr(self, "_last_frame_scaffold", None)
        if not scaffold:
            return "Datum_frame"
        part = getattr(self, "_sketch_part", None)
        try:
            body = self.conn.get_active_part_body()
        except Exception:  # noqa: BLE001 - no body, keep the names CATIA gave
            return str(getattr(scaffold["plane"], "Name", "Datum_frame") or
                       "Datum_frame")
        base = f"{sketch.Name}_FRAME"
        plane = scaffold["plane"]
        try:
            plane.Name = self._free_feature_name(body, base)
            part.UpdateObject(plane)
        except Exception:  # noqa: BLE001 - the reply reports the name in use
            pass
        final = str(getattr(plane, "Name", base) or base)
        for index, point in enumerate(scaffold["points"]):
            suffix = "OUV"[index] if index < 3 else str(index + 1)
            try:
                point.Name = self._free_feature_name(body, f"{final}.{suffix}")
                part.UpdateObject(point)
            except Exception:  # noqa: BLE001 - one name, not the sketch
                continue
        self._last_frame_scaffold = None
        return final

    def _discard_sketch(self, sketch: Any) -> bool:
        """Delete a sketch this call just created, and say whether it went.

        Used by the name refusal, which must leave the part exactly as it found
        it. Measured on B30 2026-11-15: the selection route deletes an
        unreferenced sketch (and an empty geometrical set), while
        ``Sketches.Remove`` / ``HybridBodies.Remove`` do not exist on this build
        - both answer ``<unknown>.Remove``. So the delete goes through the
        selection, the same route catia_delete_feature takes.
        """
        try:
            selection = self.conn.active_document.Selection
            selection.Clear()
            selection.Add(sketch)
            selection.Delete()
            selection.Clear()
            return True
        except Exception:  # noqa: BLE001 - the caller reports what happened
            return False

    @classmethod
    def _all_sketch_names(cls, part: Any) -> list[str]:
        """Every sketch name in the PART: all bodies, and nested geometrical sets."""
        names: list[str] = []

        def collect(holder: Any, depth: int = 0) -> None:
            if depth > 4:
                return
            for collection in ("Sketches", "HybridSketches"):
                try:
                    items = getattr(holder, collection)
                except Exception:  # noqa: BLE001 - the holder has no such list
                    continue
                for i in range(1, items.Count + 1):
                    try:
                        names.append(str(items.Item(i).Name))
                    except Exception:  # noqa: BLE001 - one item, not the rest
                        continue
            try:
                sets = holder.HybridBodies
            except Exception:  # noqa: BLE001 - no nested sets here
                return
            for i in range(1, sets.Count + 1):
                try:
                    collect(sets.Item(i), depth + 1)
                except Exception:  # noqa: BLE001 - one set, not the rest
                    continue

        try:
            for i in range(1, part.Bodies.Count + 1):
                collect(part.Bodies.Item(i))
            for i in range(1, part.HybridBodies.Count + 1):
                collect(part.HybridBodies.Item(i))
        except Exception:  # noqa: BLE001 - an unreadable tree answers "unknown"
            return names
        return names

    def _body_holding(self, part: Any, sketch: Any) -> str | None:
        """Name of the body whose ``Sketches`` collection holds this sketch.

        NOT ``sketch.Parent.Name``: that is the collection ("Sketches"), one level
        below the body. Membership is the question a caller's "which body did it
        land in" actually asks, so it is asked of each body's own collection -
        identity first, name second, because a part can hold two sketches with the
        same name after a rollback.

        None means "could not tell", which is not "wrong body": an unreadable
        answer must never turn into a warning.
        """
        try:
            wanted = str(sketch.Name)
        except Exception:  # noqa: BLE001
            return None
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        rows: list[tuple[str, Any]] = []
        for i in range(1, int(getattr(bodies, "Count", 0)) + 1):
            try:
                body = bodies.Item(i)
                sketches = body.Sketches
            except Exception:  # noqa: BLE001
                continue
            for j in range(1, int(getattr(sketches, "Count", 0)) + 1):
                try:
                    rows.append((str(body.Name), sketches.Item(j)))
                except Exception:  # noqa: BLE001
                    continue
        # IDENTITY FIRST, ACROSS ALL BODIES. A part can hold two sketches with the
        # same name after a rollback, and a name match taken in body order would
        # answer with whichever came first - the wrong body, confidently.
        for name, entry in rows:
            try:
                if entry == sketch:
                    return name
            except Exception:  # noqa: BLE001
                continue
        for name, entry in rows:
            try:
                if str(entry.Name) == wanted:
                    return name
            except Exception:  # noqa: BLE001
                continue
        return None

    def _named_body(self, part: Any, name: str) -> Any:
        """An existing solid body by name, or a refusal that lists them.

        Part design keeps its own copy of this: the two tool classes do not call
        into each other (a Sketcher that needed PartDesignTools to name a body
        would fail on any connection that built only one of them).
        """
        bodies = part.Bodies
        for i in range(1, int(getattr(bodies, "Count", 0)) + 1):
            candidate = bodies.Item(i)
            if str(candidate.Name) == name:
                return candidate
        try:
            return bodies.Item(name)
        except Exception:  # noqa: BLE001 - the list is the useful part
            names = ", ".join(str(bodies.Item(i).Name)
                              for i in range(1, int(getattr(bodies, "Count", 0)) + 1))
            raise ArgumentRejected(
                f"No body named '{name}', so the copy has nowhere to go. Bodies: "
                f"{names or 'none'}.",
                code="BODY_NOT_FOUND", stage="validate",
            ) from None

    def _make_sketch_name_unique(self, part: Any, sketch: Any) -> str:
        """Rename a new sketch whose name the PART already uses, and say so.

        CATIA numbers a new sketch from its own counter and does not check for a
        conflict: after rollbacks, body switches and document changes one part
        can end up holding two ``草图.1`` and two ``草图.2`` (reported 2026-11-08,
        N2 - six sketches listed as 草图.1 / 草图.3 / 草图.2 / 草图.4 / 草图.1 /
        草图.2). Everything downstream is BY NAME - loft sections, pad's
        ``feature_name``, delete_feature, sketch_edit - so a duplicate silently
        re-points at the other object mid-session, and the drawing record keyed
        by ``document::name`` merges the two profiles, which is why
        ``catia_sketch_get_geometry`` then described a 4-line rectangle as a
        7-point spline.

        The rename is measured to work on B30 (``Sketch.Name`` is settable, and
        CATIA goes on numbering from its own counter, so this check has to run
        every time rather than once).
        """
        try:
            names = self._all_sketch_names(part)
            current = str(sketch.Name)
        except Exception:  # noqa: BLE001 - nothing to rename by
            return ""
        if names.count(current) <= 1:
            return ""
        suffix = 2
        while f"{current}#{suffix}" in names:
            suffix += 1
        renamed = f"{current}#{suffix}"
        try:
            sketch.Name = renamed
            try:
                part.UpdateObject(sketch)
            except Exception:  # noqa: BLE001 - the rename already took
                pass
        except Exception:  # noqa: BLE001 - read-only on some builds
            return (f" WARNING: '{current}' is also the name of another node in "
                    "this part and renaming this one failed - every by-name tool "
                    "may reach either of them, so refer to it by index or rename "
                    "it by hand before building on it")
        return (f" It was renamed to '{renamed}': the part already held a "
                f"'{current}', and every by-name tool would otherwise reach one "
                "of the two at random")
