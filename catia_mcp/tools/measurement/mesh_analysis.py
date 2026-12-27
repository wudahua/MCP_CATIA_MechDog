"""STL, visibility isolation, fold/curvature, and profile helpers."""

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


def _stl_triangles(path: str, cap: int) -> list[tuple[tuple[float, float, float], list]]:
    """Every triangle in an STL, as ``(normal, [v0, v1, v2])``; capped at ``cap``.

    CATIA writes binary STL by default but ASCII when the export options say so,
    and an ASCII file read as binary yields a triangle count nobody can satisfy
    (slicing 48 bytes out of a 900-byte header raised "unpack requires a buffer
    of 48 bytes" the first time this was written, 2026-11-03). Both are handled.
    """
    blob = open(path, "rb").read()
    if len(blob) >= 84:
        count = struct.unpack("<I", blob[80:84])[0]
        if count and len(blob) == 84 + 50 * count:
            out = []
            for index in range(min(count, cap)):
                values = struct.unpack("<12f", blob[84 + 50 * index:84 + 50 * index + 48])
                out.append(((values[0], values[1], values[2]),
                            [tuple(values[3 + 3 * k:6 + 3 * k]) for k in range(3)]))
            return out
    out = []
    normal: tuple[float, float, float] = (0.0, 0.0, 0.0)
    verts: list[Any] = []
    for raw in blob.decode("ascii", "replace").splitlines():
        parts = raw.split()
        if not parts:
            continue
        if parts[0] == "facet":
            normal = (float(parts[2]), float(parts[3]), float(parts[4]))
            verts = []
        elif parts[0] == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif parts[0] == "endfacet" and len(verts) == 3:
            out.append((normal, verts))
            if len(out) >= cap:
                break
    return out


def warm_audit_mesh_cache(
    conn: Any,
    full_path: str,
    stl_path: str,
    *,
    max_triangles: int = 4000,
) -> bool:
    """Pre-warm ``conn.audit_mesh_cache`` from an STL just exported for ``full_path``.

    Uses the exact ``(normcase_abs_path, mtime_ns, size_bytes, max_triangles)``
    key that ``catia_assembly_audit`` looks up in Stage 2 narrow-phase checks,
    so a cold assembly audit only exports each distinct saved part once.
    """
    if conn is None or not full_path or not stl_path:
        return False
    if not (os.path.isfile(full_path) and os.path.isfile(stl_path)):
        return False
    try:
        if os.path.getsize(stl_path) < 128:
            return False
        st = os.stat(full_path)
    except OSError:
        return False
    session_cache = getattr(conn, "audit_mesh_cache", None)
    if not isinstance(session_cache, dict):
        session_cache = {}
        try:
            conn.audit_mesh_cache = session_cache
        except Exception:  # noqa: BLE001
            return False
    disk_key = (
        os.path.normcase(os.path.realpath(full_path)),
        int(st.st_mtime_ns),
        int(st.st_size),
        int(max_triangles),
    )
    if disk_key in session_cache:
        return False
    try:
        tris = _stl_triangles(stl_path, cap=max_triangles)
    except Exception:  # noqa: BLE001
        return False
    if not tris:
        return False
    if len(session_cache) >= 64:
        oldest = next(iter(session_cache))
        session_cache.pop(oldest, None)
    session_cache[disk_key] = tris
    return True


def warm_audit_mesh_cache_from_doc(
    conn: Any,
    doc: Any,
    full_path: str,
    *,
    max_triangles: int = 4000,
) -> bool:
    """Pre-warm ``conn.audit_mesh_cache`` by exporting a standalone ``.CATPart`` once.

    No-ops safely for non-``.CATPart`` files, missing paths, or mock documents
    without ``ExportData``. Never raises so document saving cannot fail.
    """
    if conn is None or doc is None or not full_path:
        return False
    norm_path = str(full_path)
    if not norm_path.lower().endswith(".catpart"):
        return False
    if not os.path.isfile(norm_path):
        return False
    export_fn = getattr(doc, "ExportData", None)
    if not callable(export_fn):
        return False
    tmp_stl = os.path.join(
        tempfile.gettempdir(),
        f"catia_save_warm_{os.getpid()}_{uuid.uuid4().hex[:8]}.stl",
    )
    app = getattr(conn, "app", None)
    prev_alerts = None
    if app is not None:
        try:
            prev_alerts = app.DisplayFileAlerts
            app.DisplayFileAlerts = False
        except Exception:  # noqa: BLE001
            prev_alerts = None
    try:
        export_fn(os.path.normpath(tmp_stl), "stl")
        return warm_audit_mesh_cache(
            conn, norm_path, tmp_stl, max_triangles=max_triangles
        )
    except Exception:  # noqa: BLE001
        return False
    finally:
        if app is not None and prev_alerts is not None:
            try:
                app.DisplayFileAlerts = prev_alerts
            except Exception:  # noqa: BLE001
                pass
        try:
            if os.path.isfile(tmp_stl):
                os.remove(tmp_stl)
        except OSError:
            pass


def _region_bounds(region: Any) -> dict[str, tuple[float, float]] | None:
    """Validate a ``region`` filter: ``{'r': [lo, hi], 'z': [...], 'theta_deg': [...]}``.

    Returns the ranges in a normal form or None. Ranges are closed and either
    bound may be missing (``[12, None]`` = "12 and out"). ``theta_deg`` wraps
    when lo > hi, so ``[350, 10]`` is the 20-degree wedge across +X.
    """
    if not region:
        return None
    if not isinstance(region, dict):
        raise ArgumentRejected(
            "'region' must be an object with any of 'r', 'theta_deg', 'z' as "
            "[lo, hi] pairs - for example {\"r\": [25, 29]}.")
    bounds: dict[str, tuple[float, float]] = {}
    for key in ("r", "theta_deg", "z"):
        if key not in region or region[key] is None:
            continue
        pair = region[key]
        if not isinstance(pair, (list, tuple)) or not 1 <= len(pair) <= 2:
            raise ArgumentRejected(
                f"'region.{key}' must be a [lo, hi] pair, not {pair!r}.")
        lo = -math.inf if len(pair) < 1 or pair[0] is None else float(pair[0])
        hi = math.inf if len(pair) < 2 or pair[1] is None else float(pair[1])
        if lo > hi:
            if key == "theta_deg":
                # an angle range may legitimately cross 0
                bounds[key] = (lo, hi)
                continue
            raise ArgumentRejected(
                f"'region.{key}' has lo {lo:g} above hi {hi:g}; only "
                f"'theta_deg' may wrap.")
        bounds[key] = (lo, hi)
    if not bounds:
        return None
    return bounds


# A geometrical set holds construction geometry, and every mesh-based tool here
# measures whatever is VISIBLE. On a finished part that means the construction
# surfaces lie on top of the solid and the numbers describe both at once.
_SOLID_TYPE_HINTS = ("ThickSurface", "CloseSurface", "SewSurface", "Solid")
_SOLID_NAME_HINTS = ("加厚曲面", "封闭曲面", "ThickSurface", "CloseSurface")


def _type_name(node: Any) -> str:
    """The COM type of a tree node, or '' when the build will not say."""
    try:
        return str(node._oleobj_.GetTypeInfo().GetDocumentation(-1)[0])
    except Exception:  # noqa: BLE001 - a node without type information
        return ""


def _set_members(node: Any) -> list[Any]:
    """The direct members of a geometrical set, of all three kinds."""
    out: list[Any] = []
    for collection in ("HybridShapes", "HybridSketches", "HybridBodies"):
        try:
            items = getattr(node, collection)
            count = int(items.Count)
        except Exception:  # noqa: BLE001 - the set does not hold this kind
            continue
        for index in range(1, count + 1):
            try:
                out.append(items.Item(index))
            except Exception:  # noqa: BLE001 - one item, not the rest
                continue
    return out


