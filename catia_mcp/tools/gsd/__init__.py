"""Generative Shape Design (GSD) tools for CATIA V5.

Wireframe and surface creation via Part.HybridShapeFactory:
points, lines, planes, 3D splines, circles, projections, intersections,
multi-sections surface (loft), sweep, extrude, revolve, fill, blend, offset,
join, split, trim, symmetry — plus ThickSurface/CloseSurface to turn
surfaces back into Part Design solids.

All GSD features live in a Geometrical Set (HybridBody). Elements are
addressed by their tree name; most creation tools accept an optional
'name' to rename the result so later tools can reference it.
All dimensions are in millimeters, angles in degrees.
"""

from __future__ import annotations

from catia_mcp.tools._schemas.gsd import get_tool_definitions as _get_gsd_tool_definitions

import json
import math
import os
import re
from typing import Any

from catia_mcp import dialogs, fidelity
from catia_mcp.connection import CATIAConnection
from catia_mcp.sketch_frames import ORIGIN_AXIS, plane_angle_frame, point_world
from catia_mcp.results import (ArgumentOutOfRange, ArgumentRejected,
                               CodedError, PreconditionRejected,
                               envelope_message, operation_result,
                               success_result)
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
from catia_mcp.tools.gsd.wireframe import GSDWireframeMixin
from catia_mcp.tools.gsd.sweeps import GSDSweepsMixin
from catia_mcp.tools.gsd.engrave import GSDEngraveMixin
from catia_mcp.tools.gsd.surfaces_and_ops import GSDSurfacesMixin


