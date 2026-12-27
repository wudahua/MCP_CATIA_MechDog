"""Bounding-box, vertex-sweep, and STL mesh envelope mixin."""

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
    EmptyMesh,
    _SOLID_NAME_HINTS, _SOLID_TYPE_HINTS, _curvature_stats, _fold_stats,
    _hide_body_datums, _hide_body_sketches, _hide_construct_geometry,
    _hide_other_bodies, _in_region, _interpolate_bins, _prominent_maxima,
    _read_show, _region_bounds, _restore_visibility, _seam_hint, _set_members,
    _set_tree, _shape_profile, _stl_extent, _stl_scan, _stl_triangles,
    _type_name, _write_show, warm_audit_mesh_cache,
)


class MeasurementBBoxMixin:
    # ── assembly-side measurement ───────────────────────────────────────
    #
    # A Product document has no Part, so get_inertia / get_bounding_box used to
    # fail outright on an assembly - and an assembly's acceptance is exactly the
    # thing a placement script needs to check (reported 2026-10-24). The world
    # box of a component is its local box transformed by Position.GetComponents;
    # CATIA stores the three axis images first, then the translation:
    #   [ix,iy,iz, jx,jy,jz, kx,ky,kz, Tx,Ty,Tz]  ->  world = A*p + T
    # with A's COLUMNS being i, j, k.

    def _placement(self, child: Any) -> tuple[list[list[float]], list[float]]:
        # GetComponents needs the Evaluate route - the direct call fails with
        # "方法 GetComponents 失败" (12 by-ref slots).
        from catia_mcp.tools.assembly import position_components

        vals = position_components(self.conn.app, child.Position)
        if len(vals) < 12:
            raise CodedError(f"Position.GetComponents returned {len(vals)} values", code="COM_RESULT_UNEXPECTED", stage="execute")
        matrix = [[vals[0], vals[3], vals[6]],
                  [vals[1], vals[4], vals[7]],
                  [vals[2], vals[5], vals[8]]]
        return matrix, [vals[9], vals[10], vals[11]]

    @staticmethod
    def _to_world(matrix: list[list[float]], translation: list[float],
                  point: list[float]) -> list[float]:
        return [sum(matrix[i][j] * point[j] for j in range(3)) + translation[i]
                for i in range(3)]

    def _top_level_sub_assemblies(self, doc: Any) -> list[tuple[str, Any]]:
        """``(name, nested document)`` for the top-level children that are products.

        Only the narrowed route needs this - it answers "does the same part also
        live inside a sub-assembly?" - and until 0.3.38 it answered by re-reading
        the WHOLE component list, poses included. On a narrowed call that is a
        second full pose read for a question about structure, which is why a
        narrowed call could cost MORE than the full scan it replaced (reported
        2026-10-29, §3.1: 6 309.9 ms against 4 815.1 ms on one part). Asking each
        child whether it holds products costs one call per child and reads no
        placement at all.
        """
        try:
            product = self.conn.product_of(doc)
            children = product.Products
            count = children.Count
        except Exception:  # noqa: BLE001 - no product tree, fall back below
            return self._sub_assemblies_via_rows(doc)
        found: list[tuple[str, Any]] = []
        for i in range(1, count + 1):
            try:
                child = children.Item(i)
                if child.Products.Count <= 0:
                    continue
            except Exception:  # noqa: BLE001 - a leaf, or a broken link
                continue
            try:
                nested = child.ReferenceProduct.Parent
            except Exception:  # noqa: BLE001 - no document behind it
                nested = None
            try:
                name = str(child.Name)
            except Exception:  # noqa: BLE001
                name = ""
            found.append((name, nested))
        return found

    def _sub_assemblies_via_rows(self, doc: Any) -> list[tuple[str, Any]]:
        """The expensive fallback: read every row to find the sub-assemblies.

        Kept because the product tree is not readable on every build (and a test
        connection has no `product_of` at all), and because a wrong answer here
        would silently drop the "the same part is also nested" warning.
        """
        return [(str(row.get("name") or ""), row.get("nested_doc"))
                for row in self._components_doc(doc)
                if row.get("kind") == "sub_assembly"
                and row.get("nested_doc") is not None]

    def _components_doc(self, doc: Any,
                        only: str | None = None) -> list[dict[str, Any]]:
        """Every child of the assembly with placement, part and problems.

        ``only`` filters by component name or part number BEFORE the placement is
        read. A pose costs ~70 ms on V5-6R2020 and the filter used to run after
        all of them had been read, so ``component='P24.1'`` on a 70-instance
        assembly paid ~5 s to answer a question about one instance - which is
        exactly the "5.8 s per part entry fee" an acceptance report measured on a
        16-vertex block (reported 2026-10-26). Same rule as `list_components`
        since 0.3.22: read a pose only for the components that will be reported.

        Without a filter every pose is needed, and one Evaluate per component was
        90.5 % of a 70-instance reply's overhead - 5 036 ms of 5 563 ms (reported
        2026-10-28, §5). So the unfiltered case reads them all in ONE script call
        (``batch_positions``), and falls back to the per-component reader when
        that is refused. ``self._poses_route`` says which ran, and the reply
        publishes it.
        """
        product = self.conn.product_of(doc)
        wanted = (only or "").strip().casefold() or None
        rows: list[dict[str, Any]] = []
        products = product.Products
        count = products.Count
        poses = None
        lookup_seconds = 0.0
        if wanted is None:
            try:
                from catia_mcp.tools.assembly import batch_positions

                poses = batch_positions(self.conn.app, products, count)
            except Exception:  # noqa: BLE001 - no app handle, no script route
                poses = None
            self._poses_route = "one_call" if poses is not None else "per_component"
            self._lookup_ms = None
        else:
            # The third honest value, for the third thing that happens. A
            # narrowed call reads exactly ONE pose on purpose (0.3.26 removed the
            # 5.8 s entry fee by not reading the rest), so neither "one_call" nor
            # "per_component" describes it - and leaving the key out entirely is
            # what made a caller reading reply["poses_route"] get a KeyError on
            # the narrowed path while "one_call" elsewhere meant "all of them
            # were batched" (reported 2026-10-28, P1). Same rule 0.3.32 set for
            # `sweep_route: mesh`.
            self._poses_route = "single"
        for i in range(1, count + 1):
            child = products.Item(i)
            row: dict[str, Any] = {"index": i, "name": None, "part_number": None,
                                   "matrix": None, "translation": None,
                                   "part": None, "nested_doc": None,
                                   "kind": "unknown", "problems": []}
            scan_started = time.perf_counter() if wanted is not None else 0.0
            for key, getter in (("name", lambda c: str(c.Name)),
                                ("part_number", lambda c: str(c.PartNumber))):
                try:
                    row[key] = getter(child)
                except Exception as exc:  # noqa: BLE001
                    row["problems"].append(f"{key}: {str(exc).splitlines()[0][:70]}")
            if wanted is not None:
                # Timed separately, because it is NOT free: comparing the requested
                # name against 70 components costs two COM string reads each, and
                # on a 70-instance assembly that was 303.3 ms for ONE pose read -
                # 33.5 % of the full sweep's placement cost, and 3x the 95-101 ms
                # a single unfiltered read costs. Labelling that "the one read"
                # sent the cost-hunt to the wrong place (reported 2026-10-28,
                # §5.3).
                lookup_seconds += time.perf_counter() - scan_started
                # Two cheap string reads decide; the expensive reads below only
                # happen for a component that will actually be reported.
                if (row["name"] or "").casefold() != wanted and \
                        (row["part_number"] or "").casefold() != wanted:
                    continue
            try:
                if poses is not None and poses[i - 1] is not None:
                    vals = poses[i - 1]
                    row["matrix"] = [[vals[0], vals[3], vals[6]],
                                     [vals[1], vals[4], vals[7]],
                                     [vals[2], vals[5], vals[8]]]
                    row["translation"] = [vals[9], vals[10], vals[11]]
                else:
                    row["matrix"], row["translation"] = self._placement(child)
            except Exception as exc:  # noqa: BLE001
                row["problems"].append(f"placement: {str(exc).splitlines()[0][:70]}")
            try:
                row["part"] = self.conn.part_of(child.ReferenceProduct.Parent)
                row["kind"] = "part"
            except Exception as exc:  # noqa: BLE001 - the classic dead link
                # A SUB-ASSEMBLY reached this way says "part not loaded: Active
                # document 'X' exposes no 'Part'", which reads as "the file is
                # not open" and sends the caller to catia_open_document - where
                # opening it changes nothing, because the component really is an
                # assembly. Fifth time this project mistook a Product for a Part
                # (0.3.15 add_component, 0.3.20 run_plan, 0.3.25 list_components,
                # 0.3.27 get_inertia top level); this one is one level DOWN
                # (reported 2026-10-27).
                parent = None
                try:
                    parent = child.ReferenceProduct.Parent
                except Exception:  # noqa: BLE001
                    parent = None
                if parent is not None and self._is_product_document(parent):
                    row["kind"] = "sub_assembly"
                    row["nested_doc"] = parent
                    row["problems"].append(
                        "sub-assembly, not a part: '%s' is an assembly of its own, "
                        "so it has no single main body to sweep or measure. Its "
                        "components are aggregated only where the tool says it "
                        "recurses (catia_get_inertia does); for its own box, measure "
                        "it by name: get_bounding_box(document='%s')"
                        % (getattr(parent, "Name", "<sub-assembly>"),
                           getattr(parent, "Name", "<sub-assembly>.CATProduct")))
                else:
                    row["problems"].append(
                        f"part not loaded: {str(exc).splitlines()[0][:70]}")
            rows.append(row)
        if wanted is not None:
            # How much of components_doc_ms was spent RESOLVING the name rather
            # than reading the one pose the narrowed call needs.
            self._lookup_ms = round(lookup_seconds * 1000, 1)
        return rows

    #: How many vertices a sweep may read before the mesh route is cheaper AND
    #: tighter. 200 is the single-part cap that has been in place since the cap
    #: existed; measured cold, 200 vertices cost 25-41 s while the mesh of the
    #: same part cost 0.18-1.0 s (B30 2026-11-19/20).
    _VERTEX_SWEEP_CAP = 200

    def _local_box(self, part: Any, body: Any,
                   stats: dict[str, Any] | None = None,
                   allow_truncated: bool = False,
                   ) -> tuple[list[list[float]], int]:
        """The part's own bounding corners and the number of points used.

        Uses that document's selection (not the active one) and skips
        construction geometry, which otherwise drags sketch wires into the box.

        The coordinates are read in ONE script call (measured on B30, 2026-10-26:
        335 vertices took 424 ms this way and 27.3 s one at a time - the batched
        form is 60x, not the 6x that 8 vertices suggested). ``stats`` receives
        ``cells`` and ``points_route`` so a caller can see which reader ran and
        how much work the construction filter had to do.

        Past ``_VERTEX_SWEEP_CAP`` this returns NO points and records
        ``stats["refused_vertices"]`` instead of reading them all: the caller
        then bounds that part from its mesh. Cheap to decide - the topology
        search that answers "how many" has already run.
        """
        doc = part.Parent
        sel = doc.Selection
        refs = []
        read_stats: dict[str, Any] = {}
        nls_chars = 0
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, "Vertex")
            total_cells = int(sel.Count)
            if total_cells > self._VERTEX_SWEEP_CAP and not allow_truncated:
                # The assembly route reads every cell, which is why it never lied
                # about truncation - and why a 582-vertex part cost 68-74 s per
                # part in the 2026-11-20 report. Past the cap the mesh is both
                # tighter and two orders cheaper, so take it and say which reason
                # it was (the caller asked for vertices; this part has too many).
                if stats is not None:
                    stats["refused_vertices"] = (
                        f"{total_cells} vertices, cap {self._VERTEX_SWEEP_CAP}")
                    stats["cells"] = total_cells
                return [], 0
            spa = doc.GetWorkbench("SPAWorkbench")
            swept = batch_vertex_sweep(self.conn.app, sel, spa)
            if swept is not None:
                points, cells, nls_chars = swept
                if stats is not None:
                    stats["cells"] = cells
                    stats["nls_chars"] = nls_chars
                    stats["points_route"] = "batch"
                    stats["sweep_route"] = "one_call"
                kept, _dropped = self._bounded(points)
                return kept, len(kept)
            for i in range(1, sel.Count + 1):
                cell = sel.Item(i)
                nls = nls_of(cell)
                nls_chars += len(nls)
                if is_construction(nls):
                    continue
                refs.append(cell.Reference)
            if stats is not None:
                stats["cells"] = int(sel.Count)
                # Characters of NLS path the construction filter read, summed.
                # Free (the string is already in hand) and the only per-part
                # number that measures the FILTER rather than the geometry: two
                # parts with 239 and 246 cells cost 66.4 and 30.5 ms per cell,
                # and path length is the candidate that "cell count" cannot
                # explain (reported 2026-10-27, §3.4).
                stats["nls_chars"] = nls_chars
            raw = _pkg_meas_pkg().read_measurable_points(
                self.conn.app, spa, refs,
                fallback=lambda ref: self._read_measurable_array(
                    spa.GetMeasurable(ref), "GetPoint", 3),
                stats=read_stats)
        finally:
            try:
                sel.Clear()
            except Exception:
                pass
        if stats is not None:
            stats["points_route"] = read_stats.get("route", "batch")
        points, _dropped = self._bounded(raw)
        return points, len(points)

    @staticmethod
    def _part_identity(part: Any) -> Any:
        """A cache key that is the same for every instance of one part.

        ``Document.FullName`` when the part has been saved (all instances of the
        same reference share one PartDocument), otherwise the part number plus the
        body name. Two different parts never share a key, because a wrong cache
        hit would move a component's box to another component's geometry.
        """
        doc = None
        try:
            doc = part.Parent
        except Exception:  # noqa: BLE001
            pass
        try:
            return ("file", str(doc.FullName).casefold())
        except Exception:  # noqa: BLE001 - never saved
            pass
        try:
            return ("part", str(part.Name), str(part.MainBody.Name))
        except Exception:  # noqa: BLE001
            return ("object", id(part))

    @staticmethod
    def _is_product_document(doc: Any) -> bool:
        """Whether ``doc`` is an assembly, decided by its type - not by ``.Product``.

        ``PartDocument`` answers ``.Product`` too (a stub for its single
        component), so probing the property proves nothing - the same trap that
        made ``add_component`` fail on a Part document.
        """
        try:
            kind = str(doc.Type)
        except Exception:  # noqa: BLE001
            kind = ""
        if kind:
            return "PRODUCT" in kind.upper()
        try:
            return str(doc.FullName).upper().endswith(".CATPRODUCT")
        except Exception:  # noqa: BLE001
            return False

    def _part_box_entry(self, part: Any, body: Any,
                        include_curved: bool,
                        force_mesh: bool = False,
                        allow_truncated: bool = False) -> dict[str, Any]:
        """One part's local box: vertices when possible, mesh when not.

        The mesh fallback is what makes ``complete`` mean something. A fully
        curved part has no vertex at its extremum, so a vertex sweep cannot bound
        it - but its mesh can, and that box is per PART, so it costs one extra
        call for the two parts that need it, not one per instance (reported
        2026-10-26: the tool could already do this by name and made the caller do
        it instead).
        """
        stats: dict[str, Any] = {}
        if force_mesh:
            # method='mesh' means "bound every part from its mesh", not "fall back
            # to the mesh when the vertices run out". The difference is the whole
            # point: a part whose extremum sits on a curved face HAS vertices, so
            # the fallback never fires for it and its box is short by however far
            # the surface bulges - measured 2026-11-01 on a 20-part bracket: 2.392
            # mm on a drum-shaped end cap and 8.99 mm on a spherical boss, both of
            # which were exactly the acceptance criterion being checked.
            try:
                cloud, mesh_vertices, copy_note = self._mesh_cloud(part)
            except Exception as exc:  # noqa: BLE001 - fall back, but say so
                cloud, mesh_vertices, copy_note = [], 0, ""
                stats["mesh_error"] = str(exc).splitlines()[0][:120]
            if cloud:
                return {"points": cloud, "used": len(cloud) // 3,
                        "source": "mesh", "mesh_reason": MESH_ASKED_FOR,
                        "mesh_vertices": mesh_vertices,
                        "truncated": mesh_vertices > len(cloud) // 3,
                        "mesh_cache": self._mesh_last_cache,
                        "copy_note": copy_note or ""}
            # A mesh that yields nothing is not a reason to have no box; it is a
            # reason to say the box came from the weaker route.
            stats["mesh_fallback_note"] = (
                "method='mesh' produced no mesh cloud for this part"
                + (f" ({stats['mesh_error']})" if stats.get("mesh_error") else "")
                + ", so its box is the vertex sweep - a LOWER bound on curved faces")
        try:
            # Same rule as the assembly call above: the extra keyword is passed
            # only when it is true, so a three-argument test double keeps working
            # and the default path stays the shape every caller already had.
            points, used = (
                self._local_box(part, body, stats, allow_truncated=True)
                if allow_truncated else self._local_box(part, body, stats))
        except Exception as exc:  # noqa: BLE001 - reported per component
            return {"error": f"local box: {str(exc).splitlines()[0][:80]}"}
        shortfall = self._box_short_of_solid(part, body, points) if points else None
        if shortfall is not None:
            # The vertex route answered, and the answer cannot be the envelope.
            # Falling through to the mesh is the whole fix: `local_dimensions`
            # has no room for a caveat, and the number it published was 6.5x
            # small on one axis.
            stats["vertex_box_short"] = shortfall
        elif points:
            return {"points": points, "used": used, "source": "vertices",
                    "mesh_note": stats.get("mesh_fallback_note"),
                    "mesh_vertices": None, "copy_note": "",
                    "cells": stats.get("cells"),
                    "nls_chars": stats.get("nls_chars"),
                    "points_route": stats.get("points_route"),
                    "sweep_route": stats.get("sweep_route")}
        if not include_curved:
            return {"error": "no vertices (fully curved part), so a vertex sweep "
                             "cannot bound it; include_curved=true (the default) "
                             "lets this tool use the part's mesh box instead"}
        try:
            cloud, mesh_vertices, copy_note = self._mesh_cloud(part)
        except Exception as exc:  # noqa: BLE001
            return {"error": "mesh fallback failed: "
                             + str(exc).splitlines()[0][:90]}
        if not cloud:
            return {"error": "no vertices and no mesh: neither route could bound "
                             "this part"}
        refused = stats.get("refused_vertices")
        shortfall = stats.get("vertex_box_short")
        return {"points": cloud, "used": len(cloud) // 3,
                "source": "mesh_fallback",
                "mesh_reason": (MESH_VERTEX_BOX_SHORT if shortfall else
                                MESH_VERTEX_COUNT if refused else MESH_NO_VERTEX),
                "mesh_vertices": mesh_vertices,
                "truncated": mesh_vertices > len(cloud) // 3,
                "mesh_cache": self._mesh_last_cache,
                "refused_vertices": refused,
                "vertex_box_short": shortfall,
                "copy_note": copy_note or ""}

    def _box_short_of_solid(self, part: Any, body: Any,
                            points: list[list[float]],
                            ) -> dict[str, Any] | None:
        """Whether this vertex box is too small to contain the part's own solid.

        ``None`` means "nothing contradicts it" - NOT "it is exact": a sweep can
        be short in one axis and still hold the volume (see MESH_VERTEX_BOX_SHORT
        for why that limit is accepted). A dict means the box is impossible, and
        carries the two numbers that say so.

        Costs one measurable. On the report's part the volume reads in 1-2 ms
        warm, against a 130 mm error.
        """
        if not points:
            return None
        try:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            zs = [p[2] for p in points]
            box_mm3 = ((max(xs) - min(xs)) * (max(ys) - min(ys))
                       * (max(zs) - min(zs)))
        except Exception:               # noqa: BLE001 - a malformed cloud
            return None
        try:
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            solid_mm3 = float(spa.GetMeasurable(
                part.CreateReferenceFromObject(body)).Volume) * 1e9
        except Exception:               # noqa: BLE001 - nothing to compare with
            return None
        if solid_mm3 <= 0 or box_mm3 <= 0:
            return None
        # A sliver of slack for the reading itself; the failing case was 113x
        # apart, so the exact threshold cannot decide any real answer.
        if box_mm3 >= solid_mm3 * (1.0 - 1e-6):
            return None
        return {
            "vertex_box_mm3": round(box_mm3, 4),
            "solid_volume_mm3": round(solid_mm3, 4),
            "vertices_used": len(points),
            "dimensions": {axis: round(max(values) - min(values), 4)
                           for axis, values in zip("xyz", (xs, ys, zs))},
            "why": ("the box these vertices give holds "
                    f"{box_mm3:.4f} mm3 of space for a solid of "
                    f"{solid_mm3:.4f} mm3, so it cannot be an envelope of it: "
                    "a vertex sweep never saw the feature the extent comes from "
                    "(a revolved or lofted face has no vertex at its extremum)"),
        }

    @staticmethod
    def _local_dimensions(points: Any, source: str) -> dict[str, float]:
        """The part's own box size, so a part detail needs no second call."""
        if _from_mesh(source):
            xs = points[0::3]
            ys = points[1::3]
            zs = points[2::3]
        else:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            zs = [p[2] for p in points]
        return {f"length_{k}": round(max(v) - min(v), 4)
                for k, v in zip("xyz", (xs, ys, zs))}

    def _assembly_box(self, doc: Any, method: str,
                      only: str | None = None,
                      include_curved: bool = True,
                      allow_truncated: bool = False,
                      position_unit: Any = None) -> str:
        started = time.perf_counter()
        # Millimetres per Position unit, for EVERY instance below. CATIA returns
        # Position in the session's length unit and the option cannot be read
        # (measured 2026-12-12), so the caller states it - see catia_mcp/units.py.
        pose_scale = units.factor_for(position_unit)
        self._poses_route = None
        self._lookup_ms = None
        rows = self._components_doc(doc, only)
        # Captured now, not read at the end: the narrowed branch re-reads the
        # component list below (to find a nested twin) and that second read would
        # overwrite the answer with "one_call".
        poses_route = self._poses_route
        if only and not rows:
            names = ", ".join(str(r["name"]) for r in self._components_doc(doc))
            raise ComponentNotFound(
                f"No component matches '{only}'. Components: {names or 'none'}. "
                "This matches TOP-LEVEL components only - a component that lives "
                "inside a sub-assembly has to be measured through that "
                "sub-assembly, or by naming the part's document."
            )
        # Where the time goes, in three buckets: reading the component tree,
        # walking it (which includes each part's own measurement), and building
        # this reply. `overhead_ms` below is the part of elapsed_ms that no entry
        # in `parts` accounts for; without the buckets that number is a residual
        # with no explanation, and a caller cannot tell "assembly traversal" from
        # "serialising 70 entries" (reported 2026-10-27: 5 394.6 ms, 23.6 % of the
        # warm call, unchanged for four versions).
        t_rows = time.perf_counter()

        # The walk below is recursive: a sub-assembly gets its own level with the
        # placement composed on the way down. Everything it accumulates lives in
        # this context so one part is still bounded once per identity, however
        # many levels deep it appears.
        ctx: dict[str, Any] = {
            "entries": [], "corners": [], "skipped": [], "warnings": [],
            "parts_detail": {}, "warned": set(), "local_boxes": {},
            "include_curved": include_curved,
            # 0.3.114: on an ASSEMBLY, 'auto' now means mesh too.
            #
            # It used to mean "vertices first", and a vertex sweep cannot see an
            # extremum that sits on a curved face - so the DEFAULT answer was a
            # systematically small box on any assembly holding a turned or lofted
            # part. The 2026-11-13 report put the numbers on it: X max 67.954 by
            # mesh against 62.0003 by vertices on the same assembly, and its own
            # parts are nearly all curved (a disc, an end arc, a revolution). A
            # caller who does not ask for a method is asking "how big is this",
            # and answering that with a lower bound is the wrong default.
            #
            # The cost is one STL per DISTINCT part (not per instance), cached per
            # part file; 'vertices' is still there for the fast route.
            "force_mesh": method in ("mesh", "auto"),
            # Reaches _part_box_entry through the context: the walk recurses, so
            # a parameter would have to be threaded through every level for a
            # flag that comes from one tool argument.
            "allow_truncated": allow_truncated,
            # Millimetres per Position unit, decided ONCE from the tool argument
            # and applied at every level of the walk (see catia_mcp/units.py).
            "pose_scale": pose_scale,
        }
        self._box_walk(rows, [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                       [0.0, 0.0, 0.0], 1, "", ctx)
        t_walk = time.perf_counter()
        entries = ctx["entries"]
        corners = ctx["corners"]
        skipped = ctx["skipped"]
        parts_detail = ctx["parts_detail"]
        local_boxes = ctx["local_boxes"]
        fallback_warnings = ctx["warnings"]

        if not corners:
            # Every component failed: return the partial result instead of an
            # exception. "Which parts could not be measured, and why" is itself
            # the answer a caller needs, and it was previously thrown away
            # (reported 2026-10-24: an assembly holding only a fully curved part
            # failed the whole call).
            #
            # An EMPTY product is not "every component failed" - there was no
            # component - but this branch said "each one's reason is in 'skipped'"
            # and handed back `skipped: []`, sending the caller to read an empty
            # array for a reason that was never recorded (reported 2026-10-28,
            # §P2). 0.3.34 answered by inventing one placeholder entry - named
            # after the ACTIVE WINDOW, so an empty assembly measured while a part
            # was in front reported `skipped[0].component = 'F35S.CATPart'`, a
            # document the call never mentioned (reported 2026-10-28, §P2), and
            # `instances.total: 1` for a product holding nothing, while
            # catia_get_inertia answered 0 for the same document.
            #
            # Both routes now say the same thing: zero instances, zero skipped,
            # and the reason in a field that is ABOUT the reason. An entry in
            # `skipped` has to mean "here is a component, and here is why its box
            # is missing" - there is no such component here.
            empty_product = not entries and not skipped
            try:
                measured_name = str(doc.Name)
            except Exception:  # noqa: BLE001 - the numbers are the point
                measured_name = "<assembly>"
            # The same cost vocabulary as a non-empty answer, even when there is
            # nothing to measure: catia_get_inertia published parts_ms /
            # overhead_ms / breakdown for an empty product while this route
            # published none, and the inertia note says "the same three buckets
            # catia_get_bounding_box publishes" (reported 2026-10-29, §6.3). The
            # numbers are tiny and irrelevant - the CONSISTENCY is not, because a
            # caller that reads the block has to branch on which tool answered.
            empty_elapsed = round((time.perf_counter() - started) * 1000, 1)
            empty_components = round((t_rows - started) * 1000, 1)
            empty_walk = round(max((t_walk - t_rows) * 1000, 0.0), 1)
            empty_report = round(max(empty_elapsed - empty_components
                                     - empty_walk, 0.0), 1)
            return json.dumps({
                "dimensions": None,
                "min": None,
                "max": None,
                "components": [],
                "complete": False,
                "complete_note": (
                    "every instance was bounded; this says nothing about how "
                    "ACCURATE those bounds are - read 'exact' and 'bounds_code' "
                    "for that"),
                # Same key set as a measured reply (0.3.72): this branch was the
                # one that proved the point for the regime fields, and the two
                # accuracy fields would have reopened it - a caller branching on
                # `exact` would have found the key missing exactly when there was
                # nothing to be exact about.
                "exact": False,
                # Two different reasons to have no corners: a product that holds
                # nothing ("empty") and one where every component failed
                # ("complete_failed"). The branch is shared, the cause is not.
                "bounds_code": "empty" if empty_product else "complete_failed",
                "empty_assembly": empty_product,
                "elapsed_ms": empty_elapsed,
                "parts_ms": 0.0,
                "overhead_ms": empty_elapsed,
                "overhead_breakdown": {
                    "components_doc_ms": empty_components,
                    "walk_other_ms": empty_walk,
                    "report_ms": empty_report,
                },
                "overhead_note": (
                    "an empty product still publishes the three buckets, so this "
                    "reply has the same keys as a measured one: parts_ms is 0 "
                    "because no part was read, and everything spent is reading the "
                    "(empty) component list and building this reply"),
                # The regime fields too, and this is the branch that proved the
                # point: 0.3.38 added them to the EMPTY INERTIA branch and left
                # this one without, so the two aggregators answered the same
                # question differently for the same document (reported
                # 2026-10-29, report A §6). One call, one key set, every route.
                **_BOOKS.describe(
                    book=BOOK_TOPOLOGY,
                    route="box.empty",
                    measured=False,
                    parts_total=0,
                    session_first=0,
                    doc_key=_document_key(doc),
                    empty_reason=(
                        "'parts_total' is 0 for the same reason 'instances.total' "
                        "is: this product holds no component, so no part's regime "
                        "is being reported"),
                ),
                **({"poses_route": poses_route,
                    "poses_route_note": _pose_note(poses_route)}
                   if poses_route else {}),
                # instances.skipped == len(skipped), on every route: this counted
                # the placeholder entry as an "instance" of an empty product,
                # while catia_get_inertia answered 0 for the same document
                # (reported 2026-10-28, §3.3).
                "instances": {"total": 0 if empty_product else len(skipped),
                              "measured": 0,
                              "skipped": 0 if empty_product else len(skipped)},
                "assembly_depth_max": max((entry.get("depth", 1)
                                           for entry in skipped), default=1),
                "skipped": [] if empty_product else skipped,
                "incomplete_because": (
                    f"'{measured_name}' holds no component, so there is nothing to "
                    "bound - 'complete: false' here means 'nothing was asked for', "
                    "not 'the measurement failed', and 'skipped' is empty because "
                    "no component was skipped"
                    if empty_product else
                    "no component could be measured from its vertices; each one's "
                    "reason is in 'skipped'"),
                "method": ("the measured product holds no component, so there is "
                           "nothing to measure - 'complete: false' here means "
                           "'nothing was asked for', not 'the measurement failed'"
                           if empty_product else
                           "no component could be measured from its vertices; each "
                           "one's reason is in 'skipped'. A fully curved part has no "
                           "vertex at any extremum, so measure it by name - "
                           "catia_get_bounding_box(document='<part>.CATPart', "
                           "method='mesh')"),
            }, indent=2)
        note = ("world coordinates: the TRUE world AABB of each component's "
                "transformed points (its mesh or vertex sample, transformed one "
                "point at a time and then minimised/maximised), unioned over the "
                "instances. This is aggregation='point_cloud', not "
                "'corner_transform': transforming the eight corners of a local box "
                "would bound a larger box, by 0.117/0.130/0.033 mm on the "
                "2026-12-04 report's P11.1 and about 0.5 % overall, so the two "
                "answers are not interchangeable. A vertex sweep is exact only when "
                "every face is planar: any part whose extremum lies on a curved "
                "face is under-reported by it, and that is not limited to revolved parts"
                " - an arched or cylindrical face loses the same way "
                "(measured: a camera bracket's arch, 33.27 mm reported against "
                "41.40 mm true, -19.6 %). A part with no vertex at an extremum is "
                "bounded from its mesh instead, and its entry says "
                "source='mesh_fallback' - or source='mesh' for every part, when "
                "you asked for method='mesh'. To bound one part on its own, open it "
                "(catia_open_document) and call "
                "catia_get_bounding_box(document='<part>.CATPart', method='mesh'). "
                "catia_get_component_transform READS an instance's placement; it "
                "does not place a box, so to move one into world coordinates read "
                "the placement (catia_list_components or "
                "catia_get_component_transform) and apply rotation/translation "
                "yourself. A sub-assembly is expanded rather than skipped: its "
                "parts are bounded as if they had been placed directly in this "
                "assembly (the two placements composed), and each entry says which "
                "level it came from with 'path' and 'depth'.")
        from_mesh = [entry["component"] for entry in entries
                     if _from_mesh(entry.get("source"))]
        bounds = ("lower bound: each component's box came from its vertices, so any "
                  "part whose extremum lies on a curved face is under-reported")
        if from_mesh and len(from_mesh) == len(entries):
            bounds = ("every component's box came from its mesh (method='mesh'): "
                      "exact on planar faces, short only by the chord tolerance on "
                      "curved ones - not the vertex sweep's lower bound")
        elif from_mesh:
            bounds = (f"mixed: {len(from_mesh)} instance(s) are bounded from their "
                      "mesh (a lower bound on curved faces, measured 0.47-0.73 % "
                      "small), the rest from vertices")
        # The first thing a caller reads. Same reason as the single-part route:
        # on this route the number that is wrong is a WHOLE SIDE of a part whose
        # extremum sits on a curved face (2.392 mm on a drum end cap, 8.99 mm on
        # a spherical boss, measured 2026-11-01), and the 2026-11-19 report acted
        # on 1.7-2.7 mm errors believing they were the true envelope.
        if from_mesh and len(from_mesh) == len(entries):
            summary = ("LOWER BOUND, by the chord tolerance only: every instance "
                       "was bounded from its mesh (0.47-1.5 % small on curved faces, "
                       "exact where the extreme point is a triangle vertex)")
        elif from_mesh:
            summary = (
                f"LOWER BOUND: {len(entries) - len(from_mesh)} of {len(entries)} "
                "instance(s) were bounded from VERTICES, so a part whose extremum "
                "sits on a curved face is short by however far the surface bulges "
                "(measured 2.392 mm on a drum end cap and 8.99 mm on a spherical "
                "boss) - use method='mesh' for the tighter box")
        else:
            summary = (
                f"LOWER BOUND: all {len(entries)} instance(s) were bounded from "
                "VERTICES, so a part whose extremum sits on a curved face is short "
                "by however far the surface bulges (measured 2.392 mm on a drum end "
                "cap and 8.99 mm on a spherical boss) - use method='mesh' for the "
                "tighter box")
        payload = json.loads(self._bbox_json(corners, note, bounds=bounds,
                                            summary=summary))
        payload["exact_envelope"] = False
        # A6 (2026-12-04 report): their envelope WAS an assembly's - so the world
        # box is exactly where a caller needs to be told that an exact per-part
        # route exists, and that it is per PART, not per instance.
        payload["exact_route"] = {
            "tool": "catia_get_extreme_point",
            "arguments": {"axis": "all", "document": "<part>.CATPart"},
            "why": ("this world box is the union of per-part boxes, each of which "
                    "is a lower bound where a part's extreme sits on a curved face "
                    "- measure the parts that matter with that call and combine "
                    "them with the placements if the envelope has to be proved "
                    "rather than estimated"),
        }
        payload["components"] = entries
        # What this call cost, measured. The box is exact and single-threaded, so a
        # caller that budgets "seconds" for a 70-instance assembly waits three
        # minutes with the whole server behind it; the number makes that visible
        # instead of surprising (reported 2026-10-26).
        payload["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
        # Which regime this call ran in, from the one implementation every route
        # shares. Two calls of the same assembly in one session differ by 4.7x
        # with every work counter identical, so the number alone cannot be
        # compared across calls - let alone across sessions (reported 2026-10-27:
        # 194.7 s, then 41.4 s, then 41.5 s). Before 0.3.39 this was 100 lines
        # written out here, again for the inertia route, again in `_part_bbox`, and
        # nowhere at all in the two empty branches and the two part routes.
        session_first = sum(1 for cached in local_boxes.values()
                            if cached.get("first_measure"))
        cold_reasons: dict[str, int] = {}
        for cached in local_boxes.values():
            if not cached.get("first_measure"):
                continue
            reason = (MESH_EXPORT if _from_mesh(cached.get("source"))
                      else TOPOLOGY)
            cold_reasons[reason] = cold_reasons.get(reason, 0) + 1
        payload["part_boxes_total"] = len(local_boxes)
        parts_ms = round(sum(float(entry.get("elapsed_ms") or 0.0)
                             for entry in parts_detail.values()), 1)
        payload["parts_ms"] = parts_ms
        payload["overhead_ms"] = round(max(payload["elapsed_ms"] - parts_ms, 0.0), 1)
        payload.update(_BOOKS.describe(
            book=BOOK_TOPOLOGY,
            route="box.assembly",
            measured=True,
            parts_total=len(local_boxes),
            session_first=session_first,
            cold_reasons=cold_reasons,
            doc_key=_document_key(doc),
            elapsed_ms=payload["elapsed_ms"],
            # What this call measured, so a delta is only quoted against a call
            # of the SAME shape: `component='P05.1'` (1 instance) against the
            # whole 70-instance assembly read as -67 % and meant nothing
            # (reported 2026-10-29, §5.3).
            scope=(only or "", len(entries)),
            # The one sentence only this route can write: `warm_up` is a bounding
            # box argument, so the advice belongs to this reply and not to the
            # shared note.
            tail=("warm_up=true pays this cost in a call that does not need "
                  "the box."),
        ))
        try:
            payload["document"] = str(doc.Name)
        except Exception:  # noqa: BLE001 - the numbers are the point
            pass
        payload["part_boxes"] = len(local_boxes)
        # The route actually taken, per PART, as numbers a caller can assert on.
        # 0.3.23 only said it in the `bounds` sentence, so "how many curved parts
        # should this assembly have" could not be checked without parsing prose
        # (reported 2026-10-26).
        # Counted in two buckets that have to add up to part_boxes. 0.3.45 only
        # counted the key "mesh_fallback", so a method='mesh' call reported
        # by_vertices=0 and by_mesh=0 while part_boxes was 46 - three numbers that
        # contradict each other in one reply.
        by_vertices = sum(1 for cached in local_boxes.values()
                          if cached.get("source") == "vertices")
        by_mesh = sum(1 for cached in local_boxes.values()
                      if _from_mesh(cached.get("source")))
        payload["part_boxes_by_vertices"] = by_vertices
        payload["part_boxes_by_mesh"] = by_mesh
        # 0.3.72: how much of this call the per-part mesh cache paid for. Before
        # it, every call re-exported every curved part - measured on B30
        # 2026-11-06: 8.9 s and 9.0 s for the same two-part product, twice in a
        # row, 4.2 s of it window switching around an export that takes 10 ms. A
        # caller watching for "this got slow again" needs the counts, and a caller
        # wondering whether method='mesh' is affordable needs them too.
        cache_counts: dict[str, int] = {}
        for cached in local_boxes.values():
            flag = cached.get("mesh_cache")
            if flag:
                cache_counts[flag] = cache_counts.get(flag, 0) + 1
        if cache_counts:
            payload["mesh_cache"] = cache_counts
            payload["mesh_cache_note"] = (
                "'reused' = answered from the file-keyed cache (no export, no "
                "document switch); 'kept' = exported now and stored for later; "
                "'unsaved' = exported but NOT cached, because the live part "
                "differs from its file. The key is the part file's path, size and "
                "modified time, and a part with unsaved edits is never answered "
                "from it.")
        # Per PART, once: the counts and caveats are properties of the part, and
        # repeating them on every instance entry meant 70 entries carried 28
        # distinct values (reported 2026-10-26). The instance entries keep the
        # geometry; this list keeps the cost model and the caveats.
        payload["parts"] = list(parts_detail.values())
        # The cost no part owns. A caller adding up `parts[].elapsed_ms` to find
        # "which part eats the call" was working with 76.4 % of the number: on the
        # 70-instance assembly the difference was 5 394.6 ms of 22 875.1, and it
        # would have been the largest single item in that table - except it was not
        # in the table (reported 2026-10-27). Published, with the phases, so the
        # attribution is measured rather than guessed.
        # The three buckets must ADD UP to overhead_ms, not merely look like it:
        # rounding each of them to 0.1 ms made the sum 0.1-0.2 ms larger than the
        # total on every sample (reported 2026-10-28, §P3), in the one reply that
        # promises "reconciling to the millisecond". So the last bucket absorbs
        # the remainder instead of being rounded on its own, and if rounding ever
        # pushed the sum past the total, the excess comes off the largest bucket.
        components_doc = round((t_rows - started) * 1000, 1)
        walk_other = round((t_walk - t_rows) * 1000 - parts_ms, 1)
        report_ms = round(payload["overhead_ms"] - components_doc - walk_other, 1)
        if report_ms < 0:
            walk_other = round(walk_other + report_ms, 1)
            report_ms = 0.0
        payload["overhead_breakdown"] = {
            "components_doc_ms": components_doc,
            "walk_other_ms": walk_other,
            "report_ms": report_ms,
        }
        if poses_route == "single" and self._lookup_ms is not None:
            # Published BESIDE the breakdown, not inside it. 0.3.36 put it in the
            # dict and said in the same release that "the three terms still add up
            # to overhead_ms exactly" - true of those three, false of the dict,
            # which now had four keys: a caller doing the documented
            # `sum(overhead_breakdown.values())` silently over-counted by the
            # lookup time (reported 2026-10-28, P3). A sub-bucket inside a block
            # whose whole contract is "these add up" cannot be made safe by
            # renaming it, because sum() does not read names.
            payload["component_lookup_ms"] = self._lookup_ms
        if poses_route:
            # Which way the 12 numbers per instance were read: one script call
            # for the whole assembly, one COM round trip each, or exactly one
            # because the call was narrowed. Reading `self._poses_route` here
            # would be wrong - a narrowed reply reads it again (unfiltered) to
            # find the nested twin below.
            payload["poses_route"] = poses_route
            payload["poses_route_note"] = _pose_note(poses_route)
        payload["overhead_note"] = (
            "elapsed_ms minus the sum of parts[].elapsed_ms: reading the component "
            "tree, transforming every instance's points into world coordinates, "
            "counting instances per part, and building this document. It is not "
            "attributable to any entry in 'parts', so a share-of-total table built "
            "from 'parts' alone is short by this much. 'overhead_breakdown' splits "
            "it into the three phases it was measured in; 'report_ms' is what is "
            "left after the other two, so the three add up to overhead_ms exactly - "
            "summing this dict is safe, and it has exactly three keys. "
            "'component_lookup_ms' (when 'poses_route' is 'single') is a SIBLING of "
            "this block, not a fourth term: it is the part of 'components_doc_ms' "
            "spent matching the name you passed, so subtract it from that bucket - "
            "adding it to the three double-counts. "
            "Which phase dominates is a property of the CALL, not of the model: "
            "'components_doc_ms' is reading each instance's placement, so the "
            "instance count drives it, and 'poses_route' says whether those reads "
            "were one script call, one round trip per instance, or a single read "
            "because 'component' narrowed the call. In 0.3.33 and earlier the "
            "per-instance round trips made it 90.5 % of this block (5 036 ms on a "
            "70-instance assembly); read the two phases THIS call reports rather "
            "than the number in that sentence")
        # `component=` narrows to TOP-LEVEL components. When the same part is ALSO
        # installed inside a sub-assembly, the reply used to say complete: true
        # with instances {total: 1} while its own note_scope claimed sub-assemblies
        # are expanded - a narrowed answer wearing the whole assembly's
        # completeness, and three statements contradicting each other in one reply
        # (reported 2026-10-27). Find what the narrowing left out and say it.
        also_nested: list[dict[str, Any]] = []
        if only:
            for name, nested in self._top_level_sub_assemblies(doc):
                if nested is not None:
                    also_nested.extend(self._nested_matches(
                        nested, only, 2, name))
            for match in also_nested:
                skipped.append({
                    "component": only.strip(),
                    "name": match["path"].split("/")[-1],
                    "path": match["path"],
                    "depth": match["depth"],
                    "kind": "part",
                    "error": (f"nested instance of '{only}', NOT included because "
                              "component= narrows to TOP-LEVEL components - the "
                              "box is that of the top-level instance only"),
                })
        if only:
            payload["scope"] = "top_level_only"
            payload["note_scope"] = (
                f"narrowed to the TOP-LEVEL instance(s) of '{only}': "
                f"{len(entries)} measured. Instances of the same part inside "
                "sub-assemblies are NOT part of this box"
                + (f" - {len(also_nested)} of them exist and are listed in "
                   "'also_nested' / 'skipped', so this answer is NOT the whole "
                   "part's envelope" if also_nested else
                   " (none exist at the time of this call)")
                + ".")
            if also_nested:
                payload["also_nested"] = also_nested
        else:
            payload["note_scope"] = (
                f"{len(entries)} instance(s) of {len(local_boxes)} part(s): each "
                "part's local box is computed once and only the placement is "
                "repeated, so the cost is per part, not per instance. Per-part "
                "counts are in 'parts', not on every instance entry. A "
                "sub-assembly is EXPANDED, so its parts appear with their 'path' "
                "('ASM/PART.1') and 'depth', and both counts include them.")
        # Say whether the box covers the whole assembly. 'skipped' sat beside
        # min/max as a sibling key, so a caller reading only the numbers never
        # learned that 6 of 70 instances were left out and the box is a lower
        # bound in the directions they could have driven (reported 2026-10-25).
        payload["complete"] = not skipped
        # 0.3.72: `complete` is about COVERAGE - every instance got a box - and it
        # was read as "these are the exact numbers" when the same reply's `bounds`
        # said "lower bound: each component's box came from its vertices". The
        # report that caught it had `complete: true` and 9.65 mm of missing
        # envelope in the same document (2026-11-06, P1-3). Two fields, two
        # questions, because a caller asserting on `complete` is not asserting on
        # accuracy and vice versa.
        payload["complete_note"] = (
            "every instance was bounded; this says nothing about how ACCURATE "
            "those bounds are - read 'exact' and 'bounds_code' for that")
        swept = len(entries) - len(from_mesh)
        payload["exact"] = (not skipped) and not swept
        payload["bounds_code"] = ("complete_failed" if skipped else
                                  "mesh_chord" if not swept else
                                  "vertex_sweep" if not from_mesh else "mixed")
        if not payload["exact"]:
            payload["exact_note"] = (
                (f"{swept} of {len(entries)} instance(s) were bounded by a vertex "
                 "sweep, which cannot see an extremum that sits on a curved face - "
                 "so these numbers are a LOWER bound in those directions. "
                 if swept else "")
                + (" The mesh route is not a mathematical envelope either: it chords "
                   "curved faces, 0.47-1.5 % short on the parts this was measured "
                   "on. " if from_mesh else "")
                + "For the envelope a design check needs, call again with "
                "method='mesh' - a Product accepts it, one mesh per distinct part, "
                "and the answer is cached per part file so a repeated call is "
                "cheap.")
        payload["include_curved"] = include_curved
        payload["mesh_route"] = (
            "every part from its mesh (method='mesh', and the default on an "
            "assembly since 0.3.114): the extremes on a curved face are caught, "
            "one mesh per distinct part - not per instance"
            if method in ("mesh", "auto") else
            "vertices first, mesh only for parts that have no vertices at all - "
            "a LOWER bound on any part whose extremum is on a curved face")
        if method == "auto":
            payload["method_note"] = (
                "method='auto' on an ASSEMBLY is the mesh route: a vertex sweep "
                "under-reports every curved part (the 2026-11-13 report measured "
                "62.0003 against 67.954 on one assembly), and a caller who does not "
                "name a method wants the size, not a lower bound. method='vertices' "
                "is the fast route and says so on every component entry.")
        if from_mesh:
            # Parts, not instances: `warnings` is per part, and two fields in one
            # reply counting different things made 6-vs-2 look like a defect
            # (reported 2026-10-26). The per-instance answer is on each entry
            # (`source`) and in the count beside it.
            payload["mesh_fallback"] = sorted(set(from_mesh))
            payload["mesh_fallback_instances"] = len(from_mesh)
        if fallback_warnings:
            payload["warnings"] = _group_same_warnings(fallback_warnings)
        payload["instances"] = {"total": len(entries) + len(skipped),
                                "measured": len(entries),
                                "skipped": len(skipped)}
        if skipped:
            payload["skipped"] = skipped
            if only and also_nested:
                payload["incomplete_because"] = (
                    f"component= narrows to TOP-LEVEL components, and {len(also_nested)} "
                    f"further instance(s) of '{only}' live inside sub-assemblies "
                    "(listed in 'also_nested'). Those are NOT in this box, so it is "
                    "the envelope of the top-level instance(s) only - not of the "
                    "part everywhere in this assembly. To get them: measure each "
                    "sub-assembly by name (get_bounding_box(document='<sub>.CATProduct')) "
                    "or measure the whole assembly without 'component'.")
            else:
                payload["incomplete_because"] = (
                    f"{len(skipped)} of {len(entries) + len(skipped)} instance(s) could "
                    "not be bounded at all - neither their vertices nor (with "
                    "include_curved=true) their mesh gave a box, so this box is a LOWER "
                    "BOUND in any direction they extend. What to try: read each "
                    "instance's placement with catia_list_components or "
                    "catia_get_component_transform, measure the part on its own with "
                    "get_bounding_box(document='<part>.CATPart', method='mesh'), and "
                    "apply the rotation/translation yourself."
                )
        depths = [entry["depth"] for entry in entries] + [entry["depth"] for entry in skipped]
        payload["assembly_depth_max"] = max(depths, default=1)
        # A sub-assembly is ONE entry in 'instances' until it is expanded, and two
        # of them can hide twenty parts - so say which counting rule produced the
        # numbers, instead of letting 2 mean "two parts" (reported 2026-10-27).
        payload["position_unit_used"] = units.label_for(position_unit)
        payload.update(_placement_scale_check(entries))
        payload["instances_note"] = (
            "counts COMPONENTS at any level: a nested part's instance is one entry "
            "(it carries 'path' and 'depth'), and a sub-assembly that could NOT be "
            "expanded counts as one, not as the instances it would have added")
        return json.dumps(_cost_first(payload), indent=2)

    _BOX_MAX_DEPTH = 8

    def _nested_matches(self, doc: Any, only: str, depth: int = 2,
                        prefix: str = "") -> list[dict[str, Any]]:
        """Instances of ``only`` that live BELOW the top level, with their paths.

        ``component=`` narrows to TOP-LEVEL components, and when the same part
        number is ALSO installed inside a sub-assembly the narrowed reply used to
        say `complete: true` with `instances: {total: 1}` - a partial answer
        wearing the whole assembly's completeness, which is the same sin as the
        0.3.28 partial sum (reported 2026-10-27). This finds the ones the
        narrowing left out so the reply can name them.
        """
        wanted = only.strip().casefold()
        found: list[dict[str, Any]] = []
        try:
            rows = self._components_doc(doc)
        except Exception:  # noqa: BLE001 - a reply is still worth sending
            return found
        for row in rows:
            name = str(row["name"] or "")
            label = str(row["part_number"] or name)
            path = f"{prefix}/{name}" if prefix else name
            if name.casefold() == wanted or label.casefold() == wanted:
                found.append({"path": path, "depth": depth})
            nested = row.get("nested_doc")
            if (row.get("kind") == "sub_assembly" and nested is not None
                    and depth < self._BOX_MAX_DEPTH):
                found.extend(self._nested_matches(nested, only, depth + 1, path))
        return found

    def _box_walk(self, rows: list[dict[str, Any]], matrix: list[list[float]],
                  translation: list[float], depth: int, prefix: str,
                  ctx: dict[str, Any]) -> None:
        """One level of the world box, recursing into sub-assemblies.

        ``matrix``/``translation`` are the placement accumulated on the way down,
        so a part two levels below is placed by the composition of both - the same
        rule the inertia route follows. Until 0.3.29 a sub-assembly was dropped
        here with "part not loaded" and the reply said `complete: false`: honest,
        but it left a nested assembly unbounded while `get_inertia` on the same
        document had started expanding it (reported 2026-10-27). Both aggregators
        now understand the same structure.

        A part is still bounded ONCE per identity, however many levels it appears
        at: the local box does not depend on the placement, so the cache is shared
        across the whole walk.
        """
        entries = ctx["entries"]
        corners = ctx["corners"]
        skipped = ctx["skipped"]
        parts_detail = ctx["parts_detail"]
        local_boxes = ctx["local_boxes"]
        warned = ctx["warned"]
        fallback_warnings = ctx["warnings"]
        include_curved = ctx["include_curved"]
        for row in rows:
            label = row["part_number"] or row["name"] or f"#{row['index']}"
            name = row["name"] or label
            path = f"{prefix}/{name}" if prefix else name
            if row["matrix"] is None or row["translation"] is None:
                skipped.append({"component": label, "name": name, "path": path,
                                "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])
                                         or "its placement could not be read"})
                continue
            # A sub-assembly's own placement goes ON TOP of the accumulated one.
            world_matrix = self._mat_mul(matrix, row["matrix"])
            # `pose_scale` converts THIS row's translation into millimetres and
            # nothing else: the inherited `translation` was already scaled when it
            # was read, so applying the factor at every level would compound it.
            # It is not a preference - CATIA's Position is in the session's length
            # unit, and on the 2026-12-12 report's machine that unit was metres,
            # which is exactly why every one of its numbers is O/1000.
            world_t = [sum(matrix[i][k] * row["translation"][k] for k in range(3))
                       * ctx["pose_scale"] + translation[i] for i in range(3)]
            if row.get("kind") == "sub_assembly":
                nested = row.get("nested_doc")
                if nested is None:
                    skipped.append({
                        "component": label, "name": name, "path": path,
                        "depth": depth, "kind": "sub_assembly",
                        "error": "sub-assembly, but its document could not be read, "
                                 "so its components are not in this box"})
                    continue
                if depth >= self._BOX_MAX_DEPTH:
                    skipped.append({
                        "component": label, "name": name, "path": path,
                        "depth": depth, "kind": "sub_assembly",
                        "error": f"nested deeper than {self._BOX_MAX_DEPTH} levels, "
                                 "so this branch was not expanded"})
                    continue
                sub_rows = self._components_doc(nested)
                if not sub_rows:
                    skipped.append({
                        "component": label, "name": name, "path": path,
                        "depth": depth, "kind": "sub_assembly",
                        "error": "the sub-assembly holds no components, so it "
                                 "contributes nothing to this box"})
                    continue
                self._box_walk(sub_rows, world_matrix, world_t, depth + 1, path, ctx)
                continue
            if row["part"] is None:
                skipped.append({"component": label, "name": name, "path": path,
                                "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])})
                continue
            body = row["part"].MainBody
            key = self._part_identity(row["part"])
            if key not in local_boxes:
                part_started = time.perf_counter()
                first_measure = _BOOKS.is_new(BOOK_TOPOLOGY, key)
                # The fourth argument is passed only when a mesh was asked for,
                # and allow_truncated only when the caller asked for the sample
                # back, so the default call keeps the three-argument signature
                # every caller and test double already has.
                local_boxes[key] = (
                    self._part_box_entry(row["part"], body, include_curved, True)
                    if ctx.get("force_mesh")
                    else (self._part_box_entry(row["part"], body, include_curved,
                                               allow_truncated=True)
                          if ctx.get("allow_truncated")
                          else self._part_box_entry(row["part"], body,
                                                    include_curved)))
                local_boxes[key]["first_measure"] = first_measure
                if "error" not in local_boxes[key]:
                    # The reason is only known once the route is: a part bounded
                    # from its mesh pays for an STL EXPORT, not for a topology
                    # build, and that is the whole difference between the parts
                    # that read 21x on their second call and the ones that read
                    # 0.97x (reported 2026-10-29, §5.2). Recording it at the
                    # moment of the reading, not later from a table of sizes.
                    _BOOKS.note(
                        BOOK_TOPOLOGY, key,
                        MESH_EXPORT if _from_mesh(local_boxes[key].get("source"))
                        else TOPOLOGY)
                # What this part actually cost, once. `cells_scanned` is the work
                # estimate; this is the measured price of it, which is the number
                # a caller budgets with - 1 207 cells and 24 cells differ by 40x
                # and the estimate alone does not say which part to fix
                # (reported 2026-10-26).
                elapsed_ms = round((time.perf_counter() - part_started) * 1000, 1)
                local_boxes[key]["elapsed_ms"] = elapsed_ms
                # Keep the two regimes apart per PART, not just per call: the
                # assembly-level cold/warm ratio is a weighted sum, so quoting it
                # as "CATIA's cold factor" hid that a 1207-cell part pays 15x and a
                # 12-cell one 1.3x (reported 2026-10-28, §2.4).
                _BOOKS.record_time(BOOK_TOPOLOGY, key, elapsed_ms, first_measure)
            cached = local_boxes[key]
            if "error" in cached:
                skipped.append({"component": label, "name": name, "path": path,
                                "depth": depth, "kind": "part",
                                "error": cached["error"]})
                continue
            if _from_mesh(cached["source"]):
                # Transform EVERY mesh vertex, not the local box's two corners.
                # The corners are a diagonal; rotate a diagonal and it becomes a
                # line with almost no extent across it, so the aggregated box came
                # out too narrow in one axis and too wide in another while still
                # claiming complete:true (reported 2026-10-26: a disc whose true
                # world box is ±72.5/±72.5 read as ±100.29/±21.32).
                entry_min, entry_max = self._world_extent(
                    cached["points"], world_matrix, world_t)
                world = [[entry_min[0], entry_min[1], entry_min[2]],
                         [entry_max[0], entry_max[1], entry_max[2]]]
            else:
                world = [self._to_world(world_matrix, world_t, p)
                         for p in cached["points"]]
                xs = [p[0] for p in world]
                ys = [p[1] for p in world]
                zs = [p[2] for p in world]
                entry_min = [min(xs), min(ys), min(zs)]
                entry_max = [max(xs), max(ys), max(zs)]
            entry = {
                "component": label,
                "name": name,
                "path": path,
                "depth": depth,
                # The placement this instance's geometry was moved by, in mm - the
                # same field the inertia route publishes, so the two replies can be
                # compared instance by instance (2026-12-12 report).
                "placement_mm": {k: round(v, 4) for k, v in zip("xyz", world_t)},
                "min": {k: round(v, 4) for k, v in zip("xyz", entry_min)},
                "max": {k: round(v, 4) for k, v in zip("xyz", entry_max)},
                "dimensions": {f"length_{k}": round(mx - mn, 4)
                               for k, mn, mx in zip("xyz", entry_min, entry_max)},
                "source": cached["source"],
            }
            if cached.get("mesh_reason"):
                # WHY this instance's box came from a mesh when a method was
                # named: 'more_vertices_than_the_cap' (0.3.153 - the sweep would
                # have returned a sample) or 'no_vertex_at_extremum'. Without it
                # the entry says "mesh" and the reader has to guess whether the
                # caller asked for it.
                entry["mesh_reason"] = cached["mesh_reason"]
            if not _from_mesh(cached["source"]):
                # Per-instance, machine-readable: this instance's extremes came
                # from a vertex sweep, so its box can be short wherever a face is
                # curved. The report of 2026-11-13 read a 7 mm shortfall as a
                # broken rotation matrix because nothing on the entry said which
                # route it came from (the answer was one level up, in 'bounds').
                entry["lower_bound"] = True
            if key not in parts_detail:
                # Per PART, from the part's own local box: the vertex count, the
                # cell count the construction filter walked, the mesh caveat.
                # These are properties of the PART, and on a 70-instance assembly
                # the instance entries repeated 28 distinct values 70 times
                # (reported 2026-10-26: "20 multi-instance parts answer the same
                # thing on every entry").
                detail: dict[str, Any] = {
                    "part": label,
                    "source": cached["source"],
                    "instances": 0,
                    "local_dimensions": self._local_dimensions(cached["points"],
                                                               cached["source"]),
                }
                if cached.get("mesh_reason"):
                    detail["mesh_reason"] = cached["mesh_reason"]
                if cached.get("refused_vertices"):
                    detail["refused_vertices"] = cached["refused_vertices"]
                if cached.get("elapsed_ms") is not None:
                    detail["elapsed_ms"] = cached["elapsed_ms"]
                # This part's own two regimes, when both have been seen. The
                # aggregate ratio is a weighted sum; these are the terms
                # (reported 2026-10-28, §2.4: 1.30x to 15.10x inside one session).
                detail.update(_BOOKS.time_of(BOOK_TOPOLOGY, key))
                if "cold_warm_ratio" in detail:
                    detail["cold_warm_note"] = _COLD_RATIO_NOTE
                # WHY this part's first box cost what it did. The ratio alone
                # cannot say it: 21x is an STL export and 1.0x is a vertex sweep
                # (reported 2026-10-29, §5.2 - two mesh-bounded parts among 28
                # made the aggregate count mean something it did not).
                reason = _BOOKS.reason_of(BOOK_TOPOLOGY, key)
                if reason:
                    detail["cold_reason"] = reason
                # Which of the two regimes this number came from. Without it a
                # caller compares 80 s with 11 s for the same part and the same
                # work, and concludes the tool got 7x faster (reported 2026-10-27).
                if cached.get("first_measure") is not None:
                    detail["first_measure"] = cached["first_measure"]
                if _from_mesh(cached["source"]):
                    detail["mesh_vertices"] = cached["mesh_vertices"]
                    detail["points_route"] = "mesh"
                    # No vertex sweep ran for this part, and saying nothing would
                    # make the key set differ per part again. "mesh" is the third
                    # honest value of the same field.
                    detail["sweep_route"] = "mesh"
                    detail["mesh_reason"] = cached.get("mesh_reason")
                    if cached.get("mesh_cache"):
                        # Per part, not per call: after 0.3.72 one assembly can
                        # hold both kinds at once - a planar part whose file was
                        # measured before (reused, 0.6 ms) and a part edited since
                        # (unsaved, a fresh export).
                        detail["mesh_cache"] = cached["mesh_cache"]
                        detail["mesh_cache_note"] = _MESH_CACHE_NOTE.get(
                            cached["mesh_cache"], "")
                    if cached.get("mesh_reason") == MESH_ASKED_FOR:
                        # Same route, different reason: the caller asked for it.
                        detail["source_note"] = (
                            "bounded from its mesh because method='mesh' asks for "
                            "every part's mesh: exact on planar faces, and short "
                            "only by the STL chord tolerance on curved ones - "
                            "0.47-0.73 % on the 2026-11-01 acceptance parts, "
                            "1.52 % on a bare R12 cylinder (its mesh box read "
                            "+-11.8177, measured on B30 the same day). The "
                            "tolerance scales with the feature, so read the "
                            "percentage as an order, not a constant"
                            + ("; the cloud was capped at %d of %d vertices"
                               % (cached["used"], cached["mesh_vertices"])
                               if cached.get("truncated") else "") + ".")
                    else:
                        detail["source_note"] = (
                            "no vertex lies at this part's extremum, so its box "
                            "came from the mesh - a lower bound on curved faces, "
                            "0.47-0.73 % small on the 2026-11-01 acceptance "
                            "parts"
                            + ("; the cloud was capped at %d of %d vertices"
                               % (cached["used"], cached["mesh_vertices"])
                               if cached.get("truncated") else "") + ".")
                else:
                    detail["vertices_used"] = cached["used"]
                    if cached.get("cells") is not None:
                        detail["cells_scanned"] = cached["cells"]
                        detail["cells_note"] = (
                            "topology cells the vertex search returned for this "
                            "part's body, BEFORE construction geometry was filtered "
                            "out (sketch-wire vertices, datum-plane corners) - a "
                            "count of CATIA cells, not of mesh elements")
                    if cached.get("nls_chars") is not None:
                        detail["nls_chars"] = cached["nls_chars"]
                        detail["nls_chars_note"] = _NLS_NOTE
                    detail["points_route"] = _route_name(cached.get("points_route"))
                    # Which sweep reader ran for this part: one script call inside
                    # CATIA, or one COM round trip per topology cell. It was
                    # published on the single-part route only, so "read
                    # sweep_route to see which route ran" was false exactly where
                    # it mattered - the 70-instance assembly (reported 2026-10-27).
                    detail["sweep_route"] = cached.get("sweep_route") or "per_cell"
                parts_detail[key] = detail
            parts_detail[key]["instances"] += 1
            if cached["copy_note"] and key not in warned:
                # Once per PART: four instances of one faceplate used to repeat
                # the same 180-character sentence four times. The note is written
                # to be appended to a sentence, so its leading "; " is dropped
                # here - "drone fin capp: ; measured from a copy" read as a typo.
                #
                # 0.3.159 groups PARTS that share the same note into ONE line
                # (`_group_same_warnings`, applied where the payload is built):
                # an assembly of four in-context parts repeated one long
                # sentence four times with only the label changing, which reads
                # as four separate problems (reported 2026-11-22, P9). The
                # per-part `source_note` below is untouched - that one belongs
                # to its part.
                warned.add(key)
                fallback_warnings.append(
                    f"{label}: " + cached["copy_note"].lstrip("; ").strip())
                base = parts_detail[key].get("source_note") or ""
                parts_detail[key]["source_note"] = (
                    (base + " " if base else "")
                    + "It also came from the SAVED file rather than the loaded "
                    "state: " + cached["copy_note"].lstrip("; ").strip())
            entries.append(entry)
            corners.extend(world)

    def _document_kind(self) -> str:
        """'part', 'assembly' or 'other' for the active document."""
        doc = self.conn.active_document
        try:
            self.conn.part_of(doc)
            return "part"
        except Exception:  # noqa: BLE001 - not a PartDocument
            pass
        try:
            self.conn.product_of(doc)
            return "assembly"
        except Exception:  # noqa: BLE001
            return "other"

    @staticmethod
    def _mat_mul(a: list[list[float]],
                 b: list[list[float]]) -> list[list[float]]:
        """Row-major 3x3 product: the placement of a placement."""
        return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
                for i in range(3)]

    def _auto_method(self, method: str, body: Any) -> tuple[str, str]:
        """Resolve 'auto' to the mesh.

        The vertex sweep is exact only on all-planar solids and can be wrong by
        tens of percent on a curved one (a revolved face has no vertex at its
        extremum), so 'auto' takes the mesh and says so. `method='vertices'`
        stays available for the cheap, exact-on-planar route.
        """
        if method != "auto":
            return method, ""
        return "mesh", (" (auto uses the STL mesh: exact for planar-faced solids and "
                        "a lower bound within ~0.5 % for curved ones; pass "
                        "method='vertices' for the cheap vertex sweep)")

    @staticmethod
    def _has_curved_faces(conn: Any, body: Any) -> bool:
        """True when any face of the final shape is not planar.

        This decides the measurement route: the vertex sweep is exact on an
        all-planar solid, but a revolved or lofted face has no vertex at its
        extremum, so a vertex box misses the diameter (reported 2026-10-24: a
        mixed body's auto box came out 37.5 % small). Curved face -> mesh.
        """
        try:
            cells = topology_cells(conn, body, "Face")
        except Exception:  # noqa: BLE001 - be conservative
            return True
        for cell in cells:
            try:
                if "Planar" not in str(cell.Type):
                    return True
            except Exception:  # noqa: BLE001
                return True
        return False

    @staticmethod
    def _sibling_solids(part: Any, skip: Any = None) -> list[dict[str, Any]]:
        """Bodies of this part that hold at least one feature, other than ``skip``."""
        out: list[dict[str, Any]] = []
        try:
            bodies = part.Bodies
            count = int(bodies.Count)
        except Exception:  # noqa: BLE001 - no bodies is not an error here
            return out
        for index in range(1, count + 1):
            try:
                body = bodies.Item(index)
                if skip is not None and str(body.Name) == str(skip.Name):
                    continue
                shapes = int(body.Shapes.Count)
            except Exception:  # noqa: BLE001 - one unreadable body, not the rest
                continue
            if shapes:
                out.append({"body": body, "name": str(body.Name), "shapes": shapes})
        return out

    def _measurable_body(self, part: Any, name: str | None = None
                         ) -> tuple[Any, str]:
        """Which body a measurement means, and how that was decided.

        One rule for both measuring tools. The 2026-11-15 report found them
        disagreeing on the same part at the same moment (C3): ``get_inertia`` read
        2 577.2938 mm3 off the body the caller had activated, while
        ``get_bounding_box`` answered "That part has no solid shape yet" for the
        same part, because it only ever looked at ``Part.MainBody``. C4 is the
        same fault after ``catia_activate_document`` reset the active body: the
        refusal then advised closing surfaces that were already closed.

        Rules, in order: an explicit ``name``; the main body when it has a shape
        (unchanged behaviour for single-body parts); otherwise the one other body
        that has a shape; otherwise a refusal that LISTS the bodies that do.
        """
        if name:
            try:
                body = part.FindObjectByName(str(name))
            except Exception:  # noqa: BLE001 - reported as not found
                body = None
            if body is None:
                known = [str(item["name"]) for item in self._sibling_solids(part)]
                try:
                    known = [str(part.MainBody.Name)] + known
                except Exception:  # noqa: BLE001
                    pass
                raise ArgumentRejected(
                    f"No body named '{name}' in this part. Bodies here: "
                    f"{known or 'none'}. catia_list_bodies lists them with their "
                    "volumes. Nothing was measured.",
                    code="BODY_NOT_FOUND", stage="validate",
                    data={"name": str(name), "bodies": known})
            return body, f"the body named '{name}'"
        try:
            main = part.MainBody
            if int(main.Shapes.Count):
                return main, "main_body"
        except Exception:  # noqa: BLE001 - fall through to the other bodies
            main = None
        others = self._sibling_solids(part, skip=main)
        if len(others) == 1:
            only = others[0]
            return (only["body"],
                    f"body '{only['name']}' - the main body is empty, and this is "
                    "the only body that holds a solid")
        if len(others) > 1:
            listed = ", ".join(f"'{item['name']}' ({item['shapes']} feature(s))"
                               for item in others)
            raise PreconditionRejected(
                f"The main body is empty and {len(others)} other bodies hold "
                f"solids: {listed}. Which one is a question only the caller can "
                "answer, so nothing was measured. Pass body='<name>', or make one "
                "active with catia_set_active_body and call again.",
                code="AMBIGUOUS_BODY", stage="validate",
                data={"bodies": [{"name": item["name"],
                                  "features": item["shapes"]} for item in others]})
        return main, "main_body"


    def _part_bbox(self, part: Any, method: str,
                   body_name: str | None = None,
                   allow_truncated: bool = False) -> str:
        """Bounding box of a Part, on the body a measurement means."""
        body, scope = self._measurable_body(part, body_name)
        reply = self._part_bbox_of_body(part, method, body,
                                        allow_truncated=allow_truncated,
                                        named_body=body_name is not None)
        try:
            payload = json.loads(reply)
        except Exception:  # noqa: BLE001 - then it is already the answer
            return reply
        payload["body"] = str(getattr(body, "Name", "") or "?")
        payload["scope"] = scope
        return json.dumps(payload, indent=2)

    def _part_bbox_of_body(self, part: Any, method: str, body: Any,
                           allow_truncated: bool = False,
                           named_body: bool = False) -> str:
        """Bounding box of one body, reported as the part's box.

        Split from ``_part_bbox`` so the body decision is made in ONE place for
        both measuring tools; everything below is the measurement itself.
        """
        started = time.perf_counter()
        if int(body.Shapes.Count) == 0:
            raise PreconditionRejected(self._no_solid_reason(
                part, body, str(part.Name)))
        # Which regime this is. Peek now, RECORD at the return, because the reason
        # depends on the route this part ends up taking: a vertex sweep paid for a
        # topology read, an STL export paid for the export, and calling both "the
        # first topology read" is what made 21x look like a build time
        # (reported 2026-10-29, §5.2).
        try:
            identity = self._part_identity(part)
        except Exception:  # noqa: BLE001 - the box matters, the label is a courtesy
            identity = None
        first = _BOOKS.is_new(BOOK_TOPOLOGY, identity) if identity is not None else False

        def regime_fields(reason: str) -> dict[str, Any]:
            """The regime fields for a ONE-part call, when the route is known."""
            if identity is None:
                return {}
            if first:
                _BOOKS.note(BOOK_TOPOLOGY, identity, reason)
            elapsed = round((time.perf_counter() - started) * 1000, 1)
            _BOOKS.record_time(BOOK_TOPOLOGY, identity, elapsed, first)
            fields: dict[str, Any] = {
                "first_measure": first,
                "cold_reason": _BOOKS.reason_of(BOOK_TOPOLOGY, identity) or reason,
                # One part, measured from this call's own start, so `parts_ms` is
                # the box and `_stamp_elapsed` closes it against `elapsed_ms`
                # (whose start is the outer tool call, so the difference is
                # resolving the document and building the reply - which is what
                # overhead_ms is for).
                "parts_ms": elapsed,
            }
            fields.update(_BOOKS.time_of(BOOK_TOPOLOGY, identity))
            fields.update(_BOOKS.describe(
                book=BOOK_TOPOLOGY,
                route="box.part",
                measured=True,
                parts_total=1,
                session_first=1 if first else 0,
                cold_reasons={reason: 1} if first else {},
                doc_key=_document_key(part.Parent),
                elapsed_ms=elapsed,
                scope=("", 1),
            ))
            return fields

        method, auto_note = self._auto_method(method, body)
        switch_note = ""   # set when the vertex route was refused for its cap
        #: True when method='vertices' was asked for and there was nothing to
        #: sweep: the box below is the mesh, and both its code and its first
        #: sentence have to say so (2026-12-11 report, Q7).
        vertex_fallback = False
        vertex_shortfall: dict[str, Any] | None = None
        if method in ("auto", "vertices"):
            stats: dict[str, Any] = {}
            points, truncated, total, dropped = self._vertex_points(
                body, stats, allow_truncated=allow_truncated)
            if points:
                # A BOX THAT CANNOT HOLD THE SOLID IS NOT A LOWER BOUND ON IT -
                # it is the box of a subset of vertices that happens to look
                # plausible. 0.3.165 answered P06_bigshaft with 20 x 3 x 6 for a
                # part of 130 x 25 x 25, and the only thing wrong with the reply
                # was every word in it (reported 2026-12-02, §5).
                vertex_shortfall = self._box_short_of_solid(part, body, points)
                if vertex_shortfall is not None:
                    points = []
                    switch_note = (
                        f" ({vertex_shortfall['vertices_used']} vertices gave "
                        f"{vertex_shortfall['vertex_box_mm3']:.4f} mm3 of box for "
                        f"a solid of {vertex_shortfall['solid_volume_mm3']:.4f} "
                        "mm3, which is impossible as an envelope - a revolved or "
                        "lofted face has no vertex at its extremum, so the sweep "
                        "never saw the part's real extent. The mesh below is the "
                        "answer for that reason, not because a method was "
                        "missing.)")
            if points:
                # A SWEEP THAT STOPPED AT THE CAP IS NOT A LOWER BOUND, it is the
                # envelope of a sample: on a 194-point outline with 582 vertices
                # the cap of 200 returned max y 3.1941 where the part reaches
                # 46.1033 - 42.9 mm short, on a side that was simply not visited
                # (measured on B30 2026-11-19). 'exact: false' does not say that,
                # and the 2026-11-19 report acted on 2.7 mm errors believing they
                # were chording. So truncation gets its own code and the first
                # sentence the caller reads.
                headline = (
                    f"NOT THE ENVELOPE: only {len(points)} of {total} vertices were "
                    f"read, so any side whose extreme sits in the {total - len(points)} "
                    "unread ones is short - it is the box of a sample, not a lower "
                    "bound on the part"
                    if truncated else
                    "LOWER BOUND: a vertex sweep cannot see an extremum that sits on "
                    "a curved face, so the true envelope may be larger; exact only "
                    "when every face is planar")
                return self._bbox_json(
                    points,
                    f"vertex sweep over {len(points)} of {total} vertices of "
                    f"'{part.Parent.Name}'; exact for planar-faced solids, curved "
                    "faces may extend beyond these bounds"
                    + (f" (STOPPED AT THE {len(points)}-vertex cap: {total - len(points)} "
                       "vertices were never read)" if truncated else "")
                    + (f"; {dropped} construction point(s) ignored" if dropped else ""),
                    bounds="exact for a planar-faced solid; a curved face has no "
                           "vertex at its extremum, so read 'bounds' as a lower "
                           "bound there - use method='mesh' for those",
                    summary=headline,
                    extra={
                        # Which reader ran, and what the filter walked - the same
                        # two facts the assembly reply publishes per part, so a
                        # single-part call cannot look like a build without them
                        # (reported 2026-10-26).
                        "points_route": _route_name(stats.get("route")),
                        "vertices_used": len(points),
                        "cells_scanned": stats.get("cells"),
                        # Which reader ran inside the sweep: one script call for
                        # the whole part, or one COM round trip per topology cell.
                        "sweep_route": stats.get("sweep_route"),
                        # 0.3.72: the same two fields the assembly route now
                        # publishes, so one question ("are these the envelope?")
                        # has one answer shape on both routes.
                        "exact": False,
                        # The 2026-11-19 report asked for one boolean it could
                        # test instead of reading the note: 'exact_envelope' is
                        # false whenever any part of the route is approximate,
                        # which on this route is always.
                        "exact_envelope": False,
                        # A6: the exact route, named in the reply rather than only
                        # in this tool's description.
                        "exact_route": {
                            "tool": "catia_get_extreme_point",
                            "arguments": {"axis": "all"},
                            "why": ("a vertex sweep is exact only when every face "
                                    "is planar; where a curved face carries the "
                                    "extreme, that call measures it without the "
                                    "mesh"),
                        },
                        "bounds_code": ("vertex_sweep_truncated" if truncated
                                        else "vertex_sweep"),
                        "vertices_missed": (total - len(points)) if truncated else 0,
                        "exact_note": (
                            "a vertex sweep cannot see an extremum that sits on a "
                            "curved face, and it cannot know whether this part has "
                            "one - method='mesh' can, at the cost of an STL export"
                            + (" (and on a part this size the mesh is the FASTER "
                               "route too: 181 ms against 41 054 ms cold on B30 "
                               "2026-11-19, because a cold measurable costs ~128 ms "
                               "per vertex and the mesh is one export)"
                               if truncated else "")),
                        **_nls_fields(stats),
                        **regime_fields(TOPOLOGY),
                    },
                )
            refused = stats.get("refused_vertices")
            if refused:
                # Too many vertices for the cap that bounds the cost. The mesh
                # route is BOTH cheaper and tighter here (measured 181 ms against
                # 41 054 ms on the same 582-vertex part), so the answer is a mesh
                # box with a sentence saying why - not a sample's box, and not a
                # refusal that leaves the caller with nothing.
                switch_note = (
                    f" (this part has {refused}, so the vertex sweep would have "
                    "returned the box of a SAMPLE: 0.3.152 did exactly that and "
                    "reported max y 3.1941 where the part reaches 46.1033 - 42.9 "
                    "mm short on a side it never visited, for 41 054 ms. The mesh "
                    "above is both tighter and ~200x cheaper. Pass "
                    "allow_truncated=true if you really want the sample.)")
            if method == "vertices" and not refused and vertex_shortfall is None:
                # A DEAD END IS NOT AN ANSWER (2026-12-11 report, Q7). This used
                # to raise UNSUPPORTED_CAPABILITY on a fully curved solid, and the
                # report's revolve part hit it: method='vertices' was the only
                # route it had tried, and the refusal took away the one box that
                # does exist. The mesh answer is a LOWER bound and says so in its
                # first sentence, which is strictly more than "no".
                switch_note = (
                    " (method='vertices' found no vertex at all - a fully curved "
                    "solid has none, which is a normal state and not a fault - so "
                    "this is the MESH box: a lower bound, 0.5-1.5 % short on "
                    "curved faces. The request was not ignored: it was answered by "
                    "the only route that has an answer here.)")
                vertex_fallback = True
                method = "mesh"
        # 0.3.203 (2026-12-23 report B6): when the caller named a BODY,
        # body='Frame_Body', the mesh route still exported the whole document
        # and returned the envelope of visible GSD surfaces as well (y -100..60
        # came from an Outer_Trim_Surf, not from the body). With a body named
        # the visible geometrical sets are hidden for THIS export and restored
        # afterwards - catia_check_surface already did exactly that.
        hidden_records: list[tuple[Any, int]] = []
        hide_info: dict[str, Any] | None = None
        body_hide_info: dict[str, Any] | None = None
        try:
            hybrid_total = int(part.HybridBodies.Count)
        except Exception:  # noqa: BLE001
            hybrid_total = 0
        if named_body:
            selection = getattr(self.conn, "hso", None)
            if hybrid_total:
                hidden_records, hide_info = _hide_construct_geometry(
                    part, selection)
            body_records, body_hide_info = _hide_other_bodies(
                part, body, selection)
            if body_records:
                hidden_records.extend(body_records)
        try:
            corners, triangles, copy_note = self._mesh_corners(part)
        finally:
            if hidden_records:
                _restore_visibility(hidden_records,
                                    getattr(self.conn, "hso", None))
                try:
                    self.conn.refresh_display()
                except Exception:  # noqa: BLE001 - numbers already in hand
                    pass
        sets_handled = bool(named_body and hide_info
                            and not hide_info.get("failed")
                            and hide_info.get("elements", 0) > 0)
        siblings_note = ""
        if body_hide_info and body_hide_info.get("sibling_bodies", 0) > 0:
            if body_hide_info.get("failed", 0) == 0:
                siblings_note = (
                    f"; {body_hide_info.get('hidden', 0)} visible sibling "
                    f"body/bodies (of {body_hide_info['sibling_bodies']}) were "
                    "temporarily hidden for this mesh export and restored afterwards"
                )
            else:
                siblings_note = (
                    f"; sibling body isolation had {body_hide_info['failed']} "
                    f"failure(s) across {body_hide_info['sibling_bodies']} "
                    "sibling body/bodies"
                )
        # A Part document exports as ONE STL, and that STL contains every
        # VISIBLE element - surfaces, wireframe, the lot - because Body and Part
        # have no ExportData of their own (measured on B30 2026-11-03: only
        # doc.ExportData exists, so "export the solid only" is not available).
        # The box then describes the drawing, not the part: a 10 mm pad with a
        # surface at z 30..35 measured z max 35 with the set shown and 10 once it
        # was hidden (reported the same day, P2-2). Since the export cannot be
        # narrowed, the reply has to say what it measured.
        try:
            hybrid_count = int(part.HybridBodies.Count)
        except Exception:  # noqa: BLE001 - an unreadable count is not a defect
            hybrid_count = 0
        visible_sets, _total = (self._visible_hybrid_sets(part)
                                if hybrid_count else (0, 0))
        if not hybrid_count:
            scope = "the solid (this part has no geometrical sets)"
        elif visible_sets == 0:
            scope = ("the solid (every geometrical set is hidden, so the export "
                     "cannot include any of them)")
        elif visible_sets is None:
            scope = ("the whole document as exported: the solid plus whatever "
                     "surfaces/wireframe are VISIBLE (their state could not be read)")
        elif sets_handled:
            kept_solid = hide_info.get("kept") or []
            scope = (
                "the solid only: "
                + f"{hide_info.get('hidden', 0)} visible wireframe/surface "
                  "element(s) in the geometrical set(s) were hidden for this "
                  "mesh export and restored afterwards (body= was named) and "
                + ("the element(s) carrying the solid stayed shown: "
                   + ", ".join(f"'{name}'" for name in kept_solid[:4])
                   if kept_solid else
                   "no element in them carries a solid"))
        else:
            scope = ("the whole document as exported: the solid plus every VISIBLE "
                     "wireframe/surface element in its geometrical sets")
        if siblings_note:
            scope += siblings_note
        reply = self._bbox_json(
            corners,
            f"STL mesh sweep of '{part.Parent.Name}' over {triangles} triangle "
            "vertices; the mesh chords curved faces, so these bounds are a LOWER "
            "bound on the true envelope (0.47-0.73 % small on the parts this was "
            "first measured on; 1.52 % on a bare R12 cylinder, 2026-11-01)"
            + copy_note + auto_note + switch_note,
            bounds=("lower bound: mesh chording, 0.47-0.73 % small on the curved "
                    "faces of the parts this was first measured on and 1.52 % on "
                    "an R12 cylinder - the tolerance scales with the feature, so "
                    "treat the figure as an order. Exact for a solid whose "
                    "diameter runs through a planar edge or a vertex"),
            summary=(("method='vertices' found no vertex (a fully curved solid "
                      "has none): this is the MESH box. " if vertex_fallback else "")
                     + "LOWER BOUND: the STL chords curved faces, so the true "
                     "envelope is up to ~1.5 % larger on them (exact where the "
                     "extreme point is a triangle vertex) - this is the TIGHTER "
                     "route of the two, not the exact one"),
            extra={"points_route": "mesh", "mesh_vertices": triangles,
                   # What these numbers describe. "the solid" was never true on
                   # this route, and on a 10 mm pad the difference was 25 mm.
                   "box_scope": scope,
                   "geometrical_sets": hybrid_count,
                   **({"sibling_bodies_isolated": body_hide_info}
                      if body_hide_info and body_hide_info.get("sibling_bodies", 0) > 0
                      else {}),
                   # A6 (2026-12-04 report): the numbers below are a lower bound,
                   # and the tool that answers exactly already existed - the
                   # reporter only found it by reading the CHANGELOG. So the reply
                   # carries the call, not a hint that it exists.
                   "exact_route": {
                       "tool": "catia_get_extreme_point",
                       "arguments": {"axis": "all"},
                       "why": ("this box chords curved faces, so it is a LOWER "
                               "bound - a fit check needs the exact six extremes, "
                               "which that call answers by plane-gap subtraction "
                               "(0.001 mm by default, part documents only)"),
                   },
                   "exact": False,
                   "exact_envelope": False,
                   "bounds_code": ("vertices_unavailable_mesh_used"
                                   if vertex_fallback else
                                   "mesh_vertex_box_short" if vertex_shortfall
                                   else "mesh_chord"),
                   # What the vertex route said, kept because it is the reason
                   # this call is a mesh call at all.
                   **({"vertex_box_short": vertex_shortfall}
                      if vertex_shortfall else {}),
                   # Whether this answer was reused from the per-part cache. On
                   # this route the same file can answer in 0.6 ms instead of a
                   # 4 s export, so a caller seeing 0.6 ms must be told why.
                   **({"mesh_cache": self._mesh_last_cache}
                      if self._mesh_last_cache else {}),
                   **regime_fields(MESH_EXPORT)},
        )
        warnings: list[str] = []
        if copy_note:
            # The caveat used to live only inside the prose of `method`, where a
            # caller doing `payload["dimensions"]` never sees it. "modeled but not
            # saved yet" is exactly the loop this measure-then-fix workflow runs,
            # so it gets a structured field (reported 2026-10-24).
            warnings.append(
                "the box was measured from a COPY of the part's saved file, because "
                "the part is loaded inside an open assembly and CATIA refuses to "
                "export it in context - edits made since the last save are NOT in "
                "these numbers (catia_save_document, then measure again)"
            )
        if (hybrid_count and (visible_sets is None or visible_sets > 0)
                and not sets_handled):
            shown = ("their visibility could not be read" if visible_sets is None
                     else f"{visible_sets} of them are shown")
            warnings.append(
                f"this part holds {hybrid_count} geometrical set(s) and {shown}, and "
                "the STL export includes every VISIBLE element inside them, so the "
                "box is the envelope of what is on screen rather than of the solid. "
                "Measured on B30 2026-11-03: a 10 mm pad plus a surface at z 30..35 "
                "read z max 35 with the set shown and 10 once it was hidden. Hide "
                "the sets (catia_set_visibility, name='<set>', show=false) and "
                "measure again - or read method='vertices' when the solid has "
                "vertices."
            )
        if warnings:
            payload = json.loads(reply)
            payload["warnings"] = warnings
            reply = json.dumps(payload, indent=2)
        return reply

    def _visible_hybrid_sets(self, part: Any) -> tuple[int | None, int]:
        """``(visible_sets, total_sets)`` - or ``(None, n)`` when unreadable.

        The mesh box includes every VISIBLE element, so whether the sets are
        shown decides whether the warning applies at all. 0.3.49 warned on
        ``HybridBodies.Count`` alone, which fired for a part whose sets were all
        hidden - a correct box with a false alarm on it, and alarms like that get
        ignored exactly when they matter (reported 2026-11-03, 5.3).

        Read from the selection's VisProperties: measured on B30 2026-11-03,
        ``GetShow()`` answers ``(0, 0)`` for a shown set and ``(0, 1)`` for a
        hidden one - the same 0/1 the tool's SetShow writes. This is the set's own
        flag; a set that is shown while each element inside it was hidden reads as
        visible, which errs towards warning rather than towards silence.
        """
        total = 0
        visible = 0
        try:
            sets = part.HybridBodies
            total = int(sets.Count)
        except Exception:  # noqa: BLE001 - no sets, or unreadable
            return 0, 0
        if not total:
            return 0, 0
        selection = getattr(self.conn, "hso", None)
        if selection is None:
            return None, total
        try:
            for index in range(1, total + 1):
                node = sets.Item(index)
                try:
                    selection.Clear()
                    selection.Add(node)
                    state = selection.VisProperties.GetShow()
                finally:
                    try:
                        selection.Clear()
                    except Exception:  # noqa: BLE001
                        pass
                if isinstance(state, (tuple, list)):
                    state = state[-1] if state else 0
                if int(state) == 0:
                    visible += 1
        except Exception:  # noqa: BLE001 - a selection that will not take the set
            return None, total
        return visible, total

    @staticmethod
    def _stamp_elapsed(reply: str, started: float) -> str:
        """Add ``elapsed_ms`` to a reply that was already serialised.

        The part branches build their JSON in several places (and `_part_bbox`
        again), so this stamps the one field at the exit instead of threading a
        timer through all of them. A caller needs it exactly here: the single-part
        route is the one measured at 5.2 s for 535 cells, and without the field
        "0.05 s" and "5.2 s" look identical in a reply (reported 2026-10-27).
        """
        try:
            payload = json.loads(reply)
        except Exception:  # noqa: BLE001 - a non-JSON reply is not ours to touch
            return reply
        elapsed = payload.setdefault("elapsed_ms",
                                     round((time.perf_counter() - started) * 1000, 1))
        if "parts_ms" in payload and "overhead_ms" not in payload:
            # The remainder, computed the same way the assembly route computes it:
            # elapsed minus the part's own measurement, so the two add up to
            # elapsed_ms instead of merely being adjacent (reported 2026-10-28,
            # §6.2 asked for an account; an account that does not close is the
            # defect this project keeps fixing).
            try:
                payload["overhead_ms"] = round(
                    max(float(elapsed) - float(payload["parts_ms"]), 0.0), 1)
            except Exception:  # noqa: BLE001 - a broken number is not a crash
                pass
        return json.dumps(payload, indent=2)

    def _assembly_box_checked(self, doc: Any, method: str, component: str | None,
                              include_curved: bool,
                              allow_truncated: bool = False,
                              position_unit: Any = None) -> str:
        """`_assembly_box` with the one refusal that belongs to every caller."""
        # This used to refuse method='mesh' outright, on the reasoning that a
        # world box needs every component's own mesh and the aggregated path only
        # read vertices. The first half is true and the second was the bug: the
        # per-part mesh route already existed for wholly curved parts, and the
        # parts that made this refusal hurt - a drum-shaped end cap and a
        # spherical boss - have vertices, so the fallback never fired for them and
        # their box came out 2.392 mm and 8.99 mm short exactly where the
        # acceptance criterion was measured (reported 2026-11-01, P5). A mesh per
        # PART (not per instance) is what it costs now.
        return (self._assembly_box(doc, method, component, include_curved,
                                   allow_truncated=True,
                                   position_unit=position_unit)
                if allow_truncated else
                self._assembly_box(doc, method, component, include_curved,
                                   position_unit=position_unit))

    def _assemblies_with_component(self, component: str) -> list[Any]:
        """Open assemblies that hold a component with that name (or part number)."""
        found: list[Any] = []
        try:
            docs = self.conn.documents
        except Exception:  # noqa: BLE001 - nothing open
            return found
        for i in range(1, docs.Count + 1):
            doc = docs.Item(i)
            if not self._is_product_document(doc):
                continue
            try:
                if self._components_doc(doc, component):
                    found.append(doc)
            except Exception:  # noqa: BLE001 - a broken assembly is not this one
                continue
        return found

    def _active_name(self) -> str:
        try:
            return str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            return "<none>"

    def _warm_up_report(self, reply: str) -> str:
        """Say what a warm-up call bought, instead of handing back a box it ignores.

        The first topology read of a part costs 4-7x the later ones, and it lands
        inside whichever call happens to come first - which is why a "just look at
        the envelope" script pays 173-183 s on the 28-part acceptance assembly and
        the *same* call right after costs 23-26 s (reported 2026-10-27; the range
        spans 0.3.31 and 0.3.33, because a single number here stops being true one
        release later). ``warm_up`` lets the caller pay it on its own time:
        this runs the same measurement (there is no cheaper way to make CATIA build
        its internal representation) and returns the cost, not the geometry.

        A per-part vertex box cannot be cached the way the mesh box is. The mesh box
        describes a FILE - path, size, mtime - and is reused only for a part that is
        not open, i.e. for a state that file identity fully describes. The vertex box
        describes the LIVE part, whose state includes edits that were never saved;
        a file-keyed cache would answer for the part as it was on disk. That is why
        the similar-looking shortcut does not exist on this route, and why the fix
        for the cold pass is to schedule it, not to remember it.
        """
        try:
            payload = json.loads(reply)
        except Exception:  # noqa: BLE001 - a non-JSON reply is already an error
            return success_result(
                "catia_get_bounding_box",
                str(reply),
                data={"raw": str(reply)},
                modified=False,
            )
        if "error" in payload or payload.get("ok") is False:
            return self._envelope_json("catia_get_bounding_box", payload, modified=False)
        parts = payload.get("parts")
        report: dict[str, Any] = {"warm_up": True}
        if isinstance(parts, list):
            report["document"] = payload.get("document")
            report["parts_measured"] = (payload.get("part_boxes_total")
                                        or payload.get("part_boxes"))
            report["instances"] = payload.get("instances")
            # The same names as the reply it summarises: a warm-up report that
            # renamed the regime fields would be the fourth spelling of them.
            for key in ("regime", "session_first_parts", "parts_total",
                        "cold_reasons", "after_cold"):
                if key in payload:
                    report[key] = payload[key]
            report["elapsed_ms"] = payload.get("elapsed_ms")
            report["parts"] = [
                {key: entry[key] for key in
                 ("part", "elapsed_ms", "first_measure", "cells_scanned",
                  "sweep_route") if key in entry}
                for entry in parts]
        else:
            report["part"] = payload.get("part") or payload.get("document")
            report["first_measure"] = payload.get("first_measure")
            report["elapsed_ms"] = payload.get("elapsed_ms")
            report["cells_scanned"] = payload.get("cells_scanned")
            report["sweep_route"] = payload.get("sweep_route")
        report["warm_up_note"] = (
            "this call measured the same geometry and then threw it away: the point "
            "was to make CATIA read every part's topology once, outside a call that "
            "needs the answer. The next catia_get_bounding_box over this document "
            "should report 'session_first_parts: 0' and run at the warm cost. "
            "There is no "
            "cheaper warm-up: CATIA's first-read setup is the work, and a per-part "
            "vertex box cannot be cached from a file identity the way a mesh box "
            "is - the live part may hold edits that were never saved, so a "
            "file-keyed cache would answer for the part as it was on disk")
        return self._envelope_json(
            "catia_get_bounding_box",
            report,
            message=f"Bounding box warm-up complete ({report.get('elapsed_ms')} ms).",
            modified=False,
        )


    def _get_bounding_box(self, method: str = "auto",
                          component: str | None = None,
                          document: str | None = None,
                          include_curved: bool = True,
                          body_name: str | None = None,
                          allow_truncated: bool = False,
                          position_unit: Any = None) -> str:
        # Measurable has no bounding-box method in any V5 release. Two sources
        # are available instead: the final shape's vertices (exact for
        # planar-faced solids) and an exported STL mesh (the only thing that
        # works on a fully curved solid - a cylinder is one face, zero
        # vertices - at the cost of chording the surface).
        started = time.perf_counter()
        self.conn.ensure_connected()
        if document:
            self.opened_for_measurement = None
            doc = self._resolve_open_document(document)
            if self._is_product_document(doc):
                # A Product has no Part, but the world box never needed one: it is
                # each component's own box moved by that component's placement, so
                # it can be computed from the NAMED document alone. That matters
                # because "activate it first" is the one thing a second client on
                # the same CATIA can invalidate between two calls (reported
                # 2026-10-26, twice).
                return self._assembly_box(doc, method, component,
                                          include_curved,
                                          allow_truncated=allow_truncated,
                                          position_unit=position_unit)
            try:
                part = self.conn.part_of(doc)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"'{document}' is neither a Part nor a Product document ({exc})."
                ) from exc
            reply = self._part_bbox(part, method, body_name,
                                    allow_truncated=allow_truncated)
            if self.opened_for_measurement:
                payload = json.loads(reply)
                payload["opened"] = (
                    f"'{self.opened_for_measurement}' existed only as a component of "
                    "an open assembly, so it was opened as its own document to be "
                    "measured; it stays open (close it with catia_close_document)."
                )
                reply = json.dumps(payload, indent=2)
            return self._stamp_elapsed(reply, started)
        if self._document_kind() == "assembly":
            return self._assembly_box_checked(self.conn.active_document, method,
                                              component, include_curved,
                                              allow_truncated=allow_truncated,
                                              position_unit=position_unit)
        if component:
            # `component` used to be accepted and IGNORED here: the call returned
            # the active part's box, with no error, no warning and no mention of
            # the name, so a loop over instances produced N identical plausible
            # wrong numbers (reported 2026-10-27). A component lives in a Product,
            # so look for it in the open assemblies - and if that is ambiguous,
            # say which ones rather than pick.
            candidates = self._assemblies_with_component(str(component))
            if len(candidates) == 1:
                reply = self._assembly_box_checked(candidates[0], method,
                                                   component, include_curved,
                                                   allow_truncated=allow_truncated,
                                                   position_unit=position_unit)
                payload = json.loads(reply)
                payload["measured_in"] = (
                    f"'{candidates[0].Name}' - the active document is not an "
                    f"assembly, so '{component}' was looked up in the open assembly "
                    "that contains it, and its world box was measured there")
                return json.dumps(payload, indent=2)
            if len(candidates) > 1:
                names = ", ".join(f"'{str(doc.Name)}'" for doc in candidates)
                raise ArgumentRejected(
                    f"component='{component}' exists in more than one open assembly "
                    f"({names}), and the active document is not an assembly. Pass "
                    "document='<assembly>.CATProduct' to say which one - guessing "
                    "would give N plausible numbers from the wrong assembly."
                )
            raise ArgumentRejected(
                f"component='{component}' was NOT measured: the active document is "
                "'" + self._active_name() + "', which is not an assembly, and no "
                "open assembly has a component by that name. Two routes: pass "
                "document='<assembly>.CATProduct' (the world box does not need the "
                "assembly to be active), or activate the assembly "
                "(catia_activate_document) and repeat."
            )
        # From here on this measures the ACTIVE document's part. With two clients on
        # one CATIA that is not a given: a bare "MainBody failed" reads like a
        # broken model while the real story is "I measured the wrong document"
        # (reported 2026-10-26). Name it before and after.
        try:
            active_name = str(self.conn.active_document.Name)
        except Exception:  # noqa: BLE001
            active_name = "?"
        try:
            part = self.conn.get_active_part()
            body = self.conn.get_active_part_body()
            if body.Shapes.Count == 0:
                raise PreconditionRejected("The active body has no solid shape yet.")
        except Exception as exc:  # noqa: BLE001 - name the document, then re-raise
            raise RuntimeError(
                f"this measured '{active_name}', which is not a part with a solid "
                "body (" + str(exc).splitlines()[0][:120] + "). If you meant the "
                "assembly, pass document='<assembly>.CATProduct' - the world box no "
                "longer needs it to be active."
            ) from exc
        # ONE single-part implementation. This block used to be a second, older
        # copy of _part_bbox: it published points_route / vertices_used /
        # cells_scanned and nothing else, so the SAME call answered with
        # first_measure + elapsed_note + nls_chars when it named a document and
        # without them when it measured the active one - two field sets for one
        # question, and the cost regime was invisible on the path most callers take
        # (reported 2026-10-27, §3.2 and §P3-3).
        return self._stamp_elapsed(
            self._part_bbox(part, method, body_name,
                            allow_truncated=allow_truncated), started)

    # A wireframe element's "infinite" end point is stored as 1e7 mm. Sweeping
    # the body's vertices therefore picks up coordinates that belong to an axis
    # or a datum line, not to the solid, and the bounding box comes back as
    # +-10 000 000 mm (reported 2026-10-23). Anything with a coordinate at or
    # beyond this limit is construction geometry, not a vertex of the shape.
    _UNBOUNDED = 1.0e6

    def _vertex_points(self, body: Any,
                       stats: dict[str, Any] | None = None,
                       limit: int = 200,
                       allow_truncated: bool = False,
                       ) -> tuple[list[list[float]], bool, int, int]:
        """Reference vertex coordinates, capped at ``limit`` points.

        A CAP OF 200 POINTS IS NOT A SAMPLE OF A BOUND, and 0.3.152 learned that
        the expensive way: on a 582-vertex part the first 200 read gave max y
        3.1941 where the part reaches 46.1033 - 42.9 mm short, on a side that was
        never visited - and cost 41 054 ms to produce (B30 2026-11-19). The
        2026-11-20 report then paid 200 s for the same route on 17 instances.

        So the cap no longer produces a box by default: when the body has more
        vertices than ``limit``, this returns NO points and records
        ``stats["refused_vertices"]``, which makes the caller take the mesh route
        (181 ms for that same part, and it reaches the side the sample missed).
        ``allow_truncated=True`` restores the old behaviour for a caller who
        explicitly wants the cheap sample - the reply then still says
        ``vertex_sweep_truncated`` and how many vertices were missed.

        Returns ``(points, capped, total, dropped)`` where ``dropped`` counts the
        points that were filtered out - two kinds of them: unbounded wireframe
        ends (1e7 mm) and construction geometry.

        Construction vertices matter here, not just in the listings: a body's
        vertex search also returns the vertices of every sketch wire, and a
        profile whose drawn geometry runs past the solid (a construction line, a
        helper arc) then stretches the bounding box well beyond the part.
        Reported 2026-10-23: the envelope of a 60.96 x 81.20 x 63.34 part came
        back too large and could not be used for acceptance. Filtering by
        ``is_construction`` is the same rule the edge/face listings use.
        """
        sel = self.conn.hso
        refs = []
        total = 0
        construction = 0
        nls_chars = 0
        try:
            sel.Clear()
            sel.Add(body)
            search_topology(sel, "Vertex")
            total = sel.Count
            if total > limit and not allow_truncated:
                # Decide BEFORE reading: the sweep is the expensive part, and
                # the search that just told us the count cost ~0.5 s.
                if stats is not None:
                    stats["refused_vertices"] = (
                        f"{total} vertices, cap {limit}")
                    stats["cells"] = total
                return [], False, total, 0
            swept = batch_vertex_sweep(self.conn.app, sel, self._spa_workbench(),
                                       limit=limit)
            if swept is not None:
                kept, cells, chars = swept
                points, unbounded = self._bounded(kept)
                # The cap is applied INSIDE the script, so "more cells than points"
                # means the limit stopped it, not that the rest was construction.
                capped = len(kept) >= limit and cells > len(kept)
                if stats is not None:
                    stats["route"] = "batch"
                    stats["sweep_route"] = "one_call"
                    stats["cells"] = cells
                    stats["nls_chars"] = chars
                    stats["nls_chars_cells"] = cells
                ignored = unbounded if capped else max(cells - len(kept), 0) + unbounded
                return points, capped, cells, ignored
            count = min(total, limit)
            for i in range(1, count + 1):
                cell = sel.Item(i)
                nls = nls_of(cell)
                nls_chars += len(nls)
                if is_construction(nls):
                    construction += 1
                    continue
                refs.append(cell.Reference)
        finally:
            try:
                sel.Clear()
            except Exception:
                pass
        if not refs:
            return [], False, total, construction
        spa = self._spa_workbench()
        read_stats: dict[str, Any] = {}
        raw = _pkg_meas_pkg().read_measurable_points(
            self.conn.app, spa, refs,
            fallback=lambda ref: self._read_measurable_array(
                spa.GetMeasurable(ref), "GetPoint", 3),
            stats=read_stats)
        if stats is not None:
            stats["route"] = read_stats.get("route", "batch")
            stats["cells"] = total
            # Only over the cells actually walked (capped at 200), so on a big
            # part this is a SAMPLE - the assembly route reads every cell and its
            # number is comparable across parts.
            stats["nls_chars"] = nls_chars
            stats["nls_chars_cells"] = count
        points, dropped = self._bounded(raw)
        return points, total > 200, total, dropped + construction

    @classmethod
    def _bounded(cls, points: list[list[float]]) -> tuple[list[list[float]], int]:
        """Drop points that belong to construction geometry, not to the solid."""
        kept, dropped = [], 0
        for point in points:
            if any(abs(c) >= cls._UNBOUNDED or c != c for c in point):
                dropped += 1
                continue
            kept.append(point)
        return kept, dropped

    def _mesh_export(self, part: Any, limit: int | None = None,
                     visit: Any = None
                    ) -> tuple[list[float], list[float], list[float] | None, int, str]:
        """Bounding corners from an STL export of that part's document.

        ExportData activates the document it exports, so a measurement aimed at a
        named part used to leave the session on that part (reported 2026-10-24:
        "the tool quietly changes the active document"). The previously active
        document is restored before returning.

        Two failure modes had to be handled, both reported 2026-10-24 against
        v0.3.10, and both of them in the one scenario this method exists for - a
        part that is a component of the open assembly:

        * ``ExportData`` is REFUSED while the part is being edited in context
          (CATIA: "编辑上下文时，无法另存为 stl" / "cannot Save As stl while editing
          in context"), and the refusal arrives as a modal dialog. Depending on
          the build it then either raises or returns having written nothing, and
          the empty target surfaced as ``[WinError 2] ... part.stl`` - an error
          that says nothing about the cause.
        * Same refusal when the part has no window of its own at all.

        So the export result is checked by file size, and a part that cannot be
        exported in place is re-exported from a temporary copy opened as its own
        document. Measured on V5-6R2020 B30: a block that is a component of an
        open product exports 3244 bytes as a standalone document and 0 bytes in
        context; the copy route writes the same 3244 bytes from the same state.

        Returns ``(lo, hi, cloud, seen, copy_note)``. ``cloud`` is a flat
        ``[x, y, z, …]`` list of at most ``limit`` vertices when a limit is given,
        and ``None`` otherwise - the extent is all a standalone part needs, but the
        assembly route must transform every vertex (0.3.24).
        """
        doc = part.Parent
        previous = None
        try:
            # The OBJECT, not its name: two open documents can share a name (this
            # server creates them), and restoring by name then activates the wrong
            # twin - the same defect _tensor_for had (2026-10-28).
            previous = self.conn.active_document
        except Exception:  # noqa: BLE001 - nothing to restore
            previous = None
        # ExportData raises an overwrite prompt when the target exists, and that
        # dialog blocks the worker thread forever. mkstemp would create the file
        # up front, so make a directory and hand over a name that does not exist -
        # and a unique one, so two concurrent measurements cannot collide on it.
        folder = tempfile.mkdtemp(prefix="catia_bbox_")
        path = os.path.join(folder, "part_%s.stl" % uuid.uuid4().hex[:8])
        try:
            # 0.3.72: ask the FILE cache BEFORE touching the document.
            #
            # Until this release the lookup sat inside `_mesh_from_copy`, i.e.
            # AFTER `part.Update()` and after `_edited_in_context`. On a part of
            # an open assembly that is 4.2 s of window switching (measured on
            # B30: Activate 2.4 s + restore 1.8 s, while the export itself is
            # 8-10 ms) paid again on a call that then answered from a cache entry
            # in 0.6 ms - 4 s to avoid 0.6 ms, twice in a row, every time
            # (reported 2026-11-06, P3-10: 47.3 s for a 25-instance product).
            #
            # The gate is `Document.Saved`: True means the live part is exactly
            # the saved file, so the file key really does describe these numbers.
            # A part with unsaved edits is NOT answered from the cache - that is
            # the one case where reusing a file-keyed box would report geometry
            # the caller has already changed.
            identity = None
            clean = None
            # Reset first: the flag describes THIS part's export, and a stale
            # "kept" from the previous part would be a lie about this one.
            self._mesh_last_cache = None
            try:
                full = str(doc.FullName)
                if full and os.path.isabs(full):
                    identity = _file_identity(full)
                    clean = _doc_is_saved(doc)
            except Exception:  # noqa: BLE001 - an unsaved part has no key
                identity = None
            if identity is not None and clean and visit is None:
                # `visit` is how `catia_check_surface` gets the STL itself - it
                # reads the file, not the box. A cached answer has no file, so a
                # hit there would hand that tool a path that does not exist.
                hit = _mesh_cache_get(identity, want_cloud=limit is not None)
                if hit is not None:
                    self._mesh_last_cache = "reused"
                    return (*hit, "")
            # Measured on V5-6R2020 B30, 2026-10-24: ExportData writes a 37-byte
            # EMPTY STL unless the part has been updated first - on a block and on
            # a cylinder alike (37 bytes vs 3244 / 28899 after Update()). That
            # failure mode is what made "mesh" look broken on curved solids.
            #
            # 0.3.72: skipped when the document is clean. A clean document has
            # nothing pending by definition, and `Update()` would clear `Saved`
            # and with it the only signal that the next call may reuse this
            # answer. Verified on B30 the same day: a reopened part exported
            # 3244 bytes with and without the update, and only the update turned
            # `Saved` to False.
            if not clean:
                try:
                    part.Update()
                except Exception:  # noqa: BLE001 - the export reports the real problem
                    pass
            export_error = None
            in_context = self._edited_in_context(doc)
            if not in_context:
                try:
                    # ExportData rejects forward-slash paths (E_FAIL).
                    self._export_stl(doc, path)
                except Exception as exc:  # noqa: BLE001 - the file check decides
                    export_error = exc
                if (os.path.getsize(path) if os.path.exists(path) else 0) >= 128:
                    lo, hi, cloud, seen = _stl_scan(path, limit)
                    if identity is not None and clean:
                        # Safe for the same reason the lookup above is: this
                        # export read the file's own state, and the document was
                        # clean when it started.
                        _mesh_cache_put(identity, (lo, hi, cloud, seen),
                                        want_cloud=limit is not None)
                        warm_audit_mesh_cache(self.conn, full, path)
                        self._mesh_last_cache = "kept"
                    elif identity is not None:
                        self._mesh_last_cache = "unsaved"
                    if visit is not None:
                        visit(path)
                    return lo, hi, cloud, seen, ""
            # In context the export is REFUSED with a modal dialog that nobody
            # can answer, and on one B32 session it still wrote a valid STL - so
            # the size check could not tell us, and every measurement left a
            # dialog plus an event report behind (reported 2026-10-24, 6 parts =
            # 6 clicks). Detect the state first and never attempt the in-place
            # export there.
            lo, hi, cloud, seen = self._mesh_from_copy(doc, path, limit)
            if visit is not None:
                visit(path)
            reused = (self._mesh_last_cache == "hit")
            if reused:
                self._mesh_last_cache = "reused"
            unsaved = (_doc_is_saved(doc) is False)
            return lo, hi, cloud, seen, (
                "; measured from a temporary copy of the saved file, because the "
                "part is loaded inside the assembly and CATIA refuses to export a "
                "part edited in context - unsaved edits are not included"
                + (" (reused: the same file was already measured in this session and "
                   "its size and modified time have not changed)" if reused else "")
                # Reuse is the one place where a stale number could look current:
                # the copy route always reads the file, but a caller who just
                # edited this part in memory gets the same bytes as last time and
                # no hint that they did. Say it only when it is true.
                #
                # WHAT `Saved = False` ACTUALLY MEANS, measured rather than
                # assumed (2026-11-22 report, P9: four identical warnings on an
                # assembly whose parts "came from disk"). Loading a part inside
                # an open assembly does NOT set the flag - measured on B30
                # 2026-11-22, a part reopened through its assembly answered
                # Saved=true - so a false here is a real difference between the
                # document and its file. A colour counts as a difference and
                # cannot move this box, and so does an edit; this call cannot
                # tell those apart, so it says which question it cannot answer.
                + (" - and this part's document differs from its file in memory "
                   "(CATIA reports Saved=false), so these numbers are the "
                   "FILE's. A colour change sets that flag and cannot move this "
                   "box; an edit sets it and could. Save the part and measure "
                   "again to settle which one it was"
                   if unsaved else ""))
        except EmptyMesh:
            # Its own message already names the cause and the fix. Wrapping it in
            # the in-context paragraph below would replace a correct diagnosis
            # with the wrong one - which is exactly what the 2026-11-04 report hit.
            raise
        except Exception as exc:  # noqa: BLE001
            # `part.Name` is not guaranteed (a Part from PartDocument has one, but
            # the error path must not raise a second error while formatting).
            label = getattr(doc, "Name", None) or getattr(part, "Name", "<part>")
            raise RuntimeError(
                f"STL export failed for '{label}', so its "
                "mesh bounding box cannot be measured. This is what CATIA does when "
                "the part is loaded inside an open assembly and has no window of its "
                "own (it refuses to save as stl while editing in context), and the "
                "raw error for that is usually the useless '[WinError 2] part.stl'. "
                f"Open the part as its own document first (catia_open_document "
                f"'{getattr(doc, 'Name', '<part>.CATPart')}') and retry. "
                f"Original error: {export_error if export_error else exc}"
            ) from exc
        finally:
            shutil = __import__("shutil")
            shutil.rmtree(folder, ignore_errors=True)
            if previous is not None:
                try:
                    previous.Activate()
                except Exception:  # noqa: BLE001 - best effort
                    pass

    def _mesh_corners(self, part: Any) -> tuple[list[list[float]], int, str]:
        """The local box of a part from its STL: two opposite corners + count."""
        lo, hi, _cloud, seen, note = self._mesh_export(part)
        return [lo, hi], seen, note

    def _mesh_cloud(self, part: Any) -> tuple[list[float], int, str]:
        """Every mesh vertex (flat, capped) - what a world box actually needs.

        Two opposite corners are enough for a local box, but NOT for a rotated
        one: transforming only the diagonal and taking its extent gives a box that
        is far too narrow in one direction and, once several instances are
        aggregated, too wide in another. Reported 2026-10-26 with the numbers: a
        disc whose true world box is ±72.5 in x and y came back as ±100.29 / ±21.32
        - the diagonal of the local box, rotated, is a line, and a line has almost
        no extent across it. Rotating the vertices is the only answer that stays
        exact for an arbitrary placement.
        """
        lo, hi, cloud, seen, note = self._mesh_export(part, _MESH_CLOUD_LIMIT)
        if cloud is None or not cloud:
            # No cloud (or an empty export) - fall back to the two corners, which
            # is still a valid LOWER bound, and say so by returning the corners.
            return [lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]], seen, note
        return cloud, seen, note

    @staticmethod
    def _world_extent(cloud: list[float], matrix: list[list[float]],
                      translation: list[float]) -> tuple[list[float], list[float]]:
        """min/max of ``A·p + T`` over a flat point cloud, without building points.

        A flat cloud of a few thousand vertices is transformed in milliseconds,
        and nothing is allocated per point - which matters because this runs once
        per INSTANCE of a curved part (an assembly can hold dozens).
        """
        a = matrix
        tx, ty, tz = translation[0], translation[1], translation[2]
        lo = [float("inf")] * 3
        hi = [float("-inf")] * 3
        for i in range(0, len(cloud) - 2, 3):
            x, y, z = cloud[i], cloud[i + 1], cloud[i + 2]
            for axis in range(3):
                value = a[axis][0] * x + a[axis][1] * y + a[axis][2] * z
                if axis == 0:
                    value += tx
                elif axis == 1:
                    value += ty
                else:
                    value += tz
                if value < lo[axis]:
                    lo[axis] = value
                if value > hi[axis]:
                    hi[axis] = value
        return lo, hi

    def _export_stl(self, doc: Any, path: str) -> None:
        """``doc.ExportData(..., "stl")`` without CATIA's file alerts.

        ExportData is a SAVE, so CATIA runs its file-alert path: on V5-6R2022 B32
        it puts up a modal "另存为 / 保存操作失败：导入的数据位于会话中…" for a
        document that has unsaved modifications, and it does that whether or not
        the STL itself gets written. Nobody answers a dialog raised on the
        automation thread, so the call sat there for **89.4 s** before returning
        (reported 2026-10-26, with the raw-COM control: ``DisplayFileAlerts =
        False`` -> 0 dialogs, 0.00 s, same 16 071-byte STL). Every bounding box
        that reached the mesh route left one on the user's desktop - and since
        0.3.23 that route runs once per curved part of an assembly, so a silent
        occasional annoyance became a guaranteed one.

        The same switch already guards ``add_component``; this is the second file
        operation in the tool that needs it. Restored in ``finally`` because
        leaving it off would make the NEXT interactive operation fail silently.
        """
        previous = None
        try:
            previous = self.conn.app.DisplayFileAlerts
            self.conn.app.DisplayFileAlerts = False
        except Exception:  # noqa: BLE001 - not every build exposes it
            previous = None
        try:
            doc.ExportData(os.path.normpath(path), "stl")
        finally:
            if previous is not None:
                try:
                    self.conn.app.DisplayFileAlerts = previous
                except Exception:  # noqa: BLE001
                    pass

    def _edited_in_context(self, doc: Any) -> bool:
        """True when the document has no window of its own.

        A part loaded inside an open assembly can be reached as a document and
        accepts ``Activate()``, but ``ActiveDocument`` does not change - that is
        the same read-back ``catia_activate_document`` uses to refuse. It is the
        only precondition available before an export that would otherwise raise a
        modal dialog, so it is checked first rather than inferred from the error.
        """
        try:
            doc.Activate()
            active = str(self.conn.app.ActiveDocument.Name)
            return active != str(doc.Name)
        except Exception:  # noqa: BLE001 - assume the risky state
            return True

    def _mesh_from_copy(self, doc: Any, path: str, limit: int | None = None
                        ) -> tuple[list[float], list[float], list[float] | None, int]:
        """Export from a temporary copy of the file, opened as its own document.

        The copy has no link to the assembly, so CATIA treats it as a standalone
        part and the in-context restriction does not apply. Its cost is stated in
        the reply: it reads the SAVED file, so a part edited since its last save
        is measured as it was on disk.

        Because it reads the saved FILE, the answer is a function of that file -
        so it is cached under the file's identity (path, size, mtime) and an
        unchanged file is not copied, opened, updated, exported and closed again.
        That lifecycle is what an in-context part costs: measured on B30
        2026-10-26, 12-17 s per curved part, and 5 of them were 74.2 s of a 94.4 s
        assembly box. Only this route is cached - an in-place export may include
        unsaved edits, which no file identity can describe.
        """
        import shutil

        try:
            full = str(doc.FullName)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"the part has no saved file to copy ({exc}), and it cannot be "
                "exported in place while it is being edited inside an assembly"
            ) from exc
        if not full or not os.path.isabs(full):
            raise PreconditionRejected(
                f"'{getattr(doc, 'Name', '?')}' has never been saved, so there is no "
                "file to copy and it cannot be exported while editing in context; "
                "save it first (catia_save_document)"
            )
        identity = _file_identity(full)
        if identity is not None:
            hit = _mesh_cache_get(identity, want_cloud=limit is not None)
            if hit is not None:
                self._mesh_last_cache = "hit"
                return hit
        self._mesh_last_cache = "miss"
        folder = os.path.dirname(path)
        stem = os.path.splitext(os.path.basename(full))[0]
        copy_path = os.path.join(folder, f"{stem}__bbox_copy.CATPart")
        shutil.copyfile(full, copy_path)
        opened = self.conn.documents.Open(os.path.normpath(copy_path))
        try:
            try:
                self.conn.part_of(opened).Update()
            except Exception:  # noqa: BLE001 - the export reports it
                pass
            self._export_stl(opened, path)
            size = os.path.getsize(path) if os.path.exists(path) else 0
            if size < 128:
                raise EmptyMesh(
                    f"the STL came out EMPTY ({size} bytes, 0 triangles) - and that "
                    f"is not the in-context refusal, which writes nothing at all. "
                    f"CATIA writes an empty mesh when the document has no VISIBLE "
                    f"geometry to tessellate: every geometrical-set element hidden, "
                    f"the solid hidden, or nothing there yet. Measured on B32 "
                    f"2026-11-04: a part whose only surface sat in a hidden "
                    f"geometrical set exported 37 bytes and CATIA reported success. "
                    f"Make the geometry visible (catia_set_visibility) and retry. "
                    f"The copy was opened as its own document, so 'open it "
                    f"separately' is not the missing step.")
            result = _stl_scan(path, limit)
        finally:
            try:
                opened.Close()
            except Exception:  # noqa: BLE001
                pass
        if identity is not None:
            _mesh_cache_put(identity, result, want_cloud=limit is not None)
            warm_audit_mesh_cache(self.conn, full, path)
        return result

    @staticmethod
    def _bbox_json(points: list[list[float]], method_note: str,
                   bounds: str | None = None,
                   extra: dict[str, Any] | None = None,
                   summary: str | None = None) -> str:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        zs = [p[2] for p in points]
        result = {}
        # FIRST key on purpose. The reply's text IS this JSON, so "the first
        # sentence" a caller reads was the opening brace and then a number: the
        # 2026-11-19 report measured 15/17 instances bounded by a vertex sweep,
        # acted on the numbers as an envelope, and only found the caveat behind
        # several thousand characters of note. A summary key cannot be missed by
        # anything that reads the reply at all.
        if summary:
            result["summary"] = summary
        result.update({
            "min": {"x": round(min(xs), 4), "y": round(min(ys), 4), "z": round(min(zs), 4)},
            "max": {"x": round(max(xs), 4), "y": round(max(ys), 4), "z": round(max(zs), 4)},
            "dimensions": {
                "length_x": round(max(xs) - min(xs), 4),
                "length_y": round(max(ys) - min(ys), 4),
                "length_z": round(max(zs) - min(zs), 4),
            },
            # Whether these numbers are the envelope or a lower bound on it. It
            # used to live only inside 'method', where a caller reading
            # 'dimensions' never sees it: a mesh box under-reports a curved face
            # by 0.47-0.73 % (reported 2026-10-25, P02 Y 219.6278 against 220).
            "bounds": bounds or "exact (no curved-face chording involved)",
            "method": method_note,
        })
        if extra:
            result.update(extra)
        return json.dumps(result, indent=2)



def _pkg_meas_pkg():
    import catia_mcp.tools.measurement as _mod
    return _mod