def _set_tree(node: Any, depth: int = 0, seen: set[int] | None = None) -> list[Any]:
    """A geometrical set and everything under it, at any depth.

    A set inside a set is the case that made hiding one level useless: the outer
    flag does not reach the inner elements, and each element carries its own.
    Recursion is by IDENTITY, not by "does this look like a set" - a nested set
    may hold only shapes, and asking whether it has sub-sets then stops one level
    too early (which is exactly how a set-inside-a-set stayed on screen in 0.3.73).
    """
    if depth > 4:
        return []
    seen = set() if seen is None else seen
    found: list[Any] = []
    for child in _set_members(node):
        key = id(child)
        if key in seen:
            continue
        seen.add(key)
        found.append(child)
        found.extend(_set_tree(child, depth + 1, seen))
    return found


def _read_show(selection: Any, node: Any) -> int | None:
    """The node's own visibility flag (0 shown, 1 hidden), or None."""
    try:
        selection.Clear()
        selection.Add(node)
        state = selection.VisProperties.GetShow()
        if isinstance(state, (tuple, list)):
            state = state[-1] if state else 0
        return int(state)
    except Exception:  # noqa: BLE001 - a node the selection will not take
        return None
    finally:
        try:
            selection.Clear()
        except Exception:  # noqa: BLE001
            pass


def _write_show(selection: Any, node: Any, state: int) -> bool:
    try:
        selection.Clear()
        selection.Add(node)
        selection.VisProperties.SetShow(state)
        return True
    except Exception:  # noqa: BLE001 - one node, not the rest
        return False
    finally:
        try:
            selection.Clear()
        except Exception:  # noqa: BLE001
            pass


def _hide_construct_geometry(part: Any, selection: Any
                             ) -> tuple[list[tuple[Any, int]], dict[str, Any]]:
    """Hide the construction geometry for ONE mesh export, keeping the solid.

    The 2026-11-10 report is the field case: with the geometrical set visible,
    ``catia_check_surface`` read 5 boundary and 3277 non-manifold edges and 11049
    triangles; with the set hidden it read 0 / 0 and 4568. Both describe the same
    solid, and the first pair reads as "my model is broken". Telling the caller to
    hide the set by hand is not a fix - hiding it also hides the solid when the
    solid IS one of its elements (a ThickSurface or CloseSurface lives inside the
    set, measured 2026-11-09), which is how the same report got a blank
    screenshot and an empty STL.

    So: hide every set and every element in it, then put back on screen the
    elements that CARRY the solid. Returns the (node, previous flag) pairs to
    restore and a small report; the caller restores in a ``finally``.
    """
    info: dict[str, Any] = {"sets": 0, "elements": 0, "hidden": 0,
                            "kept": [], "readable": True, "failed": 0}
    if selection is None:
        info["readable"] = False
        return [], info
    try:
        sets = part.HybridBodies
        total = int(sets.Count)
    except Exception:  # noqa: BLE001 - no sets, or unreadable
        return [], info
    if not total:
        return [], info
    info["sets"] = total

    nodes: list[Any] = []
    for index in range(1, total + 1):
        try:
            node = sets.Item(index)
        except Exception:  # noqa: BLE001 - one set, not the rest
            continue
        nodes.append(node)
        nodes.extend(_set_tree(node))
    info["elements"] = len(nodes)

    records: list[tuple[Any, int]] = []
    for node in nodes:
        kind = _type_name(node)
        try:
            name = str(node.Name)
        except Exception:  # noqa: BLE001 - a half-dead node
            name = ""
        carrier = (any(hint in kind for hint in _SOLID_TYPE_HINTS)
                   or any(hint in name for hint in _SOLID_NAME_HINTS))
        before = _read_show(selection, node)
        if before is None:
            info["readable"] = False
            info["failed"] += 1
            continue
        records.append((node, before))
        if _write_show(selection, node, 0 if carrier else 1):
            info["hidden"] += 0 if carrier else 1
            if carrier:
                info["kept"].append(name or kind or "<unnamed>")
        else:
            info["failed"] += 1
    return records, info


def _hide_other_bodies(part: Any, target_body: Any, selection: Any
                       ) -> tuple[list[tuple[Any, int]], dict[str, Any]]:
    """Temporarily hide sibling solid bodies for a named-body mesh export.

    ``doc.ExportData`` exports every VISIBLE solid body in the Part document,
    not just the one named by ``body=``. Hiding sibling bodies for the duration
    of the export (and restoring them in ``finally``) isolates the requested
    body without modifying ``conn.visibility_dirty``.
    """
    info: dict[str, Any] = {
        "bodies_total": 0,
        "sibling_bodies": 0,
        "hidden": 0,
        "readable": True,
        "failed": 0,
    }
    if selection is None:
        info["readable"] = False
        return [], info
    try:
        bodies = part.Bodies
        total = int(bodies.Count)
    except Exception:  # noqa: BLE001 - no Bodies collection or unreadable
        return [], info
    info["bodies_total"] = total
    if total <= 1:
        return [], info

    target_name = str(getattr(target_body, "Name", "") or "")
    records: list[tuple[Any, int]] = []
    for index in range(1, total + 1):
        try:
            candidate = bodies.Item(index)
        except Exception:  # noqa: BLE001 - skip unreadable entry
            info["failed"] += 1
            continue
        if candidate is target_body:
            continue
        if target_name and str(getattr(candidate, "Name", "") or "") == target_name:
            continue
        info["sibling_bodies"] += 1
        before = _read_show(selection, candidate)
        if before is None:
            info["readable"] = False
            info["failed"] += 1
            continue
        if before == 0:
            records.append((candidate, before))
            if _write_show(selection, candidate, 1):
                info["hidden"] += 1
            else:
                info["failed"] += 1
    return records, info


def _restore_visibility(records: list[tuple[Any, int]], selection: Any) -> int:
    """Put every flag back the way it was. Returns how many were restored."""
    if selection is None:
        return 0
    done = 0
    for node, state in records:
        if _write_show(selection, node, state):
            done += 1
    return done


def _hide_body_sketches(part: Any, selection: Any
                        ) -> tuple[list[tuple[Any, int]], dict[str, Any]]:
    """Hide the SKETCHES inside the solid bodies - the other half of a clean shot.

    catia_screenshot(clean=true) only ever knew about geometrical sets, so a part
    whose loft sections are SKETCHES answered "this part has no geometrical sets,
    so nothing was hidden" and photographed every profile curve over the solid
    (the 2026-11-14 report's P1-3, first half, reproduced on B30 the same day).

    AND THIS CLASS IS THE ONLY ONE THAT CAN BE HIDDEN WITHOUT TAKING THE SOLID.
    Measured on B30 2026-11-14, one fresh document (2 sketch ellipses + a solid
    loft), four captures compared by SHA-256:

      hide only the sketches ....... solid still on screen, profile curves gone
      hide only the 3 origin planes. picture IDENTICAL to "all shown" - no effect
      hide body.HybridShapes ...... SOLID GONE, window empty but for the grid
      SetShow(1) on the loft after. picture IDENTICAL to "solid gone" - no help
      UpdateObject(loft) after ..... picture IDENTICAL to "sketches hidden"
      body hide + body show ........ picture of "all shown" again

    The third line is the correction 0.3.115 owes. Its warning on
    catia_set_visibility says a solid loft "disappeared with" its construction
    section curves and blames the dependency. Measured now:
    body.HybridShapes holds ['Datum_xy_20', 'Body'] on this part - THE LOFT
    ITSELF is a member of the collection that call empties. The solid was not
    taken away by a downstream display rule; it was switched off directly, which
    is also why setting its own flag back did not help: it was set back, and the
    next call that walks the body emptied the same collection again.

    So a clean capture hides sketches and NOTHING from body.HybridShapes.
    """
    info: dict[str, Any] = {"sketch_hidden": 0, "sketch_failed": 0,
                            "bodies": 0}
    records: list[tuple[Any, int]] = []
    if selection is None:
        return records, info
    try:
        bodies = int(part.Bodies.Count)
    except Exception:  # noqa: BLE001 - a document with no part
        return records, info
    info["bodies"] = bodies
    for index in range(1, bodies + 1):
        try:
            sketches = part.Bodies.Item(index).Sketches
            count = int(sketches.Count)
        except Exception:  # noqa: BLE001 - one body without sketches
            continue
        for position in range(1, count + 1):
            try:
                sketch = sketches.Item(position)
            except Exception:  # noqa: BLE001 - one sketch
                continue
            before = _read_show(selection, sketch)
            if before is None:
                info["sketch_failed"] += 1
                continue
            records.append((sketch, before))
            if before == 0 and _write_show(selection, sketch, 1):
                info["sketch_hidden"] += 1
            elif before != 0:
                # Already hidden by the caller: keep the record so the restore
                # puts it back hidden, but do not count it as our doing.
                pass
    return records, info