class GSDTools(
    GSDWireframeMixin,
    GSDSweepsMixin,
    GSDEngraveMixin,
    GSDSurfacesMixin,
):
    """Tools for Generative Shape Design (wireframe & surface) in CATIA V5."""

    DEFAULT_GEOSET = "GSD_Set"

    #: Tools of this class that carry a semantic check catia_run_plan can pre-run
    #: (see planner's _semantic_problems). A station table is the one part of a
    #: variable sweep that cannot be inspected afterwards, so a bad one must be
    #: refused BEFORE the plan builds twenty helpers - not at the station it
    #: happens to reach.
    PRE_CHECKS = {"catia_solid_sweep_variable": "_precheck_sweep"}

    def _precheck_sweep(self, args: dict[str, Any]) -> None:
        """Refuse a station table the sweep itself would refuse.

        Calls the same pure function the tool calls, so the reading of
        ``[r, ...]`` / ``[[t, r], ...]`` / ``[[t, rx, ry], ...]`` cannot diverge
        between the dry run and the build. A missing or non-list ``sections`` is
        left to the schema, which already names it.
        """
        sections = args.get("sections")
        if not isinstance(sections, (list, tuple)):
            return
        self._sweep_stations(sections)
        axis = args.get("major_axis")
        if axis is None:
            return
        if not isinstance(axis, (list, tuple)) or len(axis) != 3:
            raise ArgumentRejected(
                "'major_axis' must be [x, y, z] - a direction in mm, not a "
                "point. Nothing was created.", code="BAD_MAJOR_AXIS",
                stage="validate")
        try:
            values = [float(value) for value in axis]
        except (TypeError, ValueError) as error:
            raise ArgumentRejected(
                f"'major_axis' is not numeric: {axis!r}. Nothing was created.",
                code="BAD_MAJOR_AXIS", stage="validate") from error
        if math.sqrt(sum(value * value for value in values)) < 1e-9:
            raise ArgumentRejected(
                "'major_axis' is the zero vector, which has no direction. "
                "Nothing was created.", code="BAD_MAJOR_AXIS", stage="validate")

    # Below this a fill is not a face, it is the degenerate result of boundaries
    # that do not close a region (measured 2026-11-09: an open 25.0000 mm line
    # came back as a face with no area at all, while a real closed loop measured
    # 314.1593 mm2). 0.001 mm2 is 30 micrometres square - below anything a caller
    # can mean, above the noise of a legitimate tiny patch.
    _FILL_MIN_AREA_MM2 = 0.001

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        self._active_geoset_name: str | None = None
        # Which document the remembered geoset belongs to. CATIA reuses the
        # auto-name 几何图形集.1 / Part1 in every new part, so a name alone
        # cannot tell a fresh document from the one that is gone.
        self._active_geoset_doc: str | None = None
        # How many point features the CURRENT call turned coordinates into.
        # Every one of them is a real tree element, which is the whole reason a
        # 90-point spline leaves 91 elements behind; the count goes into the
        # reply so the caller can see the cost instead of discovering it when
        # catia_gsd_list_elements prints 666 names (reported 2026-11-03).
        self._coordinate_points = 0
        # The names of those points, so the feature built from them can be
        # deleted together with them (catia_delete_feature cascade=true).
        self._coordinate_point_names: list[str] = []
        # The tool name of the current execute() call, so the shared
        # success-envelope helper answers with the actual tool name.
        self._current_tool: str | None = None

    # ────────────────────────────────────────────────────────────
    # Tool definitions
    # ────────────────────────────────────────────────────────────

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return _get_gsd_tool_definitions()


    # ────────────────────────────────────────────────────────────
    # Dispatch
    # ────────────────────────────────────────────────────────────

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        self._current_tool = tool_name
        arguments = _normalise_arguments(tool_name, arguments)
        problem = _missing_key_error(tool_name, arguments)
        if problem:
            raise ArgumentRejected(problem)
        match tool_name:
            case "catia_gsd_create_geoset":
                return self._create_geoset(arguments)
            case "catia_gsd_set_active_geoset":
                return self._set_active_geoset(arguments)
            case "catia_gsd_list_elements":
                return self._list_elements()
            case "catia_gsd_point":
                return self._point(arguments)
            case "catia_gsd_line":
                return self._line(arguments)
            case "catia_gsd_plane_offset":
                return self._plane_offset(arguments)
            case "catia_gsd_plane_3points":
                return self._plane_3points(arguments)
            case "catia_gsd_plane_normal_to_curve":
                return self._plane_normal_to_curve(arguments)
            case "catia_gsd_plane_angle":
                return self._plane_angle(arguments)
            case "catia_gsd_spline":
                return self._spline(arguments)
            case "catia_gsd_splines":
                return self._splines(arguments)
            case "catia_gsd_circle":
                return self._circle(arguments)
            case "catia_gsd_project":
                return self._project(arguments)
            case "catia_gsd_extract":
                return self._extract(arguments)
            case "catia_gsd_intersection":
                return self._intersection(arguments)
            case "catia_gsd_boundary":
                return self._boundary(arguments)
            case "catia_gsd_heal":
                return self._heal(arguments)
            case "catia_gsd_fillet_surface":
                return self._fillet_surface(arguments)
            case "catia_gsd_spine":
                return self._spine(arguments)
            case "catia_gsd_multi_section_surface":
                return self._multi_section_surface(arguments)
            case "catia_gsd_sweep":
                return self._sweep(arguments)
            case "catia_helix":
                return self._helix(arguments)
            case "catia_sweep_cut":
                return self._sweep_cut(arguments)
            case "catia_measure_deviation":
                return self._measure_deviation(arguments)
            case "catia_surface_probe":
                return self._surface_probe(arguments)
            case "catia_surface_engrave":
                # This is the most dialog-prone call in the package: it creates a
                # body, sweeps, closes a surface, runs a boolean that CONSUMES the
                # tool body, and then deletes four elements by name. Measured on
                # B30 2026-11-11 that a delete in the wrong order raises a modal
                # 警告, and a modal on this thread stops every later call, so the
                # boxes are answered while the work runs and the count is reported.
                with dialogs.watch() as boxes:
                    # A BOX THAT APPEARED BEFORE THE CALL FAILED STILL HAPPENED.
                    # The count used to be appended only on the success path, so
                    # a call that answered a 警告 and then threw reported nothing
                    # about the box - exactly the case where the caller most needs
                    # to know the operation was interfered with.
                    try:
                        reply = self._surface_engrave(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_solid_sweep_variable":
                with dialogs.watch() as boxes:
                    # Same reason as the tube case: a loft through generated
                    # circles can raise a modal, and a box answered before a
                    # failure is still a box that was answered.
                    try:
                        reply = self._solid_sweep_variable(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_solid_tube":
                with dialogs.watch() as boxes:
                    # Same reason as the engrave case: a sweep plus a CloseSurface
                    # can raise a modal, and a box answered before a failure is
                    # still a box that was answered.
                    try:
                        reply = self._solid_tube(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_curve_on_surface":
                with dialogs.watch() as boxes:
                    # Same reason as the engrave case above: a box answered
                    # before the failure is still a box that was answered.
                    try:
                        reply = self._curve_on_surface(arguments)
                    except Exception as error:                # noqa: BLE001
                        if boxes.clicks:
                            error.args = (str(error)
                                          + _answered_boxes("", boxes.clicks),)
                        raise
                return _answered_boxes(reply, boxes.clicks)
            case "catia_gsd_extrude":
                return self._extrude(arguments)
            case "catia_gsd_revolve":
                return self._revolve(arguments)
            case "catia_gsd_fill":
                return self._fill(arguments)
            case "catia_gsd_blend":
                return self._blend(arguments)
            case "catia_gsd_offset_surface":
                return self._offset_surface(arguments)
            case "catia_gsd_join":
                return self._join(arguments)
            case "catia_gsd_split":
                return self._split(arguments)
            case "catia_gsd_trim":
                return self._trim(arguments)
            case "catia_gsd_symmetry":
                return self._symmetry(arguments)
            case "catia_gsd_rotate":
                return self._rotate(arguments)
            case "catia_gsd_circ_pattern":
                return self._circ_pattern(arguments)
            case "catia_gsd_translate":
                return self._translate(arguments)
            case "catia_gsd_thick_surface":
                return self._thick_surface(arguments)
            case "catia_gsd_close_surface":
                return self._close_surface(arguments)
            case _:
                raise ArgumentRejected(f"Unknown GSD tool: {tool_name}")

    # ────────────────────────────────────────────────────────────
    # Helpers: geoset management and element resolution
    # ────────────────────────────────────────────────────────────

    def _factory(self) -> Any:
        return self.conn.get_active_part().HybridShapeFactory

    def _iter_geosets(self, hybrid_bodies: Any):
        """Yield all geometrical sets, including nested ones."""
        for i in range(1, hybrid_bodies.Count + 1):
            hb = hybrid_bodies.Item(i)
            yield hb
            try:
                yield from self._iter_geosets(hb.HybridBodies)
            except Exception:
                pass

    def _geoset_index(self, part: Any) -> list[tuple[Any, str | None, int]]:
        """(set, parent name, depth) for every set, nested ones included.

        ``_iter_geosets`` yields the same sets but loses WHERE each one sits, and
        that omission is the reported defect: 0.3.78 added ``parent`` to
        catia_gsd_create_geoset and the reading side never caught up, so a set
        created inside another came back flat next to it, with no field a caller
        could check (reported 2026-11-08, M2). Depth is 0 at the root.
        """
        found: list[tuple[Any, str | None, int]] = []

        def walk(collection: Any, parent: str | None, depth: int) -> None:
            try:
                count = int(collection.Count)
            except Exception:  # noqa: BLE001 - an empty body has none
                return
            for index in range(1, count + 1):
                hb = collection.Item(index)
                found.append((hb, parent, depth))
                try:
                    walk(hb.HybridBodies, str(hb.Name), depth + 1)
                except Exception:  # noqa: BLE001 - leaves have no collection
                    continue

        walk(part.HybridBodies, None, 0)
        return found

    @staticmethod
    def _unique_geoset_name(taken: list[str], wanted: str) -> tuple[str, str]:
        """(name to use, note when it had to change).

        Same rule the sketcher applies to a duplicate sketch name, because it is
        the same problem: ``Collection.Item(name)`` answers the FIRST match, so a
        second set called 'OUTER' made every later lookup by that name point at
        the wrong branch of the tree while catia_set_visibility happily hid both
        (reported 2026-11-08, M1 - N2 in a different namespace).
        """
        lowered = {str(name).casefold() for name in taken}
        if str(wanted).casefold() not in lowered:
            return wanted, ""
        for suffix in range(2, 1000):
            candidate = f"{wanted}#{suffix}"
            if candidate.casefold() not in lowered:
                return candidate, (
                    f" A geometrical set named '{wanted}' already exists in this "
                    f"part, so this one was named '{candidate}' instead - "
                    "Collection.Item(name) answers the first match, and two sets "
                    "with one name make every later lookup by name ambiguous.")
        return wanted, ""

    def _get_geoset(self) -> Any:
        """Get the active geometrical set, falling back to the first existing
        one, or creating a default one if the part has none."""
        part = self.conn.get_active_part()
        hbs = part.HybridBodies

        if self._active_geoset_name and self._active_geoset_doc != self._doc_name():
            # Another document is active: the remembered set belongs to the
            # previous one, and its name very likely exists here too. Keeping
            # the name would silently retarget the next GSD element.
            self._active_geoset_name = None
            self._active_geoset_doc = None

        if self._active_geoset_name:
            for hb in self._iter_geosets(hbs):
                if hb.Name == self._active_geoset_name:
                    return hb
            # The remembered geoset is gone (document changed) — fall through
            self._active_geoset_name = None
            self._active_geoset_doc = None

        if hbs.Count > 0:
            hb = hbs.Item(1)
        else:
            hb = hbs.Add()
            hb.Name = self.DEFAULT_GEOSET
        self._active_geoset_name = hb.Name
        self._active_geoset_doc = self._doc_name()
        return hb

    def _doc_name(self) -> str | None:
        """Name of the active document, or None if there is not one yet."""
        try:
            return self.conn.active_document.Name
        except Exception:  # noqa: BLE001 - only used to invalidate a cache
            return None

    def _find_element(self, name: str) -> Any:
        """Find a wireframe/surface element or sketch by its tree name.

        Search order: origin planes (xy/yz/zx aliases), hybrid shapes and
        sketches in all geometrical sets (nested included), then sketches
        in solid bodies.
        """
        part = self.conn.get_active_part()

        key = name.lower()
        if key in PLANE_MAP:
            return getattr(part.OriginElements, PLANE_MAP[key])

        # A sketch rebuilt after a rollback answers to the name the caller used
        # before it, in the Part Design tools and in the sketcher. GSD searched
        # the tree verbatim, so an element that `catia_pad` could resolve was
        # "not found" here (reported 2026-10-28).
        alias = self._sketch_alias(name)
        candidates = [name] if not alias or alias == name else [name, alias]
        for candidate in candidates:
            found = self._lookup_element(part, candidate)
            if found is not None:
                return found

        # Not found. A bare "not found" was a lie often enough (a 2026-10-23
        # report: after three new_part/close_document rounds in one session,
        # elements that catia_gsd_list_elements could see became unreachable
        # here) that the failure has to carry its own evidence: which document
        # was searched, what it holds, and whether the name is sitting in a
        # different open document.
        searched = self._element_names(part)
        active = self._doc_name() or "the active document"
        message = (
            f"Element '{name}' not found in '{active}'. Searched "
            f"{len(searched)} tree name(s)"
            + (f": {self._name_preview(searched)}" if searched else " (none)")
            + ". If the element is on screen, the call may be running against a "
            "document that is no longer active."
        )
        elsewhere = self._documents_holding(name)
        if elsewhere:
            message = (
                f"Element '{name}' is not in '{active}'; it is in "
                f"{', '.join(elsewhere)}. Bring that document to the front with "
                "catia_activate_document and retry. "
            ) + message
        elif alias:
            message += (f" '{name}' was re-created as '{alias}' after a rollback, "
                        f"and '{alias}' is not in the tree either.")
        else:
            message += " Use catia_gsd_list_elements to see available names."
        raise ArgumentRejected(message)

    def _lookup_element(self, part: Any, name: str) -> Any | None:
        """One pass over the tree for that exact name, or None.

        Each collection is asked for its Count first: ``Item(name)`` on an EMPTY
        collection raises, and a raise costs ~15 ms against ~1 ms for the count,
        so asking a GSD-only part for a sketch name used to be the expensive half
        of every lookup (measured 2026-11-03 while timing the loft's point guard:
        236 ms for ten sections, down from 460 ms once the empty collections were
        skipped).
        """
        for hb in self._iter_geosets(part.HybridBodies):
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    items = getattr(hb, collection)
                    if not items.Count:
                        continue
                    return items.Item(name)
                except Exception:  # noqa: BLE001 - the next collection may have it
                    pass

        bodies = part.Bodies
        for i in range(1, bodies.Count + 1):
            try:
                sketches = bodies.Item(i).Sketches
                if not sketches.Count:
                    continue
                return sketches.Item(name)
            except Exception:  # noqa: BLE001 - keep looking
                pass
        return None

    def _sketch_alias(self, name: str) -> str | None:
        """What this sketch name was rebuilt as, from the connection's table."""
        resolve = getattr(self.conn, "sketch_alias", None)
        return resolve(name) if resolve is not None else None

    def _element_names(self, part: Any) -> list[str]:
        """Every name the resolver can see in this part, for error messages."""
        names: list[str] = []
        for hb in self._iter_geosets(part.HybridBodies):
            for collection in ("HybridShapes", "HybridSketches"):
                try:
                    shapes = getattr(hb, collection)
                    for i in range(1, shapes.Count + 1):
                        names.append(shapes.Item(i).Name)
                except Exception:  # noqa: BLE001 - diagnostics only
                    continue
        try:
            bodies = part.Bodies
            for i in range(1, bodies.Count + 1):
                sketches = bodies.Item(i).Sketches
                for j in range(1, sketches.Count + 1):
                    names.append(sketches.Item(j).Name)
        except Exception:  # noqa: BLE001
            pass
        return names

    @staticmethod
    def _name_preview(names: list[str], limit: int = 12) -> str:
        shown = ", ".join(repr(n) for n in names[:limit])
        return shown + (f" (+{len(names) - limit} more)" if len(names) > limit else "")

    def _documents_holding(self, name: str) -> list[str]:
        """Names of the other open documents that do hold this element."""
        hits: list[str] = []
        try:
            docs = self.conn.documents
            active = self._doc_name()
            count = docs.Count
        except Exception:  # noqa: BLE001
            return hits
        for i in range(1, count + 1):
            try:
                doc = docs.Item(i)
                if doc.Name == active:
                    continue
                part = self.conn.part_of(doc)
                if name in self._element_names(part):
                    hits.append(doc.Name)
            except Exception:  # noqa: BLE001 - a Product document has no Part
                continue
        return hits

    _TOPO_NAME = re.compile(r"(edge|face|vertex)\s*\.\s*(\d+)", re.I)

    def _topology_reference(self, name: str) -> Any | None:
        """Resolve 'Edge.N' / 'Face.N' / 'Vertex.N' to a usable reference.

        Specs routinely loft from an existing solid's end-face edge ("loft from
        the Ø38.1 edge at x=254"), which has no tree name - the only handle is
        the indexed topology a search produces.

        A raw topological edge cannot be consumed by a loft: AddSectionToLoft
        rejects it ("invalid number of arguments", which is CATIA's misleading
        way of saying the type is wrong). Extracting it into a GSD curve first
        makes it a real section, so that happens here and the Extract lands in
        the active geometrical set.
        """
        match = self._TOPO_NAME.fullmatch(name.strip())
        if not match:
            return None
        kind = match.group(1).capitalize()      # Edge / Face / Vertex
        index = int(match.group(2))
        # A surface in a geometrical set has no body shape, so a body search
        # finds nothing and every "Edge.N" answered "the active body has no solid
        # shape yet" - true about the body, useless about the surface the caller
        # is pointing at. The set is searched instead (0.3.85).
        if kind == "Edge":
            body = None
            try:
                body = self.conn.get_active_part_body()
            except Exception:  # noqa: BLE001 - no body is exactly the case below
                body = None
            try:
                shaped = body is not None and int(body.Shapes.Count) > 0
            except Exception:  # noqa: BLE001
                # The body will not report its shapes - a test double, or a build
                # that hides the property. Keep the old path: switching to the set
                # search on a guess would change where Edge.N points.
                shaped = True
            if not shaped:
                return self._geoset_edge_reference(name)
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        sel = self.conn.hso
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, kind)
            total = sel.Count
            if not 1 <= index <= total:
                raise ArgumentOutOfRange(
                    f"'{name}' is out of range: the active body has {total} "
                    f"{kind.lower()}s. Use catia_list_edges / catia_list_faces."
                )
            raw = sel.Item(index).Reference
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

        # A vertex is already a point-like element; only edges and faces need
        # the Extract to become a curve/surface.
        if kind == "Vertex":
            return raw
        extract = self._factory().AddNewExtract(raw)
        try:
            # 1 = no propagation: this edge only, not the tangent chain.
            extract.PropagationType = 1
        except Exception:
            pass
        self._get_geoset().AppendHybridShape(extract)
        part.UpdateObject(extract)
        return part.CreateReferenceFromObject(extract)

    def _ref(self, name: str) -> Any:
        """Get a Reference to a named element."""
        part = self.conn.get_active_part()
        topology = self._topology_reference(name)
        if topology is not None:
            return topology
        return part.CreateReferenceFromObject(self._find_element(name))

    def _geoset_border_edges(self) -> tuple[Any, list[tuple[int, Any, float | None]]]:
        """Every surface-border edge in the active geometrical set.

        Returns the selection (left HOLDING the cells: a reference taken from
        ``Selection.Item(i).Reference`` dies the moment the selection is cleared,
        and a factory call given a dead reference answers "method failed" with no
        explanation) plus ``(index, reference, length)`` rows.

        Only ``Selection_BorderREdge`` rows come back. A GSD line's own edge sits
        in the same search and can measure exactly the same length as a border
        circle (measured on B30 2026-11-09: a 50 mm construction line and a
        r=7.96 border are both 50.0000), so an index over "all edges" points at
        the wrong element often enough to be unusable. ``WireREdge`` and
        ``BorderRVertex`` are CATIA's own labels for "not a surface border"
        (topo_search.construction_reason knows the rest).

        Lengths are read here, once, because the answer "which loop is the inner
        one" is a comparison of lengths and distances - a bare index would make
        the caller guess.
        """
        sel = self.conn.hso
        sel.Clear()
        house = self._get_geoset()
        sel.Add(house)
        search_topology(sel, "Edge")
        spa = None
        try:
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001 - lengths become None, nothing else
            pass
        rows: list[tuple[int, Any, float | None]] = []
        for i in range(1, int(getattr(sel, "Count", 0)) + 1):
            try:
                item = sel.Item(i)
                nls = str(item.Value.Name)
            except Exception:  # noqa: BLE001 - an unreadable cell is not a border
                continue
            if not nls.startswith("Selection_BorderREdge"):
                continue
            # A DATUM PLANE carries the same Selection_BorderREdge label as a
            # surface (topo_search reads that label as "datum-plane border",
            # which is right in a BODY search and wrong in a set search). Its
            # four borders measure 2e7 mm - CATIA's idea of an infinite plane -
            # and including them turned "91.0844 mm of border" into
            # "80000091.0844" (2026-11-09). GSMPlane.N in the Brp path is the
            # datum plane; a surface reads GSMFill.N / GSMRevol.N / GSMLoft.N.
            if "GSMPlane" in nls:
                continue
            reference = item.Reference
            length = None
            if spa is not None:
                try:
                    length = float(spa.GetMeasurable(reference).Length)
                except Exception:  # noqa: BLE001 - a length is optional
                    length = None
            rows.append((i, reference, length))
        return sel, rows

    def _geoset_edge_reference(self, name: str) -> Any:
        """``Edge.N`` on a GSD surface: extract the nth surface-border edge.

        ``_topology_reference`` searches the active BODY, which is right for a
        solid's topology and useless here - a surface in a geometrical set has no
        body shape, so every ``Edge.N`` answered "the active body has no solid
        shape yet". The set is searched instead, and only surface borders are
        counted, so N means the same thing as it does in ``_boundary``.

        The extract is appended and updated because a raw topological edge is not
        a curve: ``Fill.AddBound`` and friends reject the reference (the same
        E_INVALIDARG that made ``_topology_reference`` extract in the first
        place). ``PropagationType`` is NOT set: measured on B30 2026-11-09, an
        extract of one edge of a filled quadrilateral came back as the WHOLE
        border ring (91.1450 mm = all four sides) with PropagationType=1, so
        setting it buys nothing and claiming "this edge only" would be false.
        """
        match = re.fullmatch(r"edge\s*\.\s*(\d+)", name.strip(), re.I)
        if not match:
            raise ArgumentRejected(
                f"'{name}' is not an edge index. Use 'Edge.N' where N counts the "
                "SURFACE BORDER edges of the active geometrical set.",
                code="EDGE_NAME_MALFORMED", stage="validate")
        index = int(match.group(1))
        sel, rows = self._geoset_border_edges()
        try:
            if not 1 <= index <= len(rows):
                listed = ", ".join(
                    f"Edge.{i}"
                    + (f" ({length:.4f} mm)" if length is not None else "")
                    for i, _r, length in rows) or "none"
                raise ArgumentOutOfRange(
                    f"Edge.{index} is out of range: the active geometrical set "
                    f"exposes {len(rows)} surface-border edge(s): {listed}. "
                    "Construction-line edges are NOT counted here - only curves "
                    "that border a surface, which is what a fill can use.",
                    code="EDGE_OUT_OF_RANGE", stage="validate")
            _i, reference, _length = rows[index - 1]
            part = self.conn.get_active_part()
            extract = self._factory().AddNewExtract(reference)
            self._get_geoset().AppendHybridShape(extract)
            part.UpdateObject(extract)
        finally:
            try:
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
        return part.CreateReferenceFromObject(extract)

    def _point_ref(self, spec: Any) -> Any:
        """Resolve points, sharing one part/factory/geoset lookup.

        Coordinates create a point feature in the active geoset. That point is a
        DEPENDENCY of the curve being built, so its own update is redundant - the
        feature-level update at the end of the tool cascades into it, and the
        curve comes out identical (188.496 mm for r=30 against 188.496 analytic).

        Do not read this as a speed fix. A cold-session A/B on B30 2026-11-03,
        one CATIA process per condition, 90 points: 3.50 s and 4.68 s WITH the
        per-point UpdateObject, 4.08 s and 4.19 s without - the update costs
        nothing measurable, and what a 90-point spline really spends is the 90
        datum points themselves (~39 ms each). Measured inside one session the
        same work ranged from 2.35 s to 13.65 s, which is why the first A/B run
        here looked like a 5x win and was not: CATIA slows down as the session
        fills. The count of those points is reported in the reply instead.
        """
        return self._point_refs([spec])[0]

    def _point_refs(self, specs: list[Any], in_tree: bool = True) -> list[Any]:
        """``_point_ref`` for a whole list, with the part resolved once.

        ``in_tree`` decides whether coordinates become Point FEATURES in the
        geometrical set. Leaving them out is not a shortcut that loses data: a
        point that is referenced by the spline is saved with the part even when
        it is not in the tree - measured on B30 2026-11-03, a 90-point spline
        built this way, saved, closed and reopened with its tree holding exactly
        one element (the spline) and its length still 188.496 mm for r=30, the
        analytic answer. What it changes is the tree: ten loft sections of
        coordinate splines used to leave 636 Point features behind (reported
        2026-11-03), which then took 28 s just to hide.
        """
        refs: list[Any] = []
        context: tuple[Any, Any, Any] | None = None
        self._coordinate_point_names = []
        for spec in specs:
            if isinstance(spec, str):
                refs.append(self._ref(spec))
                continue
            if not (isinstance(spec, (list, tuple)) and len(spec) == 3):
                raise ArgumentRejected(
                    f"Invalid point spec: {spec!r}. Use an element name or [x, y, z].")
            if context is None:
                context = (self.conn.get_active_part(), self._factory(),
                           self._get_geoset())
            part, factory, geoset = context
            point = factory.AddNewPointCoord(spec[0], spec[1], spec[2])
            if in_tree:
                geoset.AppendHybridShape(point)
            self._coordinate_points += 1
            if in_tree:
                try:
                    # Remember the name so the feature that uses it can be deleted
                    # together with it later (see CATIAConnection.note_owned).
                    self._coordinate_point_names.append(str(point.Name))
                except Exception:  # noqa: BLE001 - an unnamed point is still usable
                    pass
            refs.append(part.CreateReferenceFromObject(point))
        return refs

    def _safe_update(self, feature: Any) -> None:
        """Update a feature; if CATIA rejects it, delete the broken feature so
        failed attempts don't linger in the tree, then re-raise."""
        part = self.conn.get_active_part()
        try:
            part.UpdateObject(feature)
        except Exception as e:
            try:
                selection = self.conn.active_document.Selection
                selection.Clear()
                selection.Add(feature)
                selection.Delete()
            except Exception:
                pass
            raise RuntimeError(
                f"CATIA rejected the feature (update failed) and it was removed "
                f"from the tree: {e}"
            ) from e

    def _finish(self, shape: Any, name: str | None, message: str) -> dict[str, Any]:
        """Append a hybrid shape to the active geoset, rename, update, refresh."""
        geoset = self._get_geoset()
        geoset.AppendHybridShape(shape)
        return self._completed(shape, name, message, geoset)

    def _shape_area_mm2(self, shape: Any) -> float | None:
        """Area of a surface in mm2, or None when it cannot be measured.

        ``Measurable.Area`` answers in m2 (a 1600 mm2 face reads 0.0016) - the
        same unit trap as ``Volume`` in m3. It is ALSO the only number that can
        tell a real fill from the degenerate face this build builds when the
        boundary does not close (2026-11-09), so a failure to measure it is
        reported as "unknown", never as zero.
        """
        try:
            part = self.conn.get_active_part()
            spa = self.conn.active_document.GetWorkbench("SPAWorkbench")
            reference = part.CreateReferenceFromObject(shape)
            return float(spa.GetMeasurable(reference).Area) * 1e6
        except Exception:  # noqa: BLE001 - an unmeasurable shape is not a zero
            return None

    def _drop_element(self, shape: Any) -> None:
        """Delete an element this call created, best effort, leaving no trace."""
        try:
            selection = self.conn.active_document.Selection
            selection.Clear()
            selection.Add(shape)
            selection.Delete()
        except Exception:  # noqa: BLE001 - the caller is already being told
            pass
        try:
            self.conn.active_document.Selection.Clear()
        except Exception:  # noqa: BLE001
            pass

    def _name_gone(self, part: Any, name: str) -> bool:
        """Is ``name`` really out of the tree? False when the part cannot answer.

        Used right after a delete, because "I called delete" is not "it is gone".
        An unreadable answer counts as NOT gone: the cost of that mistake is a
        wrong claim that the part is clean, which is the mistake being fixed.
        """
        try:
            return part.FindObjectByName(str(name)) is None
        except Exception:  # noqa: BLE001 - unanswerable is not clean
            return False

    def _drop_probe(self, part: Any, shape: Any, name: str) -> bool:
        """Remove the throw-away first-pass projection; say whether it worked.

        ``name`` is passed in because a deleted COM object cannot be asked for its
        own name afterwards, and "I called delete" is not "it is gone".
        """
        self._drop_element(shape)
        if not name:
            return True
        return self._name_gone(part, name)

    def _free_name(self, part: Any, wanted: str) -> tuple[str, bool]:
        """``(name, verified)``: ``wanted``, or ``wanted.2`` / ``.3`` … if taken.

        Nothing in CATIA stops two elements from carrying the same name; this
        server used to produce them by assigning ``Name`` blindly, and a report
        then spent two hours on a join that kept failing after a rebuild it had
        already done (2026-11-03; measured: two elements named C_P, one delete
        removed one, the other C_P stayed and kept answering to that name).

        ``verified`` is False when ``FindObjectByName`` itself failed, in which
        case the caller has to say so: falling back to the requested name is the
        only thing that can be done, but it is also exactly the pre-0.3.52
        behaviour, so a silent fallback could recreate the duplicate this exists
        to prevent (raised by the 0.3.52 acceptance report, 2026-11-03).
        """
        candidate = wanted
        for index in range(2, 52):
            try:
                existing = part.FindObjectByName(candidate)
            except Exception:  # noqa: BLE001 - cannot tell, so take the caller's
                return candidate, False
            if existing is None:
                return candidate, True
            candidate = f"{wanted}.{index}"
        return candidate, True

    def _completed(self, shape: Any, name: str | None, message: str,
                   geoset: Any) -> dict[str, Any]:
        """Rename / update / refresh an element that is ALREADY in the geoset.

        ``_finish`` is ``AppendHybridShape`` + this. The split exists because an
        element that is already in a body cannot be appended a second time:
        CATIA answers "方法 AppendHybridShape 失败" (E_FAIL), not "already
        added".
        """
        part = self.conn.get_active_part()
        if name:
            wanted = str(name)
            unique, verified = self._free_name(part, wanted)
            shape.Name = unique
            if not verified:
                message += (
                    f" NOTE: the name could not be checked against the existing "
                    f"tree ({wanted} kept as given), so if another element already "
                    f"carries it the part now holds two with that name - CATIA "
                    f"allows it, and later calls by name are then ambiguous.")
            elif unique != wanted:
                # CATIA lets two elements share a name, and assigning Name does
                # not check. A tree with two "P_04_06" makes every later call by
                # name ambiguous: FindObjectByName returns one of them and
                # catia_delete_feature removes one of them, so a rebuild can look
                # like it did nothing (measured on B30 2026-11-03 - two elements
                # named C_P, one delete, one C_P left, and that is also the state
                # a report read as "delete + rebuild breaks the loft topology").
                # The acceptance report of the same day measured which one wins:
                # the OLD element keeps answering to the old name, deterministically
                # rather than at random, which is worth saying because a caller who
                # rebuilds and keeps the old name will keep getting the old element.
                message += (f" NOTE: the name '{wanted}' was already taken, so this "
                            f"element is '{unique}'. The element already holding "
                            f"'{wanted}' keeps that name and keeps answering to it, "
                            f"so a call by '{wanted}' still reaches the OLD element.")
        part.InWorkObject = shape
        self._safe_update(shape)
        # Whatever points this call turned coordinates into belong to this
        # element: record the pairing so catia_delete_feature can offer to take
        # them away too. CATIA has no reverse dependency query, and deleting a
        # spline leaves its points behind (measured 2026-11-03: six points stayed
        # after the spline was deleted).
        names = getattr(self, "_coordinate_point_names", None)
        if names:
            try:
                self.conn.note_owned(str(shape.Name), list(names))
            except Exception:  # noqa: BLE001 - bookkeeping, never the feature
                pass
            self._coordinate_point_names = []
        self.conn.refresh_display()
        # 0.3.202: GSD build tools used to answer in bare text, so a client got
        # no ok/code and structuredContent=None on success while a refusal came
        # back as an envelope. The 2026-12-23 acceptance report (P2, ten
        # versions open) counted 21 GSD tools outside the shared guard: its AST
        # walked one delegation level and `execute -> _finish -> _completed` is
        # two. One helper now returns the operation envelope for every builder;
        # the sentence stays in `message` unchanged.
        return operation_result(
            tool=self._current_tool or "unknown",
            ok=True,
            code="OK",
            message=f"{message} Element: '{shape.Name}' in geometrical set '{geoset.Name}'",
            modified=True,
            data={
                "element": str(shape.Name),
                "geometrical_set": str(geoset.Name),
            },
        )


    # ────────────────────────────────────────────────────────────
    # Geoset management
    # ────────────────────────────────────────────────────────────