def _hide_body_datums(part: Any, selection: Any
                      ) -> tuple[list[tuple[Any, int]], dict[str, Any]]:
    """Hide the DATUM entries inside each body - and nothing that carries the solid.

    ``body.HybridShapes`` is a mixed bag: on a Part Design loft it reads
    ``['Datum_xy_30', '多截面实体.1']``, so the SOLID IS A MEMBER. That is why
    0.3.126 emptied the collection, lost the model, and thereafter left the whole
    collection alone. What that decision left on screen is the 2026-11-15 report's
    C8: 28 sketches reported hidden and the datum plane of every section still
    drawn over the solid.

    The rule that makes it safe is a NAME COMPARISON, not a type test: an entry
    whose name also appears in ``body.Shapes`` IS the solid. Measured on B30
    2026-11-15, on a two-section solid loft, with the same state captured twice
    first (byte-identical, so a difference can be believed):

      hide 'Datum_xy_30', keep the loft ..... picture CHANGED, centre light 0.591
                                              before and after - the solid stays
      hide every member ..................... same picture as the line above
      hide the 3 origin planes .............. picture IDENTICAL (SHA match, on a
                                              pad part and on this loft part)

    The last line is the correction this function owes 0.3.138's first probe,
    which read 0.303 -> 0.926 because it compared a 400x300 capture against a
    768x744 one. The absolute planes really are not drawn; the leftover is a BODY
    datum, and finding it needed a name table rather than a collection.
    """
    info: dict[str, Any] = {"datums": 0, "hidden": 0, "failed": 0, "kept": [],
                            "bodies": 0}
    records: list[tuple[Any, int]] = []
    if selection is None:
        return records, info
    try:
        bodies = int(part.Bodies.Count)
    except Exception:  # noqa: BLE001 - a document with no part
        return records, info
    info["bodies"] = bodies
    for index in range(1, bodies + 1):
        try:
            body = part.Bodies.Item(index)
            solid = {str(body.Shapes.Item(position).Name)
                     for position in range(1, int(body.Shapes.Count) + 1)}
            count = int(body.HybridShapes.Count)
        except Exception:  # noqa: BLE001 - one body without a mixed collection
            continue
        for position in range(1, count + 1):
            try:
                entry = body.HybridShapes.Item(position)
                name = str(entry.Name)
            except Exception:  # noqa: BLE001 - one entry
                info["failed"] += 1
                continue
            if name in solid:
                # THE SOLID. Hiding it is how 0.3.126 emptied a window, and no
                # amount of flag-restoring brought it back inside that session.
                info["kept"].append(name)
                continue
            info["datums"] += 1
            before = _read_show(selection, entry)
            if before is None:
                info["failed"] += 1
                continue
            records.append((entry, before))
            if before == 0 and _write_show(selection, entry, 1):
                info["hidden"] += 1
    return records, info


def _fold_stats(path: str, crease_deg: float, cap: int,
                region: dict[str, tuple[float, float]] | None = None,
                top: int = 8) -> dict[str, Any]:
    """Dihedral angle across every interior edge of a mesh.

    This is the answer to "is the surface smooth" without zebra stripes, which
    CATIA V5 does not expose to automation at all (measured 2026-11-03: the
    viewer answers ``RenderingMode`` and nothing for ``Zebra``,
    ``EnvironmentMapping`` or ``AnalysisMode``; HybridShapeFactory has no
    ``AddNewMatch`` either). The mesh is what is left: a G0 fold shows up as an
    edge whose two triangles disagree by tens of degrees, and a smooth blend
    shows up as a much smaller number.

    The absolute figure has to be read against the mesh, not against zero: an
    STL chords every curved face, so even a perfect cylinder has a fold across
    its facet edges. ``median`` is that background level and ``max`` is what the
    caller is looking for.

    ``region`` restricts the fold statistics to edges whose MIDPOINT falls in a
    cylindrical window (r, theta from +X in the XY plane, z). A whole-part median
    mixes a tight transition band with a smooth wall and hides the band; asking
    for r 24..28 is how "which ring is too tight" gets answered instead of argued
    (requested 2026-11-03). Boundary and non-manifold counts stay whole-mesh -
    they describe the topology, not a place.

    ``fold_deg_by_side.cross_wall`` splits the ``mixed`` bucket once more, and it
    is a SUBSET of it: the edges whose two endpoints belong to opposite skins.
    Such an edge runs through a thin wall, which is what a triangulation bridge
    looks like when a joined seam cuts a nearly flat region - the report of
    2026-11-04 read 124 deg on a 0.3 mm wall that way and spent a round proving
    the surface was fine. A rim fold is ``mixed`` and NOT ``cross_wall`` (both
    endpoints on one skin, only the adjacent triangles disagree), so the two
    cases stay apart. Measured on a synthesised 0.3 mm tube: 0 cross-wall edges
    clean, exactly 1 (169.98 deg) with one bridging triangle, while all 64 rim
    edges stayed at 90.0 deg and un-flagged.
    """
    faces = _stl_triangles(path, cap)

    def key(point: Any) -> tuple[float, float, float]:
        # 1e-3 mm buckets: two triangles that share a vertex in the mesh round to
        # the same key, while distinct vertices 1 um apart stay distinct.
        return (round(point[0], 3), round(point[1], 3), round(point[2], 3))

    def side_of(normal: Any, verts: Any) -> str:
        """Does this triangle face away from the Z axis, towards it, or neither?

        A thin wall has two skins: the outer one faces away from the axis, the
        inner one towards it, because the inner is the outer offset inwards. The
        radial component of the triangle's OUTWARD normal therefore says which
        skin it is, and that is the cheapest reliable split (one dot product).

        Threshold 0.5 rather than >0: near the top and bottom of a wall the
        normal is axial and the radial component is noise, so a small value would
        sort floor and ceiling triangles by accident. Those become "axial", and
        an edge whose two triangles disagree becomes "mixed" - which is where the
        real 90 degree folds of a wall's END faces live (measured on B30
        2026-11-04: a 0.3 mm tube's 64 rim edges are all 90.0 deg and all mixed).

        This assumes the part wraps around the Z axis, which is what a bottle
        base, a shell of revolution or a turned part does. It is a hint, not a
        fact, and the reply says so.
        """
        centroid = [(verts[0][axis] + verts[1][axis] + verts[2][axis]) / 3.0
                    for axis in range(3)]
        radius = math.hypot(centroid[0], centroid[1])
        if radius < 1e-9:
            return "axial"
        n_r = (normal[0] * centroid[0] + normal[1] * centroid[1]) / radius
        if n_r >= 0.5:
            return "outer"
        if n_r <= -0.5:
            return "inner"
        return "axial"

    edges: dict[Any, list[Any]] = {}
    # Which skin each VERTEX belongs to, by majority vote of the triangles that
    # touch it. This is what separates a sliver from a real fold: a sliver edge
    # runs from the outer skin to the inner skin, while a real fold at a rim
    # runs along one skin. A per-EDGE split cannot see that (reported
    # 2026-11-04, with the criterion "the edge's endpoints differ in radius by
    # about the wall thickness and share a z" - vertex skins say the same thing
    # without having to guess the wall thickness).
    votes: dict[Any, dict[str, int]] = {}
    for normal, verts in faces:
        side = side_of(normal, verts)
        for point in verts:
            bucket = votes.setdefault(key(point),
                                      {"outer": 0, "inner": 0, "axial": 0})
            bucket[side] += 1
        for a, b in ((0, 1), (1, 2), (2, 0)):
            ka, kb = key(verts[a]), key(verts[b])
            edges.setdefault((min(ka, kb), max(ka, kb)), []).append((normal, side))

    def skin_of(vertex: Any) -> str:
        bucket = votes.get(vertex) or {}
        outer = bucket.get("outer", 0)
        inner = bucket.get("inner", 0)
        if outer > inner:
            return "outer"
        if inner > outer:
            return "inner"
        return "axial"

    def angle(n1: Any, n2: Any) -> float:
        dot = sum(x * y for x, y in zip(n1, n2))
        na = sum(x * x for x in n1) ** 0.5 or 1.0
        nb = sum(x * x for x in n2) ** 0.5 or 1.0
        return math.degrees(math.acos(max(-1.0, min(1.0, dot / (na * nb)))))

    folds: list[float] = []
    boundary = 0
    multi = 0
    worst = (0.0, None)
    creases: list[dict[str, Any]] = []
    outside = 0
    by_side: dict[str, list[float]] = {"outer": [], "inner": [], "axial": [],
                                       "mixed": [], "cross_wall": []}
    cross_creases: list[dict[str, Any]] = []

    for edge, entries in edges.items():
        if len(entries) == 1:
            boundary += 1
            continue
        if len(entries) > 2:
            multi += 1
            continue
        mid = tuple((edge[0][axis] + edge[1][axis]) / 2.0 for axis in range(3))
        if not _in_region(mid, region):  # type: ignore[arg-type]
            outside += 1
            continue
        fold = angle(entries[0][0], entries[1][0])
        sides = {entries[0][1], entries[1][1]}
        side = sides.pop() if len(sides) == 1 else "mixed"
        # A cross-wall edge is a MIXED edge whose two endpoints sit on opposite
        # skins. That is a triangle bridging the wall - the signature of a sliver
        # along a seam - and NOT what a rim fold looks like, where both endpoints
        # are on the same skin and only the adjacent triangles disagree.
        cross_wall = (side == "mixed"
                      and {skin_of(edge[0]), skin_of(edge[1])} == {"outer", "inner"})
        by_side[side].append(fold)
        if cross_wall:
            by_side["cross_wall"].append(fold)
        folds.append(fold)
        if fold > worst[0]:
            worst = (fold, edge)
        if fold >= crease_deg:
            radius = math.hypot(mid[0], mid[1])
            crease = {
                "fold_deg": round(fold, 2),
                "at": [list(edge[0]), list(edge[1])],
                # The region keys are r/z/theta, so a caller reading a crease
                # should not have to recompute them (requested 2026-11-04).
                "r": round(radius, 3),
                "theta_deg": round(math.degrees(math.atan2(mid[1], mid[0]))
                                   % 360.0, 2),
                "z": round(mid[2], 3),
                "side": side,
                "cross_wall": cross_wall,
            }
            creases.append(crease)
            if cross_wall:
                cross_creases.append(crease)
    folds.sort()

    def at(quantile: float) -> float | None:
        if not folds:
            return None
        return round(folds[min(len(folds) - 1, int(quantile * len(folds)))], 2)

    creases.sort(key=lambda item: -item["fold_deg"])

    # A list of 60 creases cannot answer "what do I do next". When the extremes
    # all cross the wall at one radius, the answer is "move the seam", and it is
    # worth saying in words (requested 2026-11-04, after a report spent a round
    # working it out by excluding radii one at a time).
    seam_hint = _seam_hint(cross_creases)

    def stats_of(values: list[float]) -> dict[str, Any]:
        ordered = sorted(values)

        def at_side(quantile: float) -> float | None:
            if not ordered:
                return None
            return round(ordered[min(len(ordered) - 1,
                                     int(quantile * len(ordered)))], 2)

        return {"edges": len(ordered), "median": at_side(0.5),
                "p90": at_side(0.9),
                "max": round(ordered[-1], 2) if ordered else None}

    stats: dict[str, Any] = {
        "triangles": len(faces),
        "interior_edges": len(folds),
        "boundary_edges": boundary,
        "non_manifold_edges": multi,
        "fold_deg": {"median": at(0.5), "p90": at(0.9), "p99": at(0.99),
                     "max": round(worst[0], 2)},
        "fold_deg_by_side": {side: stats_of(values)
                             for side, values in by_side.items()},
        "side_rule": (
            "outer / inner / axial come from the OUTWARD normal's radial "
            "component at each triangle's centroid (>= +0.5 outer, <= -0.5 "
            "inner, otherwise axial), and an edge whose two triangles disagree "
            "is 'mixed'. That reads a wall's two skins apart only for a part "
            "that wraps around the Z axis (bottle base, shell of revolution, "
            "turned part); on a prismatic part the split means little. "
            "'cross_wall' is a SUBSET of 'mixed': those edges whose two "
            "endpoints belong to opposite skins (each vertex's skin is the "
            "majority vote of its triangles), i.e. the edge itself runs through "
            "the wall. A rim fold is NOT cross_wall - both of its endpoints are "
            "on the same skin and only the adjacent triangles disagree - so the "
            "0.3 mm tube's 64 rim edges at 90.0 deg stay 'mixed' and nothing "
            "else. 'mixed' and 'cross_wall' overlap: do not add them up. "
            "'mixed' is not an error"),
        "creases": len(creases),
        # 8 was a fixed cap, and two reports hit it: a five-petal base had 4586
        # creases and got the top 8, which cannot answer "where are they".
        "worst_creases": creases[:max(1, top)],
        "worst_creases_shown": min(len(creases), max(1, top)),
        "crease_threshold_deg": crease_deg,
    }
    if boundary:
        # One skin only: with open borders the "outer / inner" split has nothing
        # to split, so a border can read as a wall crossing. Reported 2026-11-04
        # on a surface patch whose skirt top edge (r=33, z=110, a BORDER) came
        # back as 3 cross-wall creases at 180.0 deg, with a hint telling the
        # caller to exclude r=33 - i.e. the whole bottle. The bucket is emptied
        # and the hint withheld, because on a patch neither means anything.
        for crease in creases:
            crease["cross_wall"] = False
        stats["fold_deg_by_side"]["cross_wall"] = stats_of([])
        stats.pop("seam_hint", None)
        stats["skin_note"] = (
            f"cross_wall is NOT reported: this mesh has {boundary} open boundary "
            f"edge(s), so it is a surface PATCH and not a closed shell. A patch has "
            f"one skin, which makes the outer/inner split - and therefore 'this edge "
            f"runs through the wall' - meaningless; a border can look like a wall "
            f"crossing. Measure continuity on the patch itself with region instead, "
            f"and re-run after the surface is closed or thickened."
        )
    # `and not boundary`, because the branch above just popped it: the old line
    # put the hint straight back, so a reply could carry `skin_note` ("cross_wall
    # is NOT reported on a patch") and `seam_hint` ("38 creases run THROUGH the
    # wall") side by side (reported 2026-11-06, twice - the numbers were identical
    # to the previous round because this line undid the fix).
    if seam_hint and not boundary:
        stats["seam_hint"] = seam_hint
    if region is not None:
        # Say what was left out, or "median 3.1 deg" reads as a whole-part fact.
        stats["interior_edges_total"] = len(folds) + outside
        stats["interior_edges_outside_region"] = outside
        stats["region"] = {
            key: [None if math.isinf(bound) else bound for bound in span]
            for key, span in region.items()
        }
        stats["region_note"] = (
            f"fold figures cover the {len(folds)} interior edge(s) whose midpoint "
            f"falls inside the region; {outside} edge(s) outside it were not "
            f"counted. boundary_edges and non_manifold_edges are still whole-mesh "
            f"- the same rule excluded.ambiguous_edges applies, except that one "
            f"only looks inside the region, so it can report fewer."
        )
    return stats


def _in_region(mid: tuple[float, float, float],
               region: dict[str, tuple[float, float]] | None) -> bool:
    """Is this edge midpoint inside the region filter? See ``_region_bounds``.

    Shared by the fold pass and the curvature pass, because a caller who says
    "look at the bottle base" means the same place in both answers (reported
    2026-11-04: ``region`` scoped ``fold_deg`` but the curvature block silently
    kept reporting the whole mesh).
    """
    if region is None:
        return True
    x, y, z = mid
    radius = math.hypot(x, y)
    theta = math.degrees(math.atan2(y, x)) % 360.0
    for key, value in (("r", radius), ("z", z), ("theta_deg", theta)):
        span = region.get(key)
        if span is None:
            continue
        lo, hi = span
        if key == "theta_deg" and lo > hi:
            # a wedge across +X: 350..10 means 350..360 plus 0..10
            if not (value >= lo or value <= hi):
                return False
            continue
        if not lo <= value <= hi:
            return False
    return True


def _seam_hint(cross_creases: list[dict[str, Any]]) -> str | None:
    """The sentence that turns a list of 60 creases into "move the seam".

    Kept separate from ``_fold_stats`` so the wording and the threshold can be
    checked without building a mesh that produces the condition: on a closed
    manifold tube a cross-wall edge cannot exist (both endpoints of every edge
    belong to one skin), so the triggering geometry only appears where two
    patches were joined with mismatched tessellation.
    """
    if len(cross_creases) < 3:
        return None
    worst_fold = max(item["fold_deg"] for item in cross_creases)
    if worst_fold < 60.0:
        return None
    radii = sorted(item["r"] for item in cross_creases)
    return (
        f"SEAM SLIVER, not a fold: {len(cross_creases)} crease(s) run THROUGH "
        f"the wall - one endpoint on the outer skin, one on the inner - and "
        f"they sit at r {radii[0]:.2f}..{radii[-1]:.2f} mm, worst "
        f"{worst_fold:.2f} deg. That is the signature of a joined seam "
        f"cutting a nearly FLAT region: the triangulation uses its largest "
        f"triangles where curvature is near zero, a thin wall is narrow "
        f"enough for one of them to bridge both skins, and that triangle's "
        f"normal sits between the two, so the dihedral reads like a fold. "
        f"Confirm it by re-measuring with region excluding that radius - if "
        f"the extremes collapse, the surface was fine and the seam should be "
        f"moved into a curved region. A real fold at a rim is 'mixed' but "
        f"NOT 'cross_wall'."
    )


FOLD_BACK_DEG = 175.0


class EmptyMesh(RuntimeError):
    """The STL export succeeded and contains no triangles.

    Distinct from every other export failure on purpose. ``_mesh_export`` used to
    wrap every exception in one paragraph about the in-context editing refusal,
    so an EMPTY export - a different cause with a different fix - was reported as
    "the part is loaded inside an assembly and has no window of its own", with
    advice ("open it as its own document") that cannot help. Reported 2026-11-04
    by a caller who followed that advice twice before noticing the file was 37
    bytes and the document had simply been hidden.
    """

# How many edge-lengths a radius may be smaller than before the reading is called
# unresolvable. A chorded facet covers a dozen degrees or so of its arc, so a
# normal edge has L/R below 0.3; the threshold sits far outside that, at L/R > 10,
# and it is an ORDER OF MAGNITUDE judgement, not a measured constant - it has to
# pass the two cases that look alike and are not:
#   * a cylinder's SEAM-DIRECTION edge: L 30, R 10, L/R = 3 - the edge runs along
#     a direction with no curvature, which is legitimate, and its reading (10) is
#     the same one the ring edges give;
#   * a circumcentre degenerate reading: L 3.3218 with R 0.0888 (L/R = 37) on a
#     0.3 mm wall that CATIA had just thickened, and L 2.2146 with R 0.0141
#     (L/R = 157) on the reporter's surface (B32 2026-11-04).
# Both were being called "cannot be built". Only the second kind should be dropped.
#
# A second check was tried and REMOVED, and the measurement is why: comparing the
# dual-circumcentre radius with L/(2 sin(fold/2)) and dropping edges on which they
# disagree by more than 4x. On the same 0.3 mm bottle base it excluded 3388 of
# 9411 edges and changed NOTHING that matters - min 0.1412 and 49 edges below the
# offset with it, min 0.1412 and 49 without it, p5 1.04 against 1.33. A rule that
# removes a third of the evidence and moves no conclusion is a rule that will
# later be quoted as if it did something.
RESOLVABLE_LENGTH_RATIO = 10.0


def _interpolate_bins(series: list[float | None]) -> list[float]:
    """Fill empty angular bins by linear interpolation, circularly.

    A coarse tessellation leaves bins with no vertex at all, and a gap in this
    series splits one lobe into two peaks - measured on B30 2026-11-10, where a
    five-lug base with 10-degree facets reported ten peaks on 72 five-degree bins.
    """
    n = len(series)
    known = [i for i, value in enumerate(series) if value is not None]
    if not known:
        raise EmptyMesh("no bin had a vertex in it")
    if len(known) == n:
        return [float(value) for value in series]  # type: ignore[arg-type]
    out: list[float] = [0.0] * n
    for index in range(n):
        value = series[index]
        if value is not None:
            out[index] = float(value)
            continue
        before = max((k for k in known if k < index), default=None)
        after = min((k for k in known if k > index), default=None)
        if before is None:
            before = max(known) - n
        if after is None:
            after = min(known) + n
        span = after - before
        weight = (index - before) / span if span else 0.0
        out[index] = (float(series[before % n]) * (1.0 - weight)
                      + float(series[after % n]) * weight)
    return out


def _prominent_maxima(series: list[float], amplitude: float,
                      step: float) -> list[float]:
    """Angles of the maxima that stand out, in degrees.

    Smoothing first (tessellation noise is per-bin; a lobe is not), then keeping
    only maxima whose PROMINENCE - how far they drop before the series rises
    again - is at least 15 % of the amplitude. Distance to the global maximum
    would not do: on a flat-topped lobe every bin is close to it, which is exactly
    how one lug became two peaks.
    """
    n = len(series)
    if n < 3:
        return []
    smooth = [(series[(i - 1) % n] + 2.0 * series[i] + series[(i + 1) % n]) / 4.0
              for i in range(n)]
    floor = max(0.15 * amplitude, 1e-9)
    found: list[float] = []
    for i in range(n):
        if not (smooth[i] >= smooth[(i - 1) % n] and smooth[i] > smooth[(i + 1) % n]):
            continue
        peak = smooth[i]
        left = peak
        for distance in range(1, n // 2 + 1):
            value = smooth[(i - distance) % n]
            if value > peak:
                break
            left = min(left, value)
        right = peak
        for distance in range(1, n // 2 + 1):
            value = smooth[(i + distance) % n]
            if value > peak:
                break
            right = min(right, value)
        if peak - max(left, right) >= floor:
            found.append(round((i + 0.5) * step, 2))
    return found


def _shape_profile(path: str, bins: int, cap: int,
                   top: int = 6) -> dict[str, Any]:
    """The circumferential profile of a mesh: r(θ) as numbers.

    The 2026-11-10 report is the reason this exists. A five-lug bottle base was
    built end to end - loft, pattern, thick surface, single closed solid - with a
    volume 3.15 % under the tutorial's and a centroid 0.36 mm off, and NOTHING in
    the tool set could say which: volume "looked reasonable", the mesh was
    manifold, the thickness back-computed to 0.4954 mm against 0.4953. The
    tutorial's own appendix D describes eight earlier versions that were all
    "successful" and all the wrong shape.

    So: bin every mesh vertex by angle about +Z and report the largest and
    smallest radius in each bin. A 5-lug base shows five maxima; a smooth bowl
    shows none. The volume of a shape and the shape itself are different
    questions, and only one of them was answerable.

    What this can and cannot say, because both matter: the radius is sampled from
    the mesh, so it is a LOWER bound by the chording (a 20 mm cylinder reads a few
    microns small), and a feature narrower than one bin is smeared across it. A
    peak count is therefore a hint that has to agree with the model, not a
    measurement of the design intent.
    """
    triangles = _stl_triangles(path, cap)
    if not triangles:
        raise EmptyMesh("the STL carries no triangles, so there is no profile")
    step = 360.0 / bins
    r_max = [-math.inf] * bins
    r_min = [math.inf] * bins
    z_lo = [math.inf] * bins
    z_hi = [-math.inf] * bins
    counts = [0] * bins
    volume6 = 0.0
    area = 0.0
    z_all_lo = math.inf
    z_all_hi = -math.inf
    for _normal, verts in triangles:
        (ax, ay, az), (bx, by, bz), (cx, cy, cz) = verts
        # signed tetra volume from the origin - exact for a closed, correctly
        # oriented mesh and a useful cross-check against catia_get_inertia
        volume6 += (ax * (by * cz - bz * cy)
                    - ay * (bx * cz - bz * cx)
                    + az * (bx * cy - by * cx))
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        area += 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
        for x, y, z in verts:
            r = math.hypot(x, y)
            theta = math.degrees(math.atan2(y, x)) % 360.0
            index = int(theta // step) % bins
            if r > r_max[index]:
                r_max[index] = r
            if r < r_min[index]:
                r_min[index] = r
            if z < z_lo[index]:
                z_lo[index] = z
            if z > z_hi[index]:
                z_hi[index] = z
            counts[index] += 1
            z_all_lo = min(z_all_lo, z)
            z_all_hi = max(z_all_hi, z)

    filled = [i for i in range(bins) if counts[i]]
    if not filled:
        raise EmptyMesh("no vertex fell in any angular bin")
    outer = [(i, r_max[i]) for i in filled]
    peak = max(value for _i, value in outer)
    trough = min(value for _i, value in outer)
    amplitude = peak - trough

    # The series has to be repaired before it is read, and both repairs are
    # measured rather than assumed. A coarse mesh leaves EMPTY bins (a 10-degree
    # tessellation fills half of 72 five-degree bins), and an empty bin used to
    # split one flat-topped lobe into two peaks - a five-lug base reported TEN
    # peaks on B30 2026-11-10. Then a flat top plus per-bin tessellation noise
    # adds maxima of its own; those are dropped by PROMINENCE, not by distance to
    # the global maximum, because on a plateau every bin is close to the maximum.
    series = _interpolate_bins([r_max[i] if counts[i] else None
                                for i in range(bins)])
    peaks = _prominent_maxima(series, amplitude, step)
    valleys = _prominent_maxima([-value for value in series], amplitude, step)
    profile = [
        {"theta_deg": round((i + 0.5) * step, 2),
         "r_max": round(r_max[i], 4),
         "r_min": round(r_min[i], 4),
         "z_min": round(z_lo[i], 4),
         "z_max": round(z_hi[i], 4),
         "vertices": counts[i]}
        for i in filled
    ]
    # Keep the reply readable: the extremes plus a coarse summary, not 72 rows of
    # JSON on every call (the same complaint that produced brief on
    # catia_check_surface).
    ordered = sorted(profile, key=lambda row: row["r_max"], reverse=True)
    return {
        "triangles": len(triangles),
        "bins": bins,
        "bin_deg": round(step, 3),
        "bins_filled": len(filled),
        "circumference": {
            "r_max_mm": round(peak, 4),
            "r_min_mm": round(trough, 4),
            "amplitude_mm": round(amplitude, 4),
            "mean_r_max_mm": round(sum(v for _i, v in outer) / len(outer), 4),
            "peak_angles_deg": peaks[:12],
            "trough_angles_deg": valleys[:12],
            "peak_count": len(peaks),
        },
        "axial": {"z_min": round(z_all_lo, 4), "z_max": round(z_all_hi, 4),
                  "height": round(z_all_hi - z_all_lo, 4)},
        "mesh_properties": {"volume_mm3": round(volume6 / 6.0, 3),
                            "area_mm2": round(area, 3)},
        "widest_bins": ordered[:max(1, top)],
        "narrowest_bins": ordered[-max(1, top):],
        "_profile": profile,
        "_r_by_bin": [round(r_max[i], 4) if counts[i] else None
                      for i in range(bins)],
    }


def _curvature_stats(path: str, thickness: float | None = None,
                     top: int = 3,
                     region: dict[str, tuple[float, float]] | None = None
                     ) -> dict[str, Any]:
    """Smallest radius of curvature the mesh can resolve, and where it is.

    A ThickSurface fails when the surface bends tighter than the offset it must
    carry - a concave radius below the thickness. CATIA says only "update
    failed", which is why the 2026-11-04 report rebuilt a 22-section model twice
    before working the radius out by hand (R ~ w^2/(6h) on two valley walls,
    0.19-0.24 mm against a 0.3 mm wall). This is the number that was missing.

    Estimator: for each interior edge, radius = (distance between the two
    adjacent triangles' CIRCUMCENTRES) / (angle between their normals, radians).
    For a chorded cylinder of radius R the facet-to-facet angle IS chord/R, so
    the estimate comes back as R rather than as a shape factor - which is what
    makes it comparable to a thickness at all. Measured on B30 2026-11-04
    against known geometry: an extruded r=10 circle reads 9.74 (-2.6 %) and a
    r=5 fillet band reads 4.77 (-4.5 %), so the estimate runs a few percent low -
    the direction that makes a surface look TIGHTER than it is, not looser.

    What it cannot do, said in the reply rather than discovered later: the mesh
    cannot see a feature smaller than its own facets. Such a feature arrives as
    a crease - a large angle across a short edge - and reports a near-zero
    radius. That is honest ("nothing smoother than this exists in the mesh") but
    it does not separate a tight smooth valley from a hard edge; ``fold_deg`` at
    the same point does, and a radius below the edge length should be read as
    "smaller than the mesh can resolve" rather than as a measurement.

    NOT every steep dihedral is a bend. At ``FOLD_BACK_DEG`` or more the two
    triangles face opposite ways, and radius = span/pi is then the facet size
    over pi rather than geometry. Two coincident patches with opposite
    orientation measure exactly 180.00 deg on every edge they share (B30
    2026-11-04) - which is how a duplicated or double-sided sheet becomes a
    "0.034 mm radius" with an actionable "widen that feature" attached, at the
    open top border of a skirt surface where there was no feature to widen
    (reported the same day). Those edges are counted in
    ``excluded.fold_back_edges`` and kept out of both the radius ranking and the
    thickness verdict.
    """
    faces = _stl_triangles(path, 400000)

    def key(point: Any) -> tuple[float, float, float]:
        return (round(point[0], 3), round(point[1], 3), round(point[2], 3))

    def angle(n1: Any, n2: Any) -> float:
        dot = sum(x * y for x, y in zip(n1, n2))
        na = sum(x * x for x in n1) ** 0.5 or 1.0
        nb = sum(x * x for x in n2) ** 0.5 or 1.0
        return math.degrees(math.acos(max(-1.0, min(1.0, dot / (na * nb)))))

    def circumcenter(verts: Any) -> Any:
        """Centre of the circle through a triangle's three corners.

        The dual length of an edge in a discrete curvature estimate is the
        distance between the two adjacent triangles' circumcentres: for a chorded
        cylinder that distance is the chord between the two facet centres, so
        angle/dual comes back as 1/R. Centroids do not work - their distance to
        the shared edge scales with the triangle's height, which made a r=10
        cylinder read 20.15 and, on a vertical edge, 57.3 (measured 2026-11-04).
        """
        a, b, c = verts
        ab = [b[i] - a[i] for i in range(3)]
        ac = [c[i] - a[i] for i in range(3)]
        abab = sum(x * x for x in ab)
        acac = sum(x * x for x in ac)
        abac = sum(ab[i] * ac[i] for i in range(3))
        det = abab * acac - abac * abac
        if abs(det) < 1e-12:
            return None
        d1 = abab / 2.0
        d2 = acac / 2.0
        u = (d1 * acac - d2 * abac) / det
        v = (d2 * abab - d1 * abac) / det
        return tuple(a[i] + u * ab[i] + v * ac[i] for i in range(3))

    edges: dict[Any, list[Any]] = {}
    for normal, verts in faces:
        centre = circumcenter(verts)
        if centre is None:
            continue
        for a, b in ((0, 1), (1, 2), (2, 0)):
            ka, kb = key(verts[a]), key(verts[b])
            edges.setdefault((min(ka, kb), max(ka, kb)), []).append(
                (normal, centre))

    rows: list[tuple[float, float, float, tuple[float, float, float], bool]] = []
    folded: list[tuple[float, float, tuple[float, float, float], bool]] = []
    unresolvable: list[tuple[float, float, float, tuple[float, float, float], bool]] = []
    border_vertices: set[Any] = set()
    boundary = ambiguous = 0
    outside = 0
    for edge, entries in edges.items():
        if len(entries) == 1:
            boundary += 1
            border_vertices.update(edge)
            continue
        if len(entries) > 2:
            # More than two triangles on one edge means two sheets coincide (or
            # a genuinely non-manifold mesh). Neither yields a curvature.
            ambiguous += 1
            continue
        mid = tuple((edge[0][axis] + edge[1][axis]) / 2.0 for axis in range(3))
        if not _in_region(mid, region):  # type: ignore[arg-type]
            outside += 1
            continue
        # The arc length is the distance between the two circumcentres (see
        # circumcenter above): centring on the local circle is what makes this
        # the surface's own radius rather than a function of triangle shape.
        span = math.dist(entries[0][1], entries[1][1])
        fold = angle(entries[0][0], entries[1][0])
        if fold < 1e-3:
            continue                      # flat: infinite radius, no information
        length = math.dist(edge[0], edge[1])
        near_border = edge[0] in border_vertices or edge[1] in border_vertices
        # Fold-back is judged BEFORE the span: two exactly coincident sheets have
        # coincident circumcentres, so span is 0 and the old order dropped them
        # as degenerate - which is why a duplicated sheet could disappear from
        # the count while a nearly-coincident one (span 0.1 mm, fold 180.00)
        # became a "0.034 mm radius". Same fault, two different silences.
        if fold >= FOLD_BACK_DEG:
            folded.append((fold, length, span, mid, near_border))
            continue
        if span < 1e-3:
            continue                      # coincident circumcentres, no arc

        radius = span / math.radians(fold)

        # A radius that is a small FRACTION OF THE EDGE it was measured across is
        # not a measurement - the reply's own `limits` has always said so, and
        # nothing acted on it; on a 0.3 mm wall that gap decided the verdict.
        # Measured on B32 2026-11-04 on a surface CATIA had just thickened by
        # 0.3 mm: an edge of 3.3218 mm reported 0.0888 mm (2.7 %, L/R = 37) and
        # the caller was told the offset "cannot be built without the two faces
        # crossing", while 7.16 deg of fold across that length is a bend of
        # ~27 mm, not 0.09. Same fault class as fold-back: a number the mesh
        # cannot support, quoted as geometry.
        if radius * RESOLVABLE_LENGTH_RATIO < length:
            unresolvable.append((radius, fold, length, mid, near_border))
            continue

        rows.append((radius, fold, length, mid, near_border))

    def chord_radius(fold: float, length: float) -> float | None:
        """The other way to read a radius: L / (2 sin(f/2)).

        Published beside the circumcentre value because the reply's own notes tell
        the caller to compare the two - and until 0.3.71 the number to compare
        with was never in the reply, so "they disagree by the ratio shown" pointed
        at nothing (reported twice, 2026-11-06). None when the fold is too small
        to divide by.
        """
        if fold <= 0.0:
            return None
        value = length / (2.0 * math.sin(math.radians(fold) / 2.0))
        return round(value, 4) if math.isfinite(value) else None

    def describe(row) -> dict[str, Any]:
        radius, fold, length, mid, near_border = row
        return {"radius_mm": round(radius, 4),
                "radius_chord_mm": chord_radius(fold, length),
                "fold_deg": round(fold, 2),
                "edge_length_mm": round(length, 4),
                "r": round(math.hypot(mid[0], mid[1]), 3),
                "theta_deg": round(math.degrees(math.atan2(mid[1], mid[0])) % 360.0, 2),
                "z": round(mid[2], 3),
                "at_open_border": near_border}

    excluded: dict[str, Any] = {
        "fold_back_edges": len(folded),
        "ambiguous_edges": ambiguous,
        "open_boundary_edges": boundary,
        "outside_region": outside,
        "unresolvable_edges": len(unresolvable),
    }
    if folded:
        # Shortest edge first: that is the one that produced the smallest bogus
        # radius, and therefore the one that got quoted back to the caller.
        sample = sorted(folded, key=lambda row: row[2])[:max(1, top)]
        excluded["fold_back_sample"] = [
            {"fold_deg": round(fold, 2),
             "edge_length_mm": round(length, 4),
             # What the 0.3.58 formula would have published for this edge.
             "radius_this_would_have_read_mm": round(span / math.pi, 4),
             "r": round(math.hypot(mid[0], mid[1]), 3),
             "theta_deg": round(math.degrees(math.atan2(mid[1], mid[0])) % 360.0, 2),
             "z": round(mid[2], 3),
             "at_open_border": near_border}
            for fold, length, span, mid, near_border in sample
        ]
        excluded["fold_back_note"] = (
            f"{len(folded)} edge(s) fold back by {FOLD_BACK_DEG:g} deg or more and "
            f"are EXCLUDED from the radius and from the thickness verdict: at that "
            f"angle the two faces point opposite ways, so 'radius' would be the "
            f"facet size divided by pi, not a bend. Two coincident patches with "
            f"opposite orientation measure exactly 180.00 deg on every shared edge "
            f"(B30 2026-11-04), so a duplicated or double-sided sheet - or a "
            f"surface that was split and left a coincident copy - lands here. A "
            f"genuine zero-radius knife edge reads the same, so check "
            f"'at_open_border' and whether the same location carries two sheets "
            f"before treating one as geometry. Widen a feature only if the radius "
            f"below is a real one."
        )
    if ambiguous:
        excluded["ambiguous_note"] = (
            f"{ambiguous} edge(s) are shared by more than two triangles, which in "
            f"an exported mesh means two sheets coincide (the same surface "
            f"exported twice, or a trimmed copy left visible). No curvature can be "
            f"read across those either."
        )
    if unresolvable:
        sample = sorted(unresolvable, key=lambda row: row[0])[:max(1, top)]
        excluded["unresolvable_sample"] = [
            {"radius_mm": round(radius, 4),
             "radius_chord_mm": chord_radius(fold, length),
             "edge_length_mm": round(length, 4),
             "radius_over_edge": round(radius / length, 4),
             "fold_deg": round(fold, 2),
             "r": round(math.hypot(mid[0], mid[1]), 3),
             "theta_deg": round(math.degrees(math.atan2(mid[1], mid[0])) % 360.0, 2),
             "z": round(mid[2], 3),
             "at_open_border": near_border}
            for radius, fold, length, mid, near_border in sample
        ]
        excluded["unresolvable_note"] = (
            f"{len(unresolvable)} edge(s) report a radius SMALLER THAN THEIR OWN "
            f"LENGTH, which is the one rule this estimate has always published: "
            f"such a number is smaller than the mesh can measure, not a measured "
            f"value. They are excluded from the radius ranking and from the "
            f"thickness verdict. Read a sample both ways - 'radius_mm' (the "
            f"circumcentre) against 'radius_chord_mm' (L/(2 sin(f/2))) - and the "
            f"two differ by the factor you can see in the same row. To resolve such "
            f"a feature, refine the mesh (a smaller STL facet), not the model."
        )
    if not rows:
        # Keep the keys a caller reads programmatically, with None where there is
        # no value: a KeyError on 'min_radius_mm' would be a worse answer than a
        # null one, and the reason is in 'note' either way.
        block: dict[str, Any] = {
            "edges_measured": 0,
            "min_radius_mm": None,
            "min_radius_at_open_border": None,
            "tightest_edges": [],
            "tightest_smooth_radius_mm": None,
            "radius_percentiles_mm": None,
            "excluded": excluded,
            "note": ("no interior edge carries a bend that this estimate can use"
                     + (" - every bend measured folds back on itself"
                        if folded else "")),
        }
        if region is not None:
            block["region"] = {k: [None if math.isinf(b) else b for b in span]
                               for k, span in region.items()}
            block["region_note"] = (
                f"nothing inside the region is a bend this estimate can use; "
                f"{outside} edge(s) outside it were not counted.")
        if thickness is not None and thickness > 0:
            block["thickness_check"] = {
                "thickness_mm": thickness,
                "edges_tighter_than_thickness": 0,
                "worst": None,
                "verdict": ("nothing measurable is tighter than %.3g mm, because "
                            "nothing measurable is there: %d edge(s) fold back, "
                            "overlap, or cannot be resolved by this mesh and were "
                            "excluded. Curvature therefore cannot explain a failure "
                            "on this mesh - look at the surface's continuity, at a "
                            "seam, or at a self-intersection"
                            % (thickness, len(folded) + ambiguous
                               + len(unresolvable))),
            }
        return block

    rows.sort(key=lambda row: row[0])
    ordered = [row[0] for row in rows]

    def at(quantile: float) -> float:
        return round(ordered[min(len(ordered) - 1, int(quantile * len(ordered)))], 4)

    # Degenerate slivers can produce a huge angle across a hair-thin edge and a
    # radius of 0.001; the "smooth" reading excludes those so a caller has both
    # numbers instead of one that is technically a minimum and practically noise.
    smooth = [row for row in rows if row[1] <= 60.0] or rows
    block = {
        "edges_measured": len(rows),
        "min_radius_mm": round(rows[0][0], 4),
        "min_radius_at_open_border": rows[0][4],
        "tightest_edges": [describe(row) for row in rows[:max(1, top)]],
        "tightest_smooth_radius_mm": round(smooth[0][0], 4),
        "radius_percentiles_mm": {"p1": at(0.01), "p5": at(0.05),
                                  "median": at(0.5)},
        "method": ("per interior edge: radius = (distance between the two adjacent "
                   "triangles' circumcentres) / (angle between their normals). A "
                   "chorded cylinder of radius R returns R, so the number is "
                   "comparable to a wall thickness."),
        "limits": ("the mesh cannot resolve a feature smaller than its facets: such "
                   "a feature reads as a crease with a near-zero radius. Compare "
                   "radius with edge_length_mm - a radius below the edge length is "
                   "smaller than this mesh can measure, not a measured value. That "
                   "rule is APPLIED, not merely stated: those edges are counted in "
                   "excluded.unresolvable_edges and kept out of both the ranking and "
                   "the thickness verdict (the rule had been published since 0.3.51 "
                   "while nothing acted on it, and that gap decided a verdict on B32 "
                   "2026-11-04 - a 0.0141 mm radius across a 2.2146 mm edge, on a "
                   "surface CATIA had just thickened by 0.3 mm)."),
        "excluded": excluded,
    }
    if region is not None:
        block["region"] = {k: [None if math.isinf(b) else b for b in span]
                           for k, span in region.items()}
        block["region_note"] = (
            f"radius figures cover the {len(rows)} edge(s) whose midpoint falls "
            f"inside the region; {outside} edge(s) outside it were not counted."
        )
    if thickness is not None and thickness > 0:
        # Only edges that can CARRY a verdict: resolved (not excluded above) and
        # clear of an open border. A tight reading one facet in from a border
        # describes where the mesh ends as often as it describes a bend - this
        # reply has said so since 0.3.51 while the verdict used it anyway. On
        # B32 2026-11-04 that made a surface CATIA had just thickened by 0.3 mm
        # answer "cannot be built": 127 edges below 0.3, the worst of them a
        # 0.0141 mm radius across a 2.2146 mm edge.
        below = [row for row in rows if row[0] < thickness]
        p5 = at(0.05)
        skipped = len(folded) + ambiguous + len(unresolvable)
        tail = ""
        if skipped:
            tail = (f" {skipped} edge(s) were excluded before this count "
                    f"({len(folded)} fold-back, {ambiguous} multi-sheet, "
                    f"{len(unresolvable)} unresolvable); see 'excluded'.")
        # A MINIMUM is one edge; a verdict is about the surface. When a handful
        # of edges read tighter than the offset and the 5th percentile does not,
        # the tightness is local - a seam, a sliver, a feature below one facet -
        # and calling the whole surface unbuildable is the mistake this block is
        # here to stop: on B32 2026-11-04 it told a caller to re-design a surface
        # CATIA had just thickened by 0.3 mm (49 edges below 0.3, p5 1.04).
        #
        # at_open_border is deliberately NOT a filter here. An open tube with one
        # band has every edge touching its top or bottom ring, so filtering on it
        # drops the r=10 reading of a r=10 cylinder - measured while writing this.
        # It stays a LABEL on 'tightest_edges' so a caller can see where the
        # reading sits, and the thick-surface failure message uses it separately.
        if below and p5 < thickness:
            verdict = ("the surface bends tighter than the offset across a "
                       "population of edges, not one or two: %d edge(s) are below "
                       "%.3g mm and the 5th percentile is %.3g mm, so an offset of "
                       "%.3g mm cannot be built without the two faces crossing"
                       % (len(below), thickness, p5, thickness)) + tail
        elif below:
            verdict = ("INCONCLUSIVE: %d edge(s) read tighter than %.3g mm "
                       "(tightest %.3g mm, at the 'worst' entry), but they are a "
                       "minority - the 5th percentile is %.3g mm. That pattern is "
                       "a local artifact or a feature smaller than one facet as "
                       "often as it is a real bend, and this mesh cannot tell them "
                       "apart. Do not re-design on the minimum alone: check the "
                       "worst edge's radius_over_edge in "
                       "'excluded.unresolvable_sample', re-measure with region set "
                       "to that spot, or thicken and see."
                       % (len(below), thickness, below[0][0], p5)) + tail
        elif folded or unresolvable:
            verdict = ("no resolved edge bends tighter than %.3g mm, so nothing "
                       "this mesh can measure blocks the offset. The verdict rests "
                       "on the remaining edges only - widen a feature only if "
                       "excluded.fold_back_sample shows a real one, and treat an "
                       "'unresolvable' edge as a mesh limit, not as geometry."
                       % thickness) + tail
        else:
            verdict = ("no interior edge bends tighter than %.3g mm, so the offset "
                       "is not blocked by curvature on what this mesh can resolve"
                       % thickness)
        block["thickness_check"] = {
            "thickness_mm": thickness,
            "edges_tighter_than_thickness": len(below),
            "radius_p5_mm": p5,
            "worst": describe(below[0]) if below else None,
            "verdict": verdict,
        }
    return block



def _stl_scan(path: str, limit: int | None = None
              ) -> tuple[list[float], list[float], list[float] | None, int]:
    """Extent - and optionally the cloud - of an STL (binary or ASCII).

    Streams the file and tracks extremes, because a dense part exports hundreds
    of thousands of triangles. ``limit`` also keeps up to that many vertices as a
    flat ``[x, y, z, x, y, z, …]`` list: the assembly route needs the points, not
    the extent, because a box taken from two opposite corners and then rotated is
    NOT the box of the rotated part (see ``_mesh_cloud``).
    """
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    cloud: list[float] | None = [] if limit is not None else None
    seen = 0

    def add(x: float, y: float, z: float) -> None:
        nonlocal seen
        if x < lo[0]:
            lo[0] = x
        if y < lo[1]:
            lo[1] = y
        if z < lo[2]:
            lo[2] = z
        if x > hi[0]:
            hi[0] = x
        if y > hi[1]:
            hi[1] = y
        if z > hi[2]:
            hi[2] = z
        seen += 1
        if cloud is not None and len(cloud) < 3 * limit:
            cloud.extend((x, y, z))

    size = os.path.getsize(path)
    with open(path, "rb") as handle:
        head = handle.read(84)
        if len(head) < 84:
            raise CodedError(f"STL export produced only {size} bytes", code="NO_VISIBLE_GEOMETRY", stage="execute")
        triangles = struct.unpack("<I", head[80:84])[0]
        if triangles and size == 84 + 50 * triangles:
            for _ in range(triangles):
                record = handle.read(50)
                if len(record) < 50:
                    break
                values = struct.unpack("<12fH", record)
                for k in (3, 6, 9):
                    add(values[k], values[k + 1], values[k + 2])
        else:
            # ASCII STL: "vertex x y z" lines.
            handle.seek(0)
            for raw in handle:
                text = raw.strip()
                if text[:6].lower() == b"vertex":
                    parts = text.split()
                    if len(parts) >= 4:
                        add(float(parts[1]), float(parts[2]), float(parts[3]))
    if not seen:
        raise CodedError("STL export contained no triangles", code="NO_VISIBLE_GEOMETRY", stage="execute")
    return lo, hi, cloud, seen


def _stl_extent(path: str) -> tuple[list[list[float]], int]:
    """Min/max corner and vertex count from an STL (binary or ASCII)."""
    lo, hi, _cloud, seen = _stl_scan(path)
    return [lo, hi], seen
