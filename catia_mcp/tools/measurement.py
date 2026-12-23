"""Measurement and analysis tools for CATIA V5.

Distance, angle, inertia, bounding box, and part property queries.
"""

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
from catia_mcp.connection import CATIAConnection
from catia_mcp.regime import (
    BOOK_MASS,
    BOOK_TOPOLOGY,
    MASS_PROPERTIES,
    MESH_EXPORT,
    TOPOLOGY,
    SessionBooks,
)
from catia_mcp.update_errors import describe, failing_elements
from catia_mcp.arguments import (
    ELEMENT1_NAMES,
    ELEMENT2_NAMES,
    alias_properties as _alias_properties,
)
from catia_mcp.results import CodedError, ComponentNotFound
from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected, PreconditionRejected
from catia_mcp.topo_search import is_construction, nls_of, search_topology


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

# CATIA V5's SPAWorkbench Measurable API returns every value in MKS units
# (meters, m2, m3, kg.m2) regardless of the document's display units.
# Feature creation APIs, by contrast, take millimeters. All measurement
# results are therefore converted to mm-based units here, at the server
# boundary, so agents always see consistent mm/mm2/mm3 values.
_M_TO_MM = 1000.0
_M2_TO_MM2 = 1e6
_M3_TO_MM3 = 1e9

# Said once, in both part routes, whenever a mass was computed from a density the
# caller passed: the number is density x volume, and it is NOT the tensor's mass
# when the part carries a material. Measured 2026-10-24 on an 8000 mm3 block.
_MASS_NOTE = (
    "mass_kg = the density you passed x volume; mass_from_material_kg = the mass "
    "CATIA gets from the part's own material, and that is also the density the "
    "inertia tensor is computed with - so when the two masses differ, the tensor "
    "and mass_kg differ by the same ratio (measured 2026-10-24: a 8000 mm3 block "
    "reported 0.0628 kg for density 7850, 0.008 kg from the material, and Ixx "
    "3.33e-7 = 0.008/12*(0.02^2+0.01^2))."
)


def _uniform_thickness(volume_mm3: float | None,
                       area_mm2: float | None) -> float | None:
    """2V/A: the wall thickness of an evenly thick shell, and only that.

    Added because the number kept being computed by hand. A 0.3 mm thick-surface
    bottle base answered volume 10099.5 mm3 and area 67392.8 mm2, and 2V/A =
    0.2997 mm was the only way to say what the wall actually came out at, since
    a thickened surface is two faces plus a rim and V/A is therefore about t/2
    (2026-11-04).

    It is NOT a thickness gauge. A solid cube reports a third of its edge, and a
    part with one thick boss and one thin panel gets a single number that
    describes neither. It is published because the even shell is the case where
    the caller has no other way to check the result, and the key is named
    "uniform" so nobody reads it as a local measurement.
    """
    if not volume_mm3 or not area_mm2:
        return None
    if volume_mm3 <= 0 or area_mm2 <= 0:
        return None
    return round(2.0 * volume_mm3 / area_mm2, 4)


# The two buckets a PART measurement publishes, in the same words on both part
# routes (the active document and `document=`). The assembly route has had them
# since 0.3.34; on a part they answer the one question `elapsed_ms` cannot: two
# parts of the same tool differed by 12x (174.3 ms against 2 117.3 ms) and the
# reply said nothing about where it went (reported 2026-10-28, §6.2).
_PART_COST_NOTE = (
    "the same two buckets the assembly route publishes, for one part: 'parts_ms' "
    "is this part's own measurement and 'overhead_ms' is everything else, which on "
    "this route is finding the document you named and building the reply - "
    "parts_ms + overhead_ms = elapsed_ms. Inside parts_ms there are three terms "
    "that add up exactly: 'measure_ms' reading volume / area / centroid, "
    "'tensor_ms' borrowing the activation for the inertia tensor (including the "
    "work of saying WHY it is missing, which walks the open assemblies), and "
    "'parts_other_ms', the remainder - fetching the main body, its shape count, "
    "the density arithmetic. 'tensor_ms' is the field that explains a slow part: a "
    "tensor that cannot be read still pays for the activation attempt")

def _cost_remainder(parts_ms: float, *terms: float) -> tuple[float, str | None]:
    """The last bucket of a cost breakdown: whatever the other terms did not take.

    Rounded, and deliberately NOT clamped at zero. `parts_ms`, `measure_ms` and
    `tensor_ms` are three separate clock readings each rounded to 0.1 ms; the two
    windows are inside the total, but their ROUNDED values can exceed a total that
    rounded the other way. Clamping the remainder to 0 then breaks the one promise
    the note makes - "three terms that add up exactly" - by up to 0.15 ms.

    A negative remainder is not negative time. It is that rounding, and naming it
    is cheaper than a number that does not close: the three fields then add up to
    `parts_ms` to the digit, and the sentence beside them says why one is -0.1.
    """
    remainder = round(parts_ms - sum(terms), 1)
    if remainder >= 0:
        return remainder, None
    return remainder, (
        f"the windows above were each rounded to 0.1 ms and round "
        f"{-remainder:.1f} ms past this part's total, so the remainder is negative "
        "by that much - no step took negative time, and the three fields still add "
        "up to parts_ms exactly")


# How many STL vertices a part's cloud may hold while an assembly is being
# measured. The cloud is kept per PART and transformed once per INSTANCE, so the
# memory is bounded by this and the time by the instance count. Typical parts in
# the acceptance assemblies are 500-5 400 vertices; 200 000 is far above that and
# still only 4.8 MB per part as a flat list of floats.
_MESH_CLOUD_LIMIT = 200_000

# The values `source` takes when a part's box was bounded from its MESH, whose
# points are a FLAT list [x0, y0, z0, x1, ...] rather than a list of triplets.
#
# Two spellings because the two cases are different facts - "you asked for the
# mesh" and "the vertex sweep had nothing at an extremum, so the mesh was the
# fallback" - and one place that answers the question both readers ask. 0.3.45
# added the first spelling and taught the PRODUCER about it only; five readers
# still compared against the second one by hand, and the assembly route died with
# `'float' object is not subscriptable` on its first real call (reported
# 2026-11-01). Never compare a source against these strings directly - call
# _from_mesh, and `tests/test_reported_issues_2026_11_01_v0346.py` will fail if a
# sixth spelling appears.
MESH_SOURCES = frozenset({"mesh", "mesh_fallback"})


# WHY a box came from a mesh. The producer knows - it is the branch it took -
# so it records it, and the reader that writes the sentence does not have to
# guess from the source string. That guess is exactly what 0.3.45 got wrong.
MESH_ASKED_FOR = "method_mesh"
MESH_NO_VERTEX = "no_vertex_at_extremum"
#: Why an assembly's part was bounded from its mesh although vertices were asked
#: for: it has more vertices than the cap that bounds the sweep, and a capped
#: sweep is the box of a SAMPLE (0.3.153). The 2026-11-20 report paid 200 s for
#: that route over 17 instances; the same parts through their meshes cost
#: seconds, and the mesh box is the tighter of the two.
MESH_VERTEX_COUNT = "more_vertices_than_the_cap"
#: Why a part was bounded from its mesh although its VERTEX sweep answered: the
#: box those vertices give cannot contain the solid's own volume, so it is not an
#: envelope of anything. Measured on the 2026-12-02 report's P06_bigshaft: 9
#: vertices (a revolve contributes none - its extremum is on a cylindrical face -
#: and these nine all came from the flat slot) gave 20 x 3 x 6 = 360 mm3 for a
#: solid of 40 748.7 mm3. The assembly route published that as the part's
#: `local_dimensions` with no caveat, and 130 x 25 x 25 is the answer it needed.
#:
#: THE TEST IS ONE COMPARISON AND IT CANNOT BE FOOLED: every mm3 of material is
#: inside the true box, so box_volume >= solid_volume is NECESSARY. It is not
#: sufficient - a box that is generous in one axis can still be short in another
#: while holding the volume - but it catches this whole class (a sweep that never
#: saw the feature the extent comes from) for the price of one measurable.
MESH_VERTEX_BOX_SHORT = "vertex_box_cannot_hold_the_solid"


def _from_mesh(source: Any) -> bool:
    """Whether this box was bounded from a mesh cloud (flat points, not triplets)."""
    return source in MESH_SOURCES

# Mesh boxes measured from the SAVED file, keyed by that file's identity. The copy
# route (the only one used for an in-context part) reads the file, so an unchanged
# file gives the same box - and the route costs 12-17 s per part on B30 (measured
# 2026-10-26). Only this route is cached: an in-place export may include unsaved
# edits, which no file identity can describe.
_MESH_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_MESH_CACHE_LIMIT = 48
# A cloud bigger than this is not kept (it would be 1.2 MB+ each); the extent still
# is, so an extent-only caller keeps hitting the cache.
_MESH_CACHE_CLOUD_LIMIT = 50_000

# What happened to the per-part mesh cache on this call, in words a caller can act
# on. Reported per part (0.3.72) because "why is this call slow" is a question
# about one part, not about the assembly: on the 2026-11-06 report's product, five
# curved parts paid an export on every call while six planar ones cost nothing.
_MESH_CACHE_NOTE = {
    "reused": ("this part's mesh box was reused from an earlier call: its file is "
               "unchanged (same size and modified time) and it had no unsaved "
               "edits, so the numbers are the same ones an export would give"),
    "kept": ("this part's mesh box came from an export of the live document, and "
             "the document was clean, so it was stored under its file and a later "
             "call over the same assembly can reuse it"),
    "unsaved": ("this part has unsaved edits, so its mesh box was NOT cached: a "
                "file key cannot describe a live document that differs from it"),
    "hit": "the mesh box came from the file cache",
}

# What this PROCESS has read, per JOB. Session state - CATIA's own caches are
# session state too, so two tool objects talking to one CATIA share it (a second
# book would report "first time" about a part this server had already read).
#
# It used to be `_MEASURED_PARTS` (a bare set) plus five attributes on
# `MeasurementTools`, and the cold/warm fields built from them were written out
# THREE times and missing from four branches. There is one book now
# (`catia_mcp.regime.SessionBooks`) and one function that turns it into fields.
_BOOKS = SessionBooks()


def _group_same_warnings(warnings: list[str]) -> list[str]:
    """One line per DISTINCT statement, naming every part it applies to.

    ``warnings`` is built per part, so four in-context parts of one assembly
    produced four copies of one long sentence differing only in the label - and
    a reader counts four problems (reported 2026-11-22, P9: "去重为一个汇总
    提示"). Grouping here rather than at each append site keeps the producers
    simple and gives one place to test.

    A line is only grouped when it LOOKS like ``<label>: <statement>`` and the
    statement is the same text: two parts that share a sentence share a fact,
    while two different sentences never merge. Order follows first appearance,
    so a reader still meets the warnings in the order the walk found them.
    """
    order: list[str] = []
    labels: dict[str, list[str]] = {}
    passthrough: dict[str, list[str]] = {}
    for line in warnings:
        label, sep, rest = line.partition(": ")
        if not sep or len(rest) < 40 or len(label) > 40:
            passthrough.setdefault(line, [line])
            order.append(line)
            continue
        key = rest
        if key not in labels:
            labels[key] = []
            order.append(key)
        labels[key].append(label)
    out: list[str] = []
    for key in order:
        if key in labels:
            names = labels[key]
            if len(names) == 1:
                out.append(f"{names[0]}: {key}")
            else:
                # Two parts can carry the SAME part number (P05_legrod and
                # P06_mir_legrod both answer 'P05_legrod' on the 2026-11-22
                # assembly), and a list that repeats a name reads as a typo.
                # The count says the truth: two documents, one part number.
                counted: dict[str, int] = {}
                for name in names:
                    counted[name] = counted.get(name, 0) + 1
                listed = ", ".join(f"{name} x{count}" if count > 1 else name
                                   for name, count in counted.items())
                out.append(f"{len(names)} parts ({listed}): {key}")
        else:
            out.extend(passthrough[key])
    return out


def reset_session_books() -> None:
    """Forget every first-reading and every warm time. Tests call this."""
    _BOOKS.reset()


def _file_identity(path: str) -> tuple[str, int, int] | None:
    """``(path, size, mtime_ns)`` - what makes a saved file's box reproducible."""
    try:
        stat = os.stat(path)
    except OSError:  # deleted, moved, or unreadable: do not cache
        return None
    return (os.path.normcase(os.path.abspath(path)), stat.st_size, stat.st_mtime_ns)


def _doc_is_saved(doc: Any) -> bool | None:
    """``Document.Saved`` - True when the live part IS what is on disk.

    The one cheap validity signal for a file-keyed cache, and it has to be read
    BEFORE the measurement, because the measurement itself destroys it:
    ``part.Update()`` clears the flag on a document that was not rebuilt at all.
    Measured on B30 2026-11-06 - a part reopened from disk read ``Saved: True``,
    and an ``Update()`` that changed nothing turned it to ``False`` while the
    file on disk, the geometry and the exported STL stayed byte-identical.

    ``None`` means this build does not answer the question, which is treated as
    "cannot vouch for it", not as "clean".
    """
    try:
        return bool(doc.Saved)
    except Exception:  # noqa: BLE001 - a missing property is not a clean file
        return None


def _mesh_cache_get(identity: tuple[str, int, int], want_cloud: bool
                    ) -> tuple[list[float], list[float], list[float] | None,
                               int] | None:
    entry = _MESH_CACHE.get(identity)
    if entry is None:
        return None
    if not want_cloud:
        return list(entry["lo"]), list(entry["hi"]), None, entry["seen"]
    cloud = entry.get("cloud")
    if cloud is None:
        # The stored entry has no cloud (it was too big to keep). Do NOT fake one
        # from the two corners: that is the diagonal bug of 0.3.23.
        return None
    return list(entry["lo"]), list(entry["hi"]), cloud, entry["seen"]


def _mesh_cache_put(identity: tuple[str, int, int],
                    result: tuple[list[float], list[float], list[float] | None, int],
                    want_cloud: bool) -> None:
    lo, hi, cloud, seen = result
    entry = _MESH_CACHE.get(identity)
    if entry is None:
        if len(_MESH_CACHE) >= _MESH_CACHE_LIMIT:
            _MESH_CACHE.pop(next(iter(_MESH_CACHE)))
        entry = _MESH_CACHE[identity] = {"lo": list(lo), "hi": list(hi),
                                         "seen": seen, "cloud": None}
    else:
        entry["lo"], entry["hi"], entry["seen"] = list(lo), list(hi), seen
    if want_cloud and cloud is not None and len(cloud) // 3 == seen \
            and seen <= _MESH_CACHE_CLOUD_LIMIT:
        entry["cloud"] = cloud


def _principal_moments(matrix: list[list[float]]) -> list[float] | None:
    """The three principal moments, ascending, or None when they cannot be read.

    None, not zeros: a tensor that is not a 3x3 of finite numbers has no
    principal moments, and answering [0, 0, 0] would read as "measured, and they
    are all zero" - the mistake 0.3.11 fixed for the tensor itself.
    """
    try:
        moments, _axes = tensor.jacobi(matrix)
    except tensor.TensorRejected:
        return None
    return [_sig(moment) for moment in moments]


def _sig(value: float, digits: int = 6) -> float:
    """Round to significant digits, not decimal places.

    Quantities that span many orders of magnitude - inertia in kg.m2 goes from
    1e-9 (a 2 g screw) to 1e2 (a jig) - cannot be rounded to a fixed number of
    decimals without either losing the small ones or padding the large ones.
    """
    try:
        return float(f"{float(value):.{digits}g}")
    except (TypeError, ValueError):
        return 0.0


def read_measurable_array(app: Any, measurable: Any, method: str, count: int) -> list[float]:
    """Run `measurable.<method> a` inside CATIA via SystemService.Evaluate and
    return the filled array (field-proven on V5R20 for GetCOG/GetPlane).

    Coordinates returned this way (GetCOG, GetPoint, GetPlane) are observed in
    the document's length unit (mm), unlike Area/Volume which are MKS.
    """
    code = (
        "Public Function catia_mcp_out(measurable)\n"
        f"    Dim a({count - 1})\n"
        f"    measurable.{method} a\n"
        "    catia_mcp_out = a\n"
        "End Function\n"
    )
    result = app.SystemService.Evaluate(code, 0, "catia_mcp_out", [measurable])
    values = [float(v) for v in result]
    if len(values) != count:
        raise CodedError(
            f"{method} returned {len(values)} values, expected {count}"
        , code="COM_RESULT_UNEXPECTED", stage="execute")
    return values


_MIN_DISTANCE_POINTS = (
    # GetMinimumDistance returns a distance and nothing else, and
    # GetMinimumDistancePoints needs an OUT array, which pywin32's late-bound
    # call cannot supply (it answers "type mismatch" / drops the result). The
    # CATScript engine can, so the pair of closest points is read there.
    "Public Function catia_mcp_minpoints(measurable, other)\n"
    "    Dim a(5)\n"
    "    measurable.GetMinimumDistancePoints other, a\n"
    "    catia_mcp_minpoints = a\n"
    "End Function\n"
)


def read_min_distance_points(app: Any, measurable: Any,
                             other_ref: Any) -> tuple[list[float], list[float]]:
    """Closest point on the measured object, and the matching point on ``other``.

    ``other_ref`` is a REFERENCE (a point object), not a Measurable: passing a
    Measurable raises "type mismatch" - measured on B30 2026-10-25.
    """
    result = app.SystemService.Evaluate(_MIN_DISTANCE_POINTS, 0,
                                        "catia_mcp_minpoints",
                                        [measurable, other_ref])
    values = [float(v) for v in result]
    if len(values) != 6:
        raise CodedError(
            f"GetMinimumDistancePoints returned {len(values)} values, expected 6"
        , code="COM_RESULT_UNEXPECTED", stage="execute")
    return values[:3], values[3:]


_BATCH_POINTS = (
    # Reading one point per SystemService.Evaluate call costs about 75 ms per
    # vertex, because each call compiles a fresh CATScript. Measured on B30
    # 2026-10-26: 8 vertices took 605 ms one at a time and 98 ms through this
    # function (6.2x), with identical coordinates - and the assembly bounding box
    # (2 049 vertices over 26 parts) spent 149 s of its 304 s in that loop.
    "Public Function catia_mcp_points(spa, refs)\n"
    "    Dim i, n, a(2)\n"
    "    n = UBound(refs) + 1\n"
    "    Dim out()\n"
    "    ReDim out(3 * n - 1)\n"
    "    For i = 0 To n - 1\n"
    "        spa.GetMeasurable(refs(i)).GetPoint a\n"
    "        out(3 * i) = a(0)\n"
    "        out(3 * i + 1) = a(1)\n"
    "        out(3 * i + 2) = a(2)\n"
    "    Next\n"
    "    catia_mcp_points = out\n"
    "End Function\n"
)


_BATCH_SWEEP = (
    # The whole sweep in ONE script call: enumerate the selection, drop the
    # construction cells by their NLS name, and read each survivor's coordinates.
    #
    # Why it exists: the per-cell route costs about 9.4 ms per topology cell warm
    # (26 parts, 3 349 cells, 31.5 s of a 43 s call) and 16-90 ms cold, because
    # every `sel.Item(i)`, `.Value.Name` and `.Reference` is a COM round trip from
    # Python. The same statements inside CATIA cost a fraction of that, so a
    # 70-instance assembly pays Python's overhead 3 349 times for no reason
    # (reported 2026-10-27: "cold 4.65x only annotated, not fixed").
    #
    # out(0) = cells returned by the search, out(1) = cells kept, out(2) =
    # characters of NLS name read (the size indicator), then 3 floats per kept
    # cell. The filter mirrors topo_search.is_construction: a leading type token
    # containing Wire/Border is construction, and so is a datum-plane border.
    "Public Function catia_mcp_sweep(sel, spa, limit)\n"
    "    Dim i, n, a(2), out(), kept, chars, name, head, skip\n"
    "    n = sel.Count\n"
    "    ReDim out(4 + 3 * n)\n"
    "    kept = 0\n"
    "    chars = 0\n"
    "    On Error Resume Next\n"
    "    For i = 1 To n\n"
    "        name = sel.Item(i).Value.Name\n"
    "        chars = chars + Len(name)\n"
    "        head = name\n"
    "        If InStr(name, \":\") > 0 Then head = Left(name, InStr(name, \":\") - 1)\n"
    "        skip = False\n"
    "        If InStr(head, \"Wire\") > 0 Then skip = True\n"
    "        If InStr(head, \"Border\") > 0 Then skip = True\n"
    "        If InStr(name, \"Brp:(GSMPlane.\") > 0 Then skip = True\n"
    "        If limit > 0 And kept >= limit Then skip = True\n"
    "        If Not skip Then\n"
    "            spa.GetMeasurable(sel.Item(i).Reference).GetPoint a\n"
    "            out(4 + 3 * kept) = a(0)\n"
    "            out(4 + 3 * kept + 1) = a(1)\n"
    "            out(4 + 3 * kept + 2) = a(2)\n"
    "            kept = kept + 1\n"
    "        End If\n"
    "    Next\n"
    "    out(0) = n\n"
    "    out(1) = kept\n"
    "    out(2) = chars\n"
    "    out(3) = 0\n"
    "    catia_mcp_sweep = out\n"
    "End Function\n"
)


def batch_vertex_sweep(app: Any, sel: Any, spa: Any,
                       stats: dict[str, Any] | None = None,
                       limit: int = 0
                       ) -> tuple[list[list[float]], int, int] | None:
    """``(points, cells, nls_chars)`` for a selection, in one script call.

    Returns None when the script route is refused, so the caller keeps its own
    per-cell reader: the numbers a caller acts on must not depend on whether this
    build accepts CATScript. ``stats["route"]`` says which route ran.

    ``limit`` caps how many points are READ (0 = all). It is applied inside the
    script, not afterwards: the single-part route wants at most 200 points, and
    reading 5 000 of them to throw 4 800 away would cost more than the route it
    replaced.
    """
    try:
        sel_count = int(sel.Count)
    except Exception:  # noqa: BLE001
        return None
    if sel_count <= 0:
        return [], 0, 0
    flat: list[float] = []
    for attempt in (1, 2):
        try:
            raw = app.SystemService.Evaluate(_BATCH_SWEEP, 0, "catia_mcp_sweep",
                                             [sel, spa, int(limit)])
            # Unset slots come back as Empty/None: a VBScript array is typed by
            # its first assignment, and `out(3)` is never written by the script.
            flat = [float(v) if v is not None else 0.0 for v in raw]
            break
        except Exception:  # noqa: BLE001 - the per-cell route still works
            if attempt == 2:
                if stats is not None:
                    stats["sweep_route"] = "per_cell"
                return None
            continue
    if len(flat) < 4:
        if stats is not None:
            stats["sweep_route"] = "per_cell"
        return None
    cells, kept, chars = int(flat[0]), int(flat[1]), int(flat[2])
    values = flat[4:4 + 3 * kept]
    if len(values) != 3 * kept:
        if stats is not None:
            stats["sweep_route"] = "per_cell"
        return None
    if stats is not None:
        stats["sweep_route"] = "one_call"
    return ([values[i:i + 3] for i in range(0, len(values), 3)], cells, chars)


def _route_name(route: Any) -> str:
    """Name the reader that ran, in the reply - including when nothing went wrong.

    ``points_route`` used to appear only on the degraded path, so a caller could
    not tell "the batch worked" from "this build has no such field" (reported
    2026-10-26). ``_local_box`` reports CATIA's half of it; this maps the internal
    value onto the published one.
    """
    if route == "per_point":
        return "per_point"
    if route == "batch_retried":
        return "batched_retried"
    return "batched"


def _pose_note(route: str) -> str:
    """What the pose reader did, in the words of the route that actually ran.

    Three routes, three sentences - including the one that read a single pose
    because that is all a narrowed call needs. A caller that branches on
    ``poses_route`` should never have to infer "the key is missing, so maybe it
    was the cheap path".
    """
    if route == "single":
        return ("this call was narrowed to one component, so exactly one "
                "placement was read. 'components_doc_ms' is NOT that one read: it "
                "also covers matching the name you passed against every component "
                "in the assembly (two COM string reads each), which is why a "
                "narrowed call on 70 instances still paid 303.3 ms for one pose in "
                "one B30 run on 2026-10-28 - three times what a single unfiltered "
                "read costs. That number is B30's, not a figure from anyone's "
                "acceptance run: the 2026-10-28 acceptance machine reads this same "
                "line at 166.5 ms and the 2026-10-29 one at 378.8 ms, so read it "
                "as 'the lookup can dominate the pose', not as a constant. "
                "'component_lookup_ms' - published beside "
                "'overhead_breakdown', not inside it, because it is a part of that "
                "block's first term - is the matching half; the rest is the pose. "
                "Drop 'component' to measure the whole assembly")
    if route == "per_component":
        return ("one COM round trip per instance: this build refused the script "
                "that reads them all in one call (~86 ms per instance on B30, so "
                "~6 s on 70 instances - the cost 0.3.34 removed). The numbers are "
                "the same; only the price differs")
    return ("every instance's placement (12 numbers) was read inside ONE CATIA "
            "script call. Before 0.3.34 each instance cost a round trip of its "
            "own: 5 036 ms of a 5 563 ms overhead block on 70 instances")


def _document_key(doc: Any) -> str:
    """The document's name, or ``""`` when it cannot be read.

    The regime book keys warm times by document, and a document whose name
    cannot be read simply gets no delta rather than a KeyError: the numbers are
    the answer, the label is a courtesy.
    """
    try:
        return str(doc.Name)
    except Exception:  # noqa: BLE001 - see docstring
        return ""


def _cost_first(payload: dict[str, Any]) -> dict[str, Any]:
    """Answer first, cost model next, per-component detail last.

    The 197.8-second call in the 2026-10-27 acceptance run came back CUT OFF in
    the caller's wrapper, and the two fields that say which regime produced that
    number - ``cold_parts`` and ``elapsed_note`` - sat at the back, behind 28
    per-part objects. So the most useful fields were exactly the ones a truncated
    reply loses. Nothing is dropped; the order is.
    """
    order = ("dimensions", "min", "max", "complete", "empty_assembly",
             "elapsed_ms", "regime", "session_first_parts", "parts_total",
             "cold_reasons", "part_boxes_total", "part_boxes", "parts_ms",
             "overhead_ms",
             "overhead_note", "overhead_breakdown", "component_lookup_ms",
             "poses_route", "poses_route_note", "after_cold", "elapsed_note",
             "document", "assembly_depth_max", "instances",
             "mesh_fallback_instances", "scope", "note_scope")
    head = {key: payload[key] for key in order if key in payload}
    for key in head:
        payload.pop(key)
    return {**head, **payload}


#: What a per-part cold/warm ratio means, in the same words on every entry.
#:
#: No numbers. This note has now carried wrong numbers twice: 0.3.36 quoted
#: 1.30x / 15.10x as "measured in one session", and 0.3.37 replaced them with a
#: range from the 0.3.36 run - which the very next session falsified, because all
#: seven 12-cell parts read 1.93x-3.70x, ABOVE the range's upper end, and P01 read
#: 18.84x against a 17.25x ceiling (reported 2026-10-29, §6.2). Adding a version
#: tag to a number that moves with the session does not make it stable; the fix is
#: to stop publishing multipliers here and let the two fields in this entry - which
#: ARE this call's reading - carry the value.
#:
#: The rule the report proposed, adopted as the standard: a range is published only
#: if it holds in three independent sessions. Otherwise: mechanism + the field.
_COLD_RATIO_NOTE = (
    "this part's FIRST measurement in the session against its latest warm one. The "
    "ratio is per PART - it is how much internal structure that part's first "
    "topology read has to build - and it moves between sessions on one unchanged "
    "model, so no multiplier is quoted here on purpose: 'cold_ms' and "
    "'cold_warm_ratio' in this entry ARE the reading. Use those two, and do not "
    "carry this part's ratio into a comparison with another part, assembly, "
    "session or version. The assembly-level 'cold costs N times warm' figure is a "
    "weighted sum over these, not a property of CATIA or of this code")

#: What `nls_chars` means, in the same words on both routes.
#:
#: A SIZE indicator, not a cost predictor. 0.3.29 claimed it was "the filter's
#: whole per-cell cost"; an acceptance run over 26 parts falsified that - nls/cell
#: varied 1.31x while ms/cell varied 5.49x (r = 0.34), and the part with the
#: longest paths (P10, 267 chars/cell) was the fastest (16.4 ms/cell). 0.3.31 makes
#: the sentence travel with the number, because the single-part route published the
#: number without it (reported 2026-10-27, §P3-3).
_NLS_NOTE = (
    "characters of NLS path the construction filter read (one path per cell): how "
    "much construction geometry there was to filter, NOT how long the sweep took. "
    "Measured on 26 parts: nls/cell varies 1.31x while ms/cell varies 5.49x "
    "(r = 0.34), and the part with the longest paths was the fastest. Treat this "
    "as a size indicator, not a cost predictor")


def _nls_fields(stats: dict[str, Any]) -> dict[str, Any]:
    """``nls_chars`` (and how many cells it covers) when the filter counted them.

    Characters of NLS path read by the construction filter: a SIZE indicator for
    how much construction geometry a part carries - not a cost predictor. It was
    published in 0.3.29 with the claim that it was "the filter's whole per-cell
    cost"; an acceptance run on 26 parts falsified that (nls/cell varies 1.31x
    while ms/cell varies 5.49x, r = 0.34, and the part with the longest paths was
    the fastest). Free to collect - the string is already in hand - so it rides
    along; it just does not explain the time (reported 2026-10-27).
    """
    if stats.get("nls_chars") is None:
        return {}
    fields: dict[str, Any] = {"nls_chars": stats["nls_chars"],
                              "nls_chars_note": _NLS_NOTE}
    cells, walked = stats.get("cells"), stats.get("nls_chars_cells")
    if walked is not None and cells is not None and walked < cells:
        # The single-part route walks at most 200 cells, so on a big part the
        # number is a SAMPLE. Say so rather than let it be compared with the
        # assembly route's full count.
        fields["nls_chars_cells"] = walked
    return fields


def read_measurable_points(app: Any, spa: Any, refs: list[Any],
                           fallback: Any = None,
                           stats: dict[str, Any] | None = None
                           ) -> list[list[float]]:
    """Every point's coordinates in ONE call, falling back to one call each.

    ``refs`` are topology references; ``spa`` is the document's SPAWorkbench and
    is passed INTO the engine so the Python side does not pay a COM round trip
    per vertex either. ``fallback`` is the per-point reader to use if the batched
    form is refused (it takes a reference and returns three floats).

    The batch is retried once before falling back, because the failure is not a
    property of the model: measured on B30 2026-10-26, the same 335 references
    went through this call in 424 ms on a warm session - and in 27.3 s (the
    per-point route, 335 x 82 ms) right after an assembly had been opened, when
    CATIA refused the script once and the silent fallback took over. A 60x
    slowdown that reports nothing is worse than a slow path that says so, hence
    ``stats["route"]``.
    """
    if not refs:
        return []
    for attempt in (1, 2):
        try:
            flat = list(app.SystemService.Evaluate(_BATCH_POINTS, 0,
                                                   "catia_mcp_points",
                                                   [spa, list(refs)]))
            if len(flat) == 3 * len(refs):
                values = [float(v) for v in flat]
                if stats is not None:
                    stats["route"] = "batch" if attempt == 1 else "batch_retried"
                return [values[i:i + 3] for i in range(0, len(values), 3)]
        except Exception:  # noqa: BLE001 - the slow route still works
            if attempt == 1:
                continue
    if stats is not None:
        stats["route"] = "per_point"
    if fallback is None:
        return []
    return [fallback(ref) for ref in refs]


def _pick(arguments: dict[str, Any], *names: str) -> str:
    """First present alias, or a message naming every accepted spelling.

    Callers reach for element1 / elem1_name / element1_name interchangeably -
    the schemas were not consistent about it - and a strict lookup then failed
    with "is a required property", which reads like the caller passed nothing
    at all rather than the wrong spelling.
    """
    for name in names:
        if arguments.get(name) is not None:
            return arguments[name]
    # ArgumentRejected, not ValueError: a plain ValueError carries no code and no
    # stage, so the server fell back to COM_ERROR with failure_stage "execute" -
    # a communication failure reported for a call that never reached CATIA, with
    # the "check in_work_object" paragraph attached. Reported 2026-10-31 and left
    # open for seven releases because the fix looked like it needed schema-level
    # `required`, which the aliases make impossible; the tool can say it itself.
    raise ArgumentRejected(
        "missing element argument: pass '%s' (accepted spellings: %s)."
        % (names[0], ", ".join(names))
    )


def _placement_scale_check(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A one-sided check that the placements were read in the unit they claim.

    Every instance's `placement_mm` is already in millimetres, so this cannot
    validate the factor - what it CAN see is the shape of a unit mix: an assembly
    whose instances all sit within a tenth of a millimetre of the origin while
    the parts they carry are millimetres to centimetres across, with more than one
    distinct placement (an assembly genuinely centred on its origin has one).

    Nothing is refused on it: the number may still be right, and the caller may
    know why. It is reported so the 1000x cannot be silent - which is the whole
    defect in the 2026-12-12 report, whose only visible symptom was a centre of
    gravity that read as the part's origin divided by 1000.
    """
    magnitudes = []
    for row in rows:
        placement = row.get("placement_mm")
        if not isinstance(placement, dict):
            continue
        try:
            magnitudes.append(math.sqrt(sum(float(placement[k]) ** 2
                                            for k in ("x", "y", "z"))))
        except Exception:                    # noqa: BLE001 - one row, not the rest
            continue
    sizes = []
    for row in rows:
        volume = row.get("volume_mm3")
        if isinstance(volume, (int, float)) and volume > 0:
            sizes.append(float(volume) ** (1.0 / 3.0))
            continue
        dimensions = row.get("dimensions")
        if isinstance(dimensions, dict):
            values = [abs(float(v)) for v in dimensions.values()
                      if isinstance(v, (int, float))]
            if values:
                sizes.append(max(values))
    if units.suspect_metres(magnitudes, sizes):
        return {"placement_scale": {
            "verdict": "SUSPECT_UNIT",
            "largest_placement_mm": round(max(magnitudes), 6),
            "largest_part_mm": round(max(sizes), 4),
            "why": ("every instance sits within 5% of the largest part's size of "
                    "the assembly origin, and their placements differ - which is "
                    "the shape of a 1000x unit mix, not of an assembly. CATIA's "
                    "Position is in the session's length unit; if that unit is "
                    "metres on this session, every world value above is 1000x too "
                    "small. Send the same call with position_unit='m' and compare "
                    "- the number itself is NOT withheld."),
        }}
    return {}


class MeasurementTools:
    """Tools for measurement and analysis in CATIA V5."""

    def __init__(self, connection: CATIAConnection) -> None:
        self.conn = connection
        # Set when a measurement had to open a component's part to reach it, so
        # the reply can say the session gained a document.
        self.opened_for_measurement: str | None = None
        # "hit" / "miss" for the last mesh export, so the reply can state whether
        # the box was read from the file this time or reused from an earlier call.
        self._mesh_last_cache: str | None = None
        # Which way the last _components_doc read the per-instance placements.
        # Kept on the instance rather than added to the signature: every test and
        # every caller stubs _components_doc(doc, only), and a third argument
        # would have been a breaking change for a diagnostic field. The server
        # runs tools on ONE worker thread, so the attribute cannot race with
        # itself inside one call.
        self._poses_route: str | None = None
        # Milliseconds a narrowed call spent matching the requested name against
        # every component, inside components_doc_ms. Published as a sub-bucket so
        # "components_doc_ms is that one read" stops being a false label
        # (reported 2026-10-28, §5.3).
        self._lookup_ms: float | None = None
        # Cold/warm bookkeeping lives in `_BOOKS` (module level, one book per
        # JOB), not on this object: what a part's first reading cost is a fact
        # about the session, and a second MeasurementTools sharing one CATIA must
        # answer it the same way. The four attributes that used to sit here grew
        # a second set when the inertia route needed them, and the two sets
        # disagreed about what "cold" meant - which is what `catia_mcp.regime`
        # exists to stop.

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "catia_measure_distance",
                "description": (
                    "Measure the minimum distance between two geometry elements. "
                    "Returns distance in mm. Elements resolve by tree name "
                    "(features, sketches, e.g. 'Pad.1', 'Sketch.2') or by "
                    "indexed topology ('Face.N' / 'Edge.N' as enumerated by "
                    "catia_list_faces / catia_list_edges on the final solid)."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        # The spellings come from the same tuple _pick() reads, and
                        # the list used to be maintained twice: elem1 and elem2 were
                        # accepted by the code and missing from here, so 0.3.43's
                        # unknown-argument check refused a spelling this tool's own
                        # description called accepted (reported 2026-10-31, P2-A).
                        **_alias_properties(
                            ELEMENT1_NAMES,
                            role="the first element",
                            description="Name of first element (feature, face, edge, point)."),
                        **_alias_properties(
                            ELEMENT2_NAMES,
                            role="the second element",
                            description="Name of second element."),
                    },
                    # Deliberately not required: the aliases above are equally
                    # valid, and jsonschema would reject them before the
                    # resolver could accept the alternative spelling.
                },
            },
            {
                "name": "catia_get_inertia",
                "description": (
                    "Get inertia properties: volume (mm3 and cm3), surface area (mm2 "
                    "and cm2), center of gravity (mm), mass in kg/g (if a density is "
                    "passed), and - for the active part only - the inertia matrix "
                    "(kg.m2, computed from the material density defined in CATIA). "
                    "All values are converted server-side from CATIA's internal MKS "
                    "measurement units. "
                    "On an assembly it aggregates per component: each component's own "
                    "volume / area / centre of gravity moved into world space by its "
                    "placement, summed volume-weighted, plus a 'components' list. "
                    "Sub-assemblies are expanded, not skipped: their leaves appear "
                    "with a path ('ASM/PART.1') and their placement composed, so "
                    "'components' adds up to the totals. The totals carry 'complete', "
                    "'instances' {total, measured, skipped} and, when anything was "
                    "left out, 'incomplete_because' - read that before using "
                    "volume_mm3 as the whole assembly's mass: it is then a PARTIAL "
                    "sum. Surface area is summed too (it is additive for disjoint "
                    "solids). The inertia matrix is not aggregated."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "position_unit": {
                            "type": "string",
                            "enum": ["mm", "cm", "m"],
                            "description": (
                                "The unit CATIA's `Position` values are in for THIS "
                                "session, because it is a global option and no API "
                                "reads it on this build: `app.SettingControllers` "
                                "answers Count=84 but Item(i) raises for every "
                                "index, and Document/Part/Product/Application "
                                "expose no unit attribute (measured 2026-12-12). "
                                "mm is what B30 returns - writing (-50,-40,140) and "
                                "reading the twelve components back gives exactly "
                                "that. 'm' is what the 2026-12-12 report's machine "
                                "returned: its instance with a local COG of "
                                "(0,0,0) came back at its own origin divided by "
                                "1000, and every other number in that report "
                                "follows from the same factor. Send 'm' and every "
                                "placement below is multiplied by 1000 before it "
                                "is composed. Default: mm."
                            ),
                        },

                        "density": {
                            "type": "number",
                            "description": "Material density in kg/m3 (optional, for mass calculation)",
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Measure THIS document's own Part instead of the "
                                "active one (alias: document_name). This is the "
                                "reliable route on an assembly: whether activating a "
                                "component's part really changes ActiveDocument "
                                "depends on whether that part has a window of its "
                                "own (reported both ways on B32), while naming the "
                                "document is unambiguous. A part that exists only as "
                                "a component is opened by path here. A "
                                "'<assembly>.CATProduct' is accepted too and measured "
                                "through the same per-component aggregation as an "
                                "active assembly. Every part route returns the same "
                                "keys (volume_mm3/cm3, area_mm2/cm2, "
                                "center_of_gravity_mm), whatever the call shape; a "
                                "quantity that could not be read is null with a "
                                "'<name>_error' beside it. Note that the inertia "
                                "TENSOR is only computed for the active document, so "
                                "this route returns volume / area / centroid without "
                                "a matrix."
                            ),
                        },
                        "scope": {
                            "type": "string",
                            "enum": ["main_body", "active_body"],
                            "description": (
                                "Both values mean the same thing - mass "
                                "properties of the whole solid - and the reply "
                                "echoes which word this call ended up using "
                                "('active_body' on the no-argument route, "
                                "'main_body' when document= names a part). "
                                "Accepted because the reply already published "
                                "these words while the schema refused them with "
                                "'must NOT have additional properties' "
                                "(2026-11-21 report, P1-18). There is no other "
                                "scope to ask for: inertia is defined for the "
                                "whole body, never for a face or a sketch."
                            ),
                        },
                        "document_name": {
                            "type": "string",
                            "description": (
                                "Alias of 'document', kept because callers used it "
                                "before the key was spelled 'document'. It is "
                                "declared here rather than only read below, so the "
                                "server's unknown-argument check can tell an alias "
                                "from a key this tool never uses (reported "
                                "2026-10-31, P2: 'component' used to land in that "
                                "gap and was dropped without a word)."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_get_bounding_box",
                "description": (
                    "Get the bounding box of the active part in mm. 'auto' (the "
                    "default) ALWAYS takes the STL mesh: exact for a solid whose "
                    "faces are all planar, a LOWER bound of about 0.5-0.7 % for one "
                    "with curved faces, because the mesh chords the curve. "
                    "'vertices' is the cheap sweep of the final shape's vertices - "
                    "exact only when every face is planar, and wrong by however much "
                    "the extremum sticks out when it does not (a cylinder has no "
                    "vertex at its diameter at all). 'mesh' is the same route as "
                    "'auto', stated explicitly. "
                    "With an assembly active it returns the WORLD box: each "
                    "component's local box is transformed by its placement and the "
                    "results are aggregated, per component as well as overall. Pass "
                    "'component' for one instance only - it matches TOP-LEVEL "
                    "components, and when the same part number is ALSO installed "
                    "inside a sub-assembly the reply reports complete: false, lists "
                    "those instances in 'also_nested' and 'skipped', and says the box "
                    "covers the top-level one only. With method='vertices' those "
                    "per-component boxes are vertex sweeps, so ANY part whose "
                    "extremum lies on a curved face is under-reported there - "
                    "revolved or not - and every such entry carries "
                    "lower_bound: true. The default does not have that problem any "
                    "more (0.3.114: on an assembly 'auto' is the mesh route, one "
                    "STL per distinct part). The true per-part box comes from "
                    "get_bounding_box(document='<part>"
                    ".CATPart', method='mesh'), which opens the part by path when it "
                    "exists only as a component. "
                    "document='<assembly>.CATProduct' works too: the world box never "
                    "needed the assembly to be ACTIVE (it is arithmetic on each "
                    "component's placement), and naming it is the only unambiguous "
                    "route when a second client can change ActiveDocument between "
                    "two calls. Each PART is bounded once and only the placement is "
                    "repeated, so the cost is per part, not per instance. A "
                    "sub-assembly is EXPANDED, not skipped: its parts are bounded as "
                    "if they had been placed directly here (the two placements "
                    "composed) and every entry says which level it came from with "
                    "'path' and 'depth'. "
                    "Exactness has a price, and there are TWO regimes. Warm, a part "
                    "costs about 200 ms + 3-5 ms per topology cell (B32 SP6, "
                    "2026-10-28: 3.2-4.9 ms/cell across the 28 acceptance parts, "
                    "after the sweep moved inside CATIA; it was 9.5 ms before). "
                    "COLD - the first time a part is touched in a session - the same "
                    "work costs 16-90 ms per cell, because CATIA builds that part's "
                    "internal representation on the first topology read: on the "
                    "28-part acceptance assembly the first call cost 173 s (0.3.31) "
                    "and 183 s (0.3.33) against 23 s and 25-26 s for the same call "
                    "right after (7.2-7.6x), with cells_scanned, vertices_used and "
                    "nls_chars IDENTICAL. Read these as RANGES, not constants: the "
                    "same model moved 4.65x -> 7.6x -> 7.24x in three versions with "
                    "the same geometry, and quoting one number as the model of the "
                    "machine is how a later run gets read as a regression. "
                    "'first_measure' per part "
                    "in 'parts', 'session_first_parts' and 'elapsed_note' say "
                    "which regime a "
                    "number came from; compare elapsed_ms across sessions only with "
                    "that in view. A 70-instance assembly is MINUTES cold, ~25 s "
                    "warm, and the server runs tools one at a time. "
                    "BUDGET BY PART, NOT BY INSTANCE - instances are free once "
                    "their part is bounded, so the number to plan with is 'how "
                    "many distinct parts'. Measured on V5-6R2020 B30 (0.3.154) on "
                    "the 2026-11-20 report's own hexapod, 17 instances over 7 "
                    "parts: the first touch of a part cost 1.8 s (the small "
                    "frame), 3.9-13.6 s (the crank arms and the leg rod) and "
                    "19.0 s (the link, which also paid an STL export), so that "
                    "assembly answered in 87 s cold and 13 s warm on "
                    "method='vertices', and 128 s cold on the default mesh route, "
                    "where every part pays an export instead of a topology build. "
                    "No route is cheaper than this on this build: Measurable, "
                    "Part, Body and SPAWorkbench expose no bounding-box member, "
                    "and the STL precision ExportData uses is a global CATIA "
                    "setting that cannot be passed per call. That was re-probed "
                    "for the 2026-11-23 report (P2-2), which asked for "
                    "method='exact': on a 25x45x80 block a Measurable answers "
                    "Volume and Area and RAISES for GetBox, GetBoundingBox, "
                    "CenterOfGravity, MomentsOfInertia, GetPlane, GetAxisSystem, "
                    "Length and Perimeter - the same for the whole body and for a "
                    "single face. So 'exact' is not a method this API can be "
                    "given, and a curved face's crown still comes from the mesh "
                    "(0.5-0.7 % short) or from the geometry that made it. "
                    "THE EXACT BOX IS A DIFFERENT TOOL, not a method on this one: "
                    "catia_get_extreme_point(axis='all') bisects a plane's minimum "
                    "distance to the solid and answers each of the six faces inside "
                    "a reported bracket (0.001 mm by default). Use it when a fit has "
                    "to be PROVED - a lower bound cannot do that, and on a rotated "
                    "ellipse the mesh answer here was 0.0464 mm (0.176 %) short. "
                    "So plan around the "
                    "cost rather than expecting it to shrink - measure the "
                    "instances you need, or pay it once up front with warm_up=true, "
                    "which runs "
                    "the same measurement and returns the COST instead of the box, so "
                    "that first read can be paid when the caller has idle time rather "
                    "than inside a call that needs the answer. 'cells_scanned', "
                    "'elapsed_ms' (total, and per part in 'parts'), 'parts_ms' and "
                    "'overhead_ms' report what it actually cost: overhead_ms is the "
                    "part no entry in 'parts' owns, so a share-of-total table built "
                    "from 'parts' alone is short by that much - 22-24 % of a warm "
                    "70-instance call across versions. Measure the instances you need "
                    "with "
                    "'component' "
                    "rather than the whole assembly when you can. A curved part's "
                    "mesh box is read from its SAVED file and reused while that "
                    "file's size and modified time are unchanged (its source_note "
                    "says 'reused') - that saves one export per curved part (~5-17 s "
                    "each). The cache belongs to the COPY route, and the copy route "
                    "is what runs when the part has no window of its own - the test "
                    "is whether activating it changes ActiveDocument. A part that "
                    "DOES change it is exported in place and never cached, because "
                    "its loaded state may hold edits that were not saved and no file "
                    "identity can describe them. catia_open_document cannot give an "
                    "already-loaded component a window (it activates it instead), so "
                    "a component always takes the cached route; the in-place route "
                    "is for a part opened from disk on its own."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "position_unit": {
                            "type": "string",
                            "enum": ["mm", "cm", "m"],
                            "description": (
                                "The unit CATIA's `Position` values are in for THIS "
                                "session, because it is a global option and no API "
                                "reads it on this build: `app.SettingControllers` "
                                "answers Count=84 but Item(i) raises for every "
                                "index, and Document/Part/Product/Application "
                                "expose no unit attribute (measured 2026-12-12). "
                                "mm is what B30 returns - writing (-50,-40,140) and "
                                "reading the twelve components back gives exactly "
                                "that. 'm' is what the 2026-12-12 report's machine "
                                "returned: its instance with a local COG of "
                                "(0,0,0) came back at its own origin divided by "
                                "1000, and every other number in that report "
                                "follows from the same factor. Send 'm' and every "
                                "placement below is multiplied by 1000 before it "
                                "is composed. Default: mm."
                            ),
                        },

                        "method": {
                            "type": "string",
                            "enum": ["auto", "vertices", "mesh"],
                            "default": "auto",
                            "description": (
                                "On a PART: auto (default) always takes the STL "
                                "mesh, exact for planar-faced solids and a lower "
                                "bound for curved ones; vertices is the cheap "
                                "sweep, exact only when every face is planar; mesh "
                                "is the same as auto, named explicitly. "
                                "ON A PART WITH MORE THAN 200 VERTICES, "
                                "method='vertices' STOPS AT 200 and the box comes "
                                "back short on any side whose extreme lies in the "
                                "vertices it never read - measured on B30 "
                                "2026-11-19 on a 194-point outline with 582 "
                                "vertices: max y 3.1941 where the part reaches "
                                "46.1033, 42.9 mm short, and 41 054 ms to get it "
                                "wrong. The reply says so in its first key "
                                "('summary') and sets bounds_code="
                                "'vertex_sweep_truncated'. That same part through "
                                "method='mesh' took 181 ms and gave 46.1033 - on a "
                                "big part the mesh is both the cheaper and the "
                                "tighter route, which is why auto takes it. "
                                "On an ASSEMBLY they differ, and it matters - AND "
                                "THEY DIFFER IN THE OPPOSITE WAY FROM WHAT 0.3.152's "
                                "TEXT SAID, which the 2026-11-20 report caught (P6): "
                                "auto is the MESH route on an assembly "
                                "(code: force_mesh = method in ('mesh', 'auto'), "
                                "since 0.3.114), one STL per distinct part rather "
                                "than per instance, cached by the part FILE so a "
                                "second call over an unchanged assembly answers "
                                "from the cache instead of exporting again (4.2 s "
                                "of window switching per part per call before "
                                "0.3.72; a part with unsaved edits is never "
                                "answered from the cache). method='vertices' is the "
                                "route that reads each component's VERTICES and "
                                "falls back to a mesh only for a part with no "
                                "vertices at all, so a part whose extremum sits on "
                                "a curved face (a drum-shaped end cap, a spherical "
                                "boss) would be under-reported by however far the "
                                "surface bulges - measured 2.392 mm and 8.99 mm on "
                                "a 20-part bracket, in the two directions its "
                                "acceptance was being checked in - which is exactly "
                                "why auto does not take it. Read 'exact' and "
                                "'bounds_code' in the reply: 'complete' only says "
                                "every instance got a box."
                            ),
                        },
                        "component": {
                            "type": "string",
                            "description": (
                                "Name of one instance in the active assembly "
                                "(see catia_list_components). Omit for all of them."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "description": (
                                "PART mode: which body to measure, by name (see "
                                "catia_list_bodies). Omit and the MAIN body is "
                                "measured - and if the main body is empty while "
                                "exactly one other body holds a solid, that body "
                                "is measured instead and the reply's 'scope' says "
                                "so. Two or more other bodies is a REFUSAL that "
                                "lists them, because picking one would be a guess. "
                                "Before 0.3.137 this tool only ever looked at "
                                "Part.MainBody, so a part whose solid sat in "
                                "another body answered 'That part has no solid "
                                "shape yet' while catia_get_inertia read its volume "
                                "(2026-11-15 report C3)."
                            ),
                        },
                        "allow_truncated": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "PART mode only. A vertex sweep reads at most 200 "
                                "vertices, and 200 of 582 is not a lower bound - "
                                "it is the box of a sample, short on any side "
                                "whose extreme lies in the ones not read "
                                "(measured 3.1941 against 46.1033, 42.9 mm, "
                                "2026-11-19). So by default a part with more than "
                                "200 vertices is bounded from its MESH instead "
                                "(tighter, and 181 ms against 41 054 ms on that "
                                "part), and the reply says so in 'method'. Set "
                                "this true to get the 200-vertex sample anyway; "
                                "it is still labelled bounds_code="
                                "'vertex_sweep_truncated' with vertices_missed."
                            ),
                        },
                        "include_curved": {
                            "type": "boolean",
                            "default": True,
                            "description": (
                                "Assembly mode only. A fully curved part has no "
                                "vertex at its extremum, so a vertex sweep cannot "
                                "bound it; with this on (the default) that part "
                                "falls back to its own STL mesh box and the "
                                "instance is marked source='mesh_fallback', which is "
                                "what makes 'complete' mean what it says. Turn it "
                                "off to keep every instance on the vertex route."
                            ),
                        },
                        "warm_up": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Pay the COLD cost on purpose: run the same "
                                "measurement, discard the geometry, and return what "
                                "it cost (parts_measured, session_first_parts, "
                                "per-part times). The first topology read of a part "
                                "costs 4-7x the later ones and lands inside whichever "
                                "call comes first - on the 28-part acceptance assembly "
                                "173-183 s against 23-26 s for the identical call right "
                                "after. "
                                "Warm up after opening an assembly, then measure. "
                                "There is no cheaper warm-up: CATIA's first-read "
                                "setup IS the work, and a per-part vertex box cannot "
                                "be cached from a file identity the way a mesh box "
                                "is (the live part may hold unsaved edits)."
                            ),
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Measure THIS document instead of the active one - "
                                "the unambiguous route, and the only way to get a "
                                "true mesh box for a part that lives inside an open "
                                "assembly. A part that exists only as a component is "
                                "not in the Documents collection, so it is opened by "
                                "path here (it stays open; the reply says so). "
                                "A Product document is accepted as well: its world "
                                "box is aggregated from the named document, so no "
                                "activation is involved, and method='mesh' works on "
                                "one - it takes each distinct part's mesh once, not "
                                "once per instance. (Until 0.3.72 this sentence "
                                "said mesh was refused for a Product. It had not "
                                "been since 0.3.45; the text was never updated, and "
                                "a 2026-11-06 report read it and concluded there was "
                                "no way to get a precise envelope for an assembly.) "
                                "Alias: document_name."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_get_extreme_point",
                "description": (
                    "The EXACT extreme of the SOLID along one axis, in mm - the "
                    "number the mesh cannot give. "
                    "WHY IT EXISTS: catia_get_bounding_box takes the STL mesh, and a "
                    "mesh chords a curved face, so its bounds are a LOWER bound. "
                    "Measured on B30 2026-12-03 on a rotated ellipse (semi-axes 30 "
                    "and 10, turned 30 deg, analytic half-width 26.457513): the mesh "
                    "answered 26.4111, short by 0.0464 mm (0.176 %). That is the "
                    "0.0675 mm the 2026-12-02 report saw on Z, and it is why 'six "
                    "extremes within 0.02 mm' could not be checked from this server. "
                    "GSD's HybridShapeFactory.AddNewExtremum is NOT the answer: it "
                    "builds and updates on a MainBody reference, but its own name "
                    "table answers only Direction and ExtremumType (GetIDsOfNames "
                    "with no typeinfo, 2026-12-03), so its coordinate cannot be read "
                    "at all, and a Measurable over it refuses GetPoint, GetCOG, "
                    "GetPlane and GetAxis. "
                    "WHAT THIS DOES INSTEAD: places a datum plane OUTSIDE the solid "
                    "and asks SPAWorkbench for the plane-to-solid MINIMUM DISTANCE. "
                    "Outside the body that distance is exactly (plane - extreme) "
                    "with slope 1, for any body, so the extreme is a SUBTRACTION - "
                    "measured on a box and on a cylinder: t - gap stays 20.0000000 "
                    "from t=25 down to t=20.001. Two plane positions are used and "
                    "their agreement is reported - but agreement is CONSISTENCY, "
                    "NOT PROOF: on the 2026-12-11 report's wheel (shina.CATPart) "
                    "that operator answered a surface at x=400 while the solid ends "
                    "at 322.32, with both readings agreeing, and this tool published "
                    "the 400 for five versions. As of 0.3.182 every claim is "
                    "therefore put against the STL mesh box, whose facets tessellate "
                    "the surface and so differ from the real box by the chord sag "
                    "alone (0.47-1.52 % of the extent, measured here); a claim "
                    "further out than that allowance is REFUSED with "
                    "EXTREME_CONTRADICTED and the numbers, never published. On that "
                    "wheel +x was refused for 77.875 mm against a 19.328 mm "
                    "allowance, and -x answered -322.320000, the design value. "
                    "Bisecting "
                    "'gap == 0' instead answers 0.001465 mm LARGE on every side, "
                    "because the distance solver floors at 0 under a gap of about "
                    "0.001 mm - so it is not used. One plane is created and then "
                    "MOVED by writing its Offset, so a probe costs 3-5 ms warm and "
                    "nothing is left in the tree (measured: the feature list is "
                    "unchanged by the run). "
                    "IT MEASURES THE SOLID, not the document - a visible surface or "
                    "wireframe outside the body is in the mesh box and NOT here, "
                    "which is the other thing a mesh box gets wrong. "
                    "'axis' takes '+x', '-x', '+y', '-y', '+z', '-z' or 'all'; "
                    "'all' answers the six extremes and the box they make, which is "
                    "the box a fit check needs (a lower bound cannot prove a part "
                    "fits; an interval can). "
                    "'tolerance_mm' (default 0.001) is the width of the bracket the "
                    "answer is proved to lie in, and the bracket IS reported - read "
                    "lower_mm/upper_mm when a comparison is tight, not the rounded "
                    "extreme_mm. "
                    "COST: about 15-25 probes per axis at 3-5 ms each warm (one "
                    "plane, no topology sweep), so the probes themselves are cheap - "
                    "plus ONE STL export for the cross-check above, which is the "
                    "larger part of the call (measured 814 ms on a 593-face wheel "
                    "and about 200 ms on a block). An axis whose claim the mesh "
                    "cannot confirm costs the caller the number, and that is the "
                    "trade this tool now makes on purpose. "
                    "WHERE IT CANNOT ANSWER, IT REFUSES: this route rides on "
                    "CATIA's plane-to-solid minimum distance, and that operator "
                    "stops telling the truth once the material no longer reaches the "
                    "datum planes. Measured 2026-12-03 on a pad built from a sketch "
                    "500 mm off PlaneXY: an x-plane 1 mm clear of the body answered "
                    "0.0, and the closest point it offered was x=41 on a body that "
                    "ends at x=40 - while the same plane on a body at the origin "
                    "answered 1.0. In that state this tool raises "
                    "DISTANCE_UNAVAILABLE or EXTREME_NOT_FOUND and says so, rather "
                    "than returning the zero; catia_get_bounding_box has no such "
                    "dependence and answers there, as a lower bound. One solid, "
                    "built near the origin, is the case measured exact."
                    "PART DOCUMENTS ONLY: for an assembly box use "
                    "catia_get_bounding_box, whose per-part routes stay mesh-based - "
                    "this tool bounds one solid."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "axis": {
                            "type": "string",
                            "enum": ["+x", "-x", "+y", "-y", "+z", "-z", "all"],
                            "default": "all",
                            "description": (
                                "Which extreme, in the solid's own axis system: "
                                "'+z' is the largest Z, '-z' the smallest. 'all' "
                                "(the default) does the six and returns the box."
                            ),
                        },
                        "tolerance_mm": {
                            "type": "number",
                            "default": 0.001,
                            "minimum": 0.000001,
                            "maximum": 1,
                            "description": (
                                "How wide a bracket the answer may be proved in "
                                "(mm). The bisection halves the bracket each probe, "
                                "so 0.001 costs about 10 probes more than 0.01 and "
                                "buys a 10x tighter interval. The report that asked "
                                "for this tool needed 0.02; the default is 50x "
                                "tighter than that for 0.01 s more."
                            ),
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Measure THIS PART document instead of the active "
                                "one. A part that exists only as a component of an "
                                "open assembly is opened by path (it stays open; the "
                                "reply says so). A Product document is refused: the "
                                "extremes of an assembly are not one solid's."
                            ),
                        },
                        "body": {
                            "type": "string",
                            "description": (
                                "Name of the body to bound. Omitted, it is the "
                                "body a measurement means (the in-work object, or "
                                "MainBody) and the reply says which."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_shape_audit",
                "description": (
                    "Does the SOLID have the SHAPE it was supposed to have? Bins "
                    "every mesh vertex by angle about +Z and reports the outer "
                    "radius r(theta): its amplitude, where the peaks and troughs "
                    "are, how many there are, and - with 'fold' - whether the "
                    "repeats agree with each other. "
                    "WHY THIS IS NOT catia_get_inertia: volume, area and centroid "
                    "can all be right while the shape is wrong. Measured case "
                    "(2026-11-10): a five-lug bottle base came out 3.15 % under the "
                    "tutorial's volume with the back-computed wall thickness "
                    "matching to 0.0001 mm - and the tutorial's own appendix "
                    "describes eight earlier versions that passed every such check "
                    "and were a smooth shallow bowl. A bowl has a near-constant "
                    "outer radius; a five-lug base does not, and that difference is "
                    "one number here. "
                    "READ IT AS MESH SAMPLES: r is a LOWER bound (the STL chords "
                    "curves) and a feature narrower than one bin is smeared across "
                    "it, so peak_count is a hint to check against the design, not a "
                    "measurement of intent. mesh_properties (volume and area) is "
                    "computed from the same triangles, which makes it a cross-check "
                    "of catia_get_inertia rather than a second copy of it. "
                    "Construction geometry is hidden for the measurement and "
                    "restored afterwards, so this reads the SOLID."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "bins": {
                            "type": "integer",
                            "default": 72,
                            "minimum": 8,
                            "maximum": 720,
                            "description": (
                                "Angular bins around +Z (default 72 = 5 degrees "
                                "each). Raise it for a shape with many narrow "
                                "features; lower it when the mesh is coarse."),
                        },
                        "fold": {
                            "type": "integer",
                            "minimum": 2,
                            "description": (
                                "Repeat count to test, e.g. 5 for a five-lug base. "
                                "Compares each bin's outer radius with the same bin "
                                "one repeat around, and reports the worst "
                                "disagreement and where it is. 'bins' is rounded "
                                "down to a multiple of this."),
                        },
                        "top": {
                            "type": "integer",
                            "default": 6,
                            "description": ("How many of the widest and narrowest "
                                            "bins to list."),
                        },
                        "document": {
                            "type": "string",
                            "description": ("Document name, if it is not the active "
                                            "one."),
                        },
                    },
                    "required": [],
                },
            },
            {
                "name": "catia_get_parameters",
                "description": (
                    "List all user-defined and computed parameters of the active part. "
                    "Includes dimensions, formulas, and design tables."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "filter": {
                            "type": "string",
                            "description": "Optional name filter (partial match)",
                        },
                        "feature": {
                            "type": "string",
                            "description": (
                                "Optional: only parameters whose full name contains "
                                "this feature name (e.g. '加厚曲面.4'). Added 0.3.203 "
                                "for the 2026-12-23 report C2: finding a GSD "
                                "thickness parameter to bind with catia_set_formula "
                                "was a hunt through the whole tree. Returns the full "
                                "parameter name (path) so it can be pasted into "
                                "catia_set_formula."
                            ),
                        },
                    },
                },
            },
            {
                "name": "catia_set_parameter",
                "description": (
                    "Set the value of a named parameter in the active part. "
                    "Useful for parametric design modifications."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Full parameter name (e.g., 'Part1\\\\Pad.1\\\\FirstLimit\\\\Length')",
                        },
                        "value": {
                            "type": "number",
                            "description": "New value for the parameter",
                        },
                    },
                    "required": ["name", "value"],
                },
            },
            {
                "name": "catia_update_part",
                "description": "Force update/rebuild of the active part. Recalculates all features.",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "catia_check_surface",
                "description": (
                    "Measure how smooth the active part's mesh is: the dihedral "
                    "angle between the two triangle normals across every interior "
                    "edge, so a G0 fold or a bad seam shows up as a number instead "
                    "of needing a zebra stripe picture. "
                    "THE ZEBRA CHECK ITSELF DOES NOT EXIST HERE: CATIA V5 exposes "
                    "no zebra, curvature comb, environment mapping or Match object "
                    "to automation - measured on B30 2026-11-03, the viewer answers "
                    "RenderingMode and returns an unresolvable attribute for Zebra, "
                    "EnvironmentMapping and AnalysisMode, and HybridShapeFactory "
                    "has AddNewHealing / AddNewBlend / AddNewConnect / "
                    "AddNewCurveSmooth / AddNewFill but no AddNewMatch. This tool "
                    "answers the same question from geometry. "
                    "HOW TO READ IT: fold_deg.median is the mesh's own chording of "
                    "curved faces and is NOT a defect - on a smooth cylinder every "
                    "facet edge carries a few degrees. What matters is whether any "
                    "edge sits far above that: fold_deg.max with worst_creases "
                    "gives the angle and the two endpoints of the worst edges. A "
                    "fold between surfaces meeting at a right angle reads ~90 and "
                    "does not improve by healing (measured: AddNewHealing at "
                    "Continuity 0, 1 and 2 all left it at 90.0). "
                    "boundary_edges counts edges used by one triangle only: normal "
                    "on the open border of a surface patch, a real gap when two "
                    "elements should have been joined. "
                    "SLIVERS ARE NOT FOLDS, and telling them apart is what "
                    "fold_deg_by_side.cross_wall is for: an edge whose two "
                    "endpoints belong to OPPOSITE skins (outer and inner) runs "
                    "through the wall, which is what a triangulation bridge across "
                    "a thin wall looks like, and its dihedral then reads like a "
                    "fold that the surface does not have. A real rim fold is "
                    "'mixed' but NOT 'cross_wall' - on a 0.3 mm tube all 64 rim "
                    "edges read 90.0 deg and none of them is cross_wall (measured "
                    "on a synthesised wall, 2026-11-04). These bridges appear "
                    "where a joined seam cuts a nearly FLAT region, because the "
                    "mesh uses its largest triangles there; "
                    "worst_creases[*].cross_wall marks them, and seam_hint appears "
                    "with the radius band and what to do about it. On an OPEN "
                    "surface patch (boundary_edges > 0) there is one skin, so "
                    "cross_wall is withheld and skin_note says why - a border can "
                    "otherwise read as a wall crossing. "
                    "CURVATURE: the 'curvature' block estimates the smallest radius "
                    "of curvature the mesh can resolve, with r/theta/z, and with "
                    "'thickness' it says how many edges bend tighter than that - the "
                    "question a failed ThickSurface leaves unanswered. NOT EVERY "
                    "STEEP DIHEDRAL IS A BEND: edges that fold back (>= 175 deg) are "
                    "counted in excluded.fold_back_edges and kept out of both the "
                    "radius and the verdict, because two coincident patches with "
                    "opposite orientation measure exactly 180.00 deg on every edge "
                    "they share (measured on B30 2026-11-04) - that is a duplicated "
                    "or double-sided sheet, and it is how a surface got a '0.034 mm "
                    "radius' with a 'widen that feature' attached where no feature "
                    "existed (reported 2026-11-04, at an open border the split was "
                    "about to cut away). Edges shared by more than two triangles "
                    "are counted as excluded.ambiguous_edges for the same reason - "
                    "these are the edges this same report lists as "
                    "non_manifold_edges, counted in the curvature pass only inside "
                    "'region' when one is given, so the two numbers can differ. "
                    "tightest_edges[*].at_open_border marks a real reading whose "
                    "edge ends on a border, and excluded.open_boundary_edges says "
                    "how many borders the mesh has. "
                    "SCOPE: this now measures the SOLID only. The STL export "
                    "contains every VISIBLE element, so construction geometry lying "
                    "on top of a solid used to be counted as part of it - reported "
                    "2026-11-10: 5 boundary and 3277 non-manifold edges with the "
                    "geometrical set on screen, 0 and 0 with it hidden, 11049 "
                    "against 4568 triangles, same solid. The tool hides the sets for "
                    "the export and puts every flag back afterwards, keeping visible "
                    "whatever CARRIES the solid (a ThickSurface lives inside its "
                    "set, and hiding that set empties the STL). The reply's 'scope' "
                    "says what was excluded and how many flags were restored, so a "
                    "number always states what it measured. Pass "
                    "include_construction=true to measure exactly what is on screen "
                    "instead - and read scope before comparing two runs."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "include_construction": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Measure what is ON SCREEN instead of the solid "
                                "alone. Off (the default since 0.3.99): every "
                                "geometrical set is hidden for the duration of the "
                                "export and restored afterwards, so "
                                "boundary_edges/non_manifold_edges describe the "
                                "solid. On: no hiding at all, which is the old "
                                "behaviour - the numbers then include visible "
                                "construction surfaces, and a set lying on a solid "
                                "reads as thousands of non-manifold edges. Use it "
                                "when the thing you are checking IS a surface patch "
                                "sitting in a set."
                            ),
                        },
                        "brief": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "Numbers only: drop how_to_read, side_rule, the "
                                "labelled vertex sample and the other fixed prose, "
                                "keeping document, scope, triangles, "
                                "boundary_edges, non_manifold_edges, fold_deg, "
                                "creases, curvature and warnings. The full report is "
                                "about 4k tokens, which a catia_run_plan pays at "
                                "every self-check step."),
                        },
                        "crease_deg": {
                            "type": "number",
                            "description": (
                                "Edges whose two triangles disagree by at least "
                                "this much are listed as creases (default 25). "
                                "Lower it to see gentle seams, raise it to see only "
                                "hard folds."),
                            "default": 25.0,
                        },
                        "cap": {
                            "type": "integer",
                            "description": (
                                "Read at most this many triangles (default "
                                "600000). A larger mesh is truncated and the reply "
                                "says so."),
                            "default": 600000,
                        },
                        "document": {
                            "type": "string",
                            "description": (
                                "Document name, if it is not the active one. The "
                                "active document is used otherwise."),
                        },
                        "top_creases": {
                            "type": "integer",
                            "description": (
                                "How many of the worst creases to list (default "
                                "8). Raise it when the count is in the thousands "
                                "and you need all of them - 'creases' already "
                                "reports the total, this only limits the list."),
                            "default": 8,
                        },
                        "thickness": {
                            "type": "number",
                            "exclusiveMinimum": 0,
                            "description": (
                                "Optional wall thickness in mm. Adds the "
                                "'curvature' block's verdict: how many interior "
                                "edges bend tighter than this, and where the worst "
                                "one is. This is the check a failing "
                                "catia_gsd_thick_surface needs - a ThickSurface fails when "
                                "the surface's concave radius is smaller than the "
                                "offset, and CATIA says only 'update failed'. "
                                "Measured on B30 2026-11-04 against known geometry: "
                                "an extruded r=10 circle reads 9.74 mm (-2.6 %) and "
                                "a r=5 fillet band reads 4.77 (-4.5 %). The "
                                "discrete estimate runs a few percent LOW, so a "
                                "radius within ~5 % of the thickness is the boundary "
                                "case it looks like, not a verdict."),
                        },
                        "region": {
                            "type": "object",
                            "description": (
                                "Restrict BOTH blocks - the fold statistics and the "
                                "curvature estimate - to one place in the model, so a "
                                "tight transition band is not averaged away by a "
                                "smooth wall and 'look at the bottle base' means the "
                                "same place in both answers. Any of the three keys, each "
                                "a [lo, hi] pair (either end may be null): 'r' = "
                                "distance from the Z axis, 'z' = height, "
                                "'theta_deg' = angle from +X in the XY plane, "
                                "0..360, and it WRAPS when lo > hi ([350, 10] is "
                                "the 20-degree wedge across +X). An edge counts "
                                "when its MIDPOINT is inside. Example, the ring a "
                                "report called 'too tight': {\"r\": [24, 28]}. "
                                "boundary_edges and non_manifold_edges stay "
                                "whole-mesh; the reply reports how many edges the "
                                "region excluded, in region_note (fold pass) and "
                                "curvature.region_note (radius pass) separately."),
                            "properties": {
                                "r": {"type": "array", "items": {"type": "number"}},
                                "z": {"type": "array", "items": {"type": "number"}},
                                "theta_deg": {"type": "array",
                                              "items": {"type": "number"}},
                            },
                        },
                    },
                    "required": [],
                },
            },
        ]



    def execute(self, tool_name: str, arguments: dict[str, Any]) -> str:
        match tool_name:
            case "catia_measure_distance":
                return self._measure_distance(
                    _pick(arguments, *ELEMENT1_NAMES),
                    _pick(arguments, *ELEMENT2_NAMES))
            case "catia_get_inertia":
                return self._get_inertia(arguments.get("density"),
                                         arguments.get("document")
                                         or arguments.get("document_name"),
                                         arguments.get("scope"),
                                         arguments.get("position_unit"))
            case "catia_get_bounding_box":
                reply = self._get_bounding_box(
                    arguments.get("method", "auto"),
                    arguments.get("component"),
                    arguments.get("document") or arguments.get("document_name"),
                    bool(arguments.get("include_curved", True)),
                    arguments.get("body"),
                    bool(arguments.get("allow_truncated", False)),
                    arguments.get("position_unit"))
                # warm_up runs the same measurement and throws the geometry away:
                # the point is to make CATIA pay its first-read cost now rather
                # than inside the call that needs the answer (reported 2026-10-27).
                if arguments.get("warm_up"):
                    return self._warm_up_report(reply)
                return reply
            case "catia_get_extreme_point":
                return self._extreme_point(
                    str(arguments.get("axis") or "all"),
                    float(arguments.get("tolerance_mm", 0.001)),
                    arguments.get("document") or arguments.get("document_name"),
                    arguments.get("body"))
            case "catia_shape_audit":
                return self._shape_audit(
                    int(arguments.get("bins", 72)),
                    int(arguments["fold"]) if arguments.get("fold") else None,
                    arguments.get("document") or arguments.get("document_name"),
                    int(arguments.get("top", 6)))
            case "catia_get_parameters":
                return self._get_parameters(arguments.get("filter"),
                                            arguments.get("feature"))
            case "catia_set_parameter":
                return self._set_parameter(arguments["name"], arguments["value"])
            case "catia_update_part":
                return self._update_part()
            case "catia_check_surface":
                return self._check_surface(
                    float(arguments.get("crease_deg", 25.0)),
                    int(arguments.get("cap", 600000)),
                    arguments.get("document") or arguments.get("document_name"),
                    arguments.get("region"),
                    int(arguments.get("top_creases", 8)),
                    float(arguments["thickness"]) if arguments.get("thickness")
                    else None,
                    # include_construction is "measure what is on screen", so it
                    # must stay opt-in: the default answers for the SOLID, which
                    # is the question a finished part raises (0.3.99).
                    bool(arguments.get("include_construction", False)),
                    bool(arguments.get("brief", False)))
            case _:
                raise ArgumentRejected(f"Unknown measurement tool: {tool_name}")

    def _evaluate_floats(self, script: str, func: str, params: list) -> list[float]:
        """Run a VBScript function inside CATIA and return its array as floats.

        In/out CATSafeArrayVariant parameters (GetCOG, GetPoint, GetPlane,
        GetInertiaMatrix) do not marshal through late-bound IDispatch: the
        Python list is passed by value and silently left untouched. The
        R20-documented route (also used by pycatia, field-proven on V5R20)
        is SystemService.Evaluate running a VBScript function that declares
        the array locally and returns it.
        """
        raw = self.conn.app.SystemService.Evaluate(script, 0, func, params)
        return [float(v) for v in raw]

    def _read_measurable_array(self, measurable: Any, method: str, count: int) -> list[float]:
        """Call an array-filling Measurable method inside CATIA and return it."""
        return read_measurable_array(self.conn.app, measurable, method, count)

    _VBS_INERTIA = (
        "Public Function catia_mcp_inertia(oBody)\n"
        "    Dim oSPA, oInertia, i\n"
        "    Dim m(8)\n"
        "    Dim a(9)\n"
        "    Set oSPA = CATIA.ActiveDocument.GetWorkbench(\"SPAWorkbench\")\n"
        "    Set oInertia = oSPA.Inertias.Add(oBody)\n"
        "    oInertia.GetInertiaMatrix m\n"
        "    a(0) = oInertia.Mass\n"
        "    For i = 0 To 8\n"
        "        a(i + 1) = m(i)\n"
        "    Next\n"
        "    catia_mcp_inertia = a\n"
        "End Function\n"
    )

    # Same measurement, but the workbench comes from the DOCUMENT THAT HANDED THE
    # BODY IN instead of from CATIA.ActiveDocument. That difference is the whole
    # of report P2-22 (2026-11-22): the `document=` route used to answer
    # `tensor: null` with `not_on_this_route`, and the only documented way to get
    # a matrix was to borrow the activation - which a part loaded in context
    # cannot give up (see `_tensor_for`).
    #
    # Measured on B30 2026-11-22 on a 40x40x40 block: the tensor read through its
    # OWN document's workbench is identical to the one read while that document
    # was active (0.064 mass, 1.7e-05 diagonal), and ActiveDocument was left on
    # the other document both before and after the call. So no activation is
    # needed at all - which is better than the `borrow_focus` the report
    # suggested, because it moves nothing the caller can see.
    _VBS_INERTIA_DOC = (
        "Public Function catia_mcp_inertia_doc(oDoc, oBody)\n"
        "    Dim oSPA, oInertia, i\n"
        "    Dim m(8)\n"
        "    Dim a(9)\n"
        "    Set oSPA = oDoc.GetWorkbench(\"SPAWorkbench\")\n"
        "    Set oInertia = oSPA.Inertias.Add(oBody)\n"
        "    oInertia.GetInertiaMatrix m\n"
        "    a(0) = oInertia.Mass\n"
        "    For i = 0 To 8\n"
        "        a(i + 1) = m(i)\n"
        "    Next\n"
        "    catia_mcp_inertia_doc = a\n"
        "End Function\n"
    )

    def _spa_workbench(self) -> Any:
        """Get the SPAWorkbench measurement workbench.

        GetWorkbench is documented on Document, not Application, so try the
        active document first and keep the application call as a fallback
        for environments where it happens to resolve there.
        """
        doc = self.conn.active_document
        try:
            return doc.GetWorkbench("SPAWorkbench")
        except AttributeError:
            return self.conn.app.GetWorkbench("SPAWorkbench")

    def _resolve_reference(self, part: Any, name: str) -> Any:
        """Resolve an element name to a CATIA Reference.

        Tree-named objects (Pad.1, Sketch.2) resolve through a Name= search.
        Topology uses the indexed form Face.N / Edge.N over the body's final
        shape, matching the indices listed by catia_list_faces and
        catia_list_edges. Topology references come from the selection's
        Reference property: CreateReferenceFromObject rejects HSO-resolved
        topology cells (field-verified E_INVALIDARG on V5R20).
        """
        sel = self.conn.hso
        topo = re.match(r"^(Face|Edge)\.(\d+)$", name)
        try:
            if topo:
                kind, idx = topo.group(1), int(topo.group(2))
                body = self.conn.get_active_part_body()
                if body.Shapes.Count == 0:
                    raise PreconditionRejected(
                        f"Cannot resolve '{name}': the active body has no "
                        "solid shape to enumerate topology from."
                    )
                # Search the body itself: only it resolves to the final
                # solid's topology (Shapes.Item(last) is the last feature's
                # own region).
                sel.Clear()
                sel.Add(body)
                search_topology(sel, kind)
                count = sel.Count
                if idx < 1 or idx > count:
                    raise ArgumentOutOfRange(
                        f"'{name}' is out of range: the final shape exposes "
                        f"{count} {kind.lower()}(s). Use catia_list_faces / "
                        "catia_list_edges to enumerate valid indices."
                    )
                return sel.Item(idx).Reference

            sel.Clear()
            sel.Search(f"Name={name},all")
            if sel.Count == 0:
                raise ArgumentRejected(
                    f"Element '{name}' not found by tree name. Use feature "
                    "or sketch names (e.g. 'Pad.1'), or the indexed topology "
                    "form Face.N / Edge.N from catia_list_faces / "
                    "catia_list_edges."
                )
            obj = sel.Item(1).Value
            return part.CreateReferenceFromObject(obj)
        finally:
            try:
                sel.Clear()
            except Exception:
                pass

    def _measure_distance(self, elem1_name: str, elem2_name: str) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        spa = self._spa_workbench()

        ref1 = self._resolve_reference(part, elem1_name)
        ref2 = self._resolve_reference(part, elem2_name)

        # Unit split in the SPA Measurable API (field-verified 2026-10-13 on
        # V5-6R2020 B30, zh): Volume/Area are MKS, GetCOG and
        # GetMinimumDistance come back in the document's length unit (mm).
        # GetMinimumDistance therefore needs NO conversion - multiplying by
        # 1000 here used to inflate every distance 1000x (a phi80 disc cannot
        # have two edges 2828 mm apart).
        measurable = spa.GetMeasurable(ref1)
        distance = measurable.GetMinimumDistance(ref2)

        if abs(distance) < 1e-9:
            # 0 is a legitimate answer for touching faces, and 0 is also what you
            # get when both names resolve to the same element - which happens as
            # soon as an Edge.N / Face.N index has been renumbered by a feature.
            # Reported 2026-10-23 as "parallel faces always read 0.0000": the two
            # parallel faces of a plain block measure 10.0000 mm here, so the
            # number was not the bug, the stale index was.
            return (
                f"'{elem1_name}' and '{elem2_name}' are 0.0000 mm apart: they touch "
                "or overlap, or both names resolved to the same element. If a gap "
                "was expected, the names are stale - Face.N / Edge.N are "
                "enumeration positions, renumbered by every feature that changes "
                "the topology. Re-list with catia_list_faces / catia_list_edges and "
                "retry. (Parallel non-adjacent faces do measure: 10.0000 mm on a "
                "10 mm block.)"
            )
        return f"Minimum distance between '{elem1_name}' and '{elem2_name}': {distance:.4f} mm"

    def _resolve_open_document(self, name: str) -> Any:
        """An open document by name - the assembly cannot steal this one.

        Activating a component's part inside an open product does not reliably
        change what ``ActiveDocument`` returns on every build, so a measurement
        aimed at "the part I just activated" silently measured the assembly
        (reported 2026-10-24). Matching is case-insensitive on the full name and
        on the stem, like catia_activate_document - but NO LONGER "first hit
        wins". This docstring used to open with "A name is unambiguous", and this
        server is what falsified it: creating a part under a name that is already
        open leaves two documents with the same ``Name`` (see
        ``CATIAConnection.resolve_document``), so the first hit answered with the
        other model's mass properties and echoed the name back - no error, no
        hint, a plausible wrong number (reported 2026-10-28, P1).

        A part that exists only as a component of an open product is NOT in
        ``Documents`` at all (measured on B30 2026-10-24: opening a product that
        references two parts leaves Documents holding just the product), which is
        why ``document='<part>.CATPart'`` used to answer "No open document
        matches" in exactly the case the argument was added for. The component's
        own file is located by path and opened, so the call works without the
        caller knowing this rule.
        """
        doc, matches = self.conn.resolve_document(name)
        if doc is not None:
            return doc
        if matches:
            # Two documents answer to this name. Choosing one is the defect, so
            # name both and let the caller pass a path - the saved copy carries
            # its full path as its Name, which resolves unambiguously.
            rows = self.conn.describe_matches(matches)
            # One formatter, in the connection, so this sentence and the plan
            # route's cannot drift apart (reported 2026-10-29, §5.2).
            listing = self.conn.format_matches(rows)
            raise CodedError(
                f"'{name}' matches {len(rows)} open documents: {listing}. This call "
                "did NOT pick one: the two models differ, and the name you passed "
                "reads the same either way. Pass the full path of the one you mean "
                "(that is what catia_list_documents prints), or close/rename the "
                "other copy first.",
                code="DOCUMENT_NAME_AMBIGUOUS",
                modified=False,
                next_actions=[
                    "Pass the full path from catia_list_documents instead of the "
                    "bare name - a saved document's Name IS its path, so the path "
                    "matches exactly one document and nothing was measured or "
                    "changed by this call",
                    "If both copies are unsaved (neither shows a path), give them "
                    "different part numbers with catia_new_part or close one: no "
                    "argument can tell them apart",
                ],
                data={"candidates": rows}, stage="validate",
            )
        opened = self._open_component_part(name)
        if opened is not None:
            return opened
        docs = self.conn.documents
        names = ", ".join(str(docs.Item(i).Name) for i in range(1, docs.Count + 1))
        raise CodedError(
            f"No open document matches '{name}', and no component of an open "
            f"assembly references a part by that name either. Open: "
            f"{names or 'none'}. Pass the full name from catia_list_documents, or "
            "open the part first with catia_open_document.",
            # A lookup in the Documents collection. COM_ERROR made "I typed the
            # name wrong" indistinguishable from "CATIA failed" (reported
            # 2026-10-28, §5.3).
            code="DOCUMENT_NOT_FOUND",
            modified=False,
            next_actions=[
                "Pass a name from catia_list_documents, or open the file first - "
                "no document was opened or changed by this call"
            ], stage="validate",
        )

    def _open_component_part(self, name: str) -> Any:
        """Open a part that is only reachable through an open assembly.

        Returns the opened document, or None when nothing matches. Matching is on
        the component name (``P05_CylinderCap.1``), its part number, and the file
        name of the part it references, so every handle a caller may hold works.
        """
        key = name.strip().casefold()
        for i in range(1, self.conn.documents.Count + 1):
            try:
                document = self.conn.documents.Item(i)
                product = self.conn.product_of(document)
            except Exception:  # noqa: BLE001 - not a Product
                continue
            try:
                children = product.Products
            except Exception:  # noqa: BLE001
                continue
            for index in range(1, children.Count + 1):
                try:
                    child = children.Item(index)
                    candidates = {str(child.Name).casefold(),
                                  str(child.PartNumber).casefold()}
                    part_doc = child.ReferenceProduct.Parent
                    candidates.add(str(part_doc.Name).casefold())
                    candidates.add(str(part_doc.Name).split(".")[0].casefold())
                except Exception:  # noqa: BLE001 - a dead link, not a match
                    continue
                if key not in candidates:
                    continue
                try:
                    path = str(part_doc.FullName)
                except Exception:  # noqa: BLE001
                    path = ""
                if not path or not os.path.isabs(path):
                    raise PreconditionRejected(
                        f"'{name}' is a component of '{document.Name}' but its part "
                        "has never been saved, so it cannot be opened as its own "
                        "document; save the part first (catia_save_document)."
                    )
                opened = self.conn.documents.Open(os.path.normpath(path))
                self.opened_for_measurement = str(opened.Name)
                return opened
        return None

    def _active_document_is(self, part: Any) -> bool:
        """Is this part's document the ACTIVE one? Then its active body is ours.

        The session's active body (``conn.get_active_part_body``) belongs to the
        active document, so it may only be used for a part whose document is
        active. Comparing names is enough and avoids activating anything - the same
        rule the tensor route follows.
        """
        try:
            active = self.conn.active_document
            document = part.Parent
            return str(getattr(active, "Name", "")) == str(getattr(document, "Name", ""))
        except Exception:  # noqa: BLE001 - a document being closed answers nothing
            return False

    @staticmethod
    def _body_hidden(part: Any, body: Any) -> bool | None:
        """``True`` when the body is hidden, ``False`` shown, ``None`` unreadable.

        ``Body.Visible`` / ``.Show`` / ``.IsVisible`` / ``.Hidden`` all raise
        ``Item.X`` on this build (measured on B30 2026-11-23), and a Part has no
        visibility member of its own either. The one reading that works is the one
        ``catia_set_visibility`` writes: select the node and ask
        ``VisProperties.GetShow()``, which answers ``(0, 1)`` hidden and
        ``(0, 0)`` shown. It is asked through the PART'S OWN selection, so naming a
        document that is not the active one does not move the active document -
        the same rule the inertia tensor route follows.
        """
        try:
            selection = part.Parent.Selection
        except Exception:  # noqa: BLE001 - a part left behind by a closed doc
            return None
        try:
            selection.Clear()
            selection.Add(body)
            state = selection.VisProperties.GetShow()
            return bool(state[1])
        except Exception:  # noqa: BLE001 - an unreadable state is not "shown"
            return None
        finally:
            try:
                selection.Clear()
            except Exception:  # noqa: BLE001
                pass

    def _part_inertia(self, part: Any, density: float | None,
                      label: str) -> str:
        """Volume / area / centroid of a specific Part, by name or object."""
        started = time.perf_counter()
        doc = part.Parent
        # WHICH BODY: the same one the no-argument route would measure. Until
        # 0.3.165 this route always took MainBody while the active route took the
        # session's active body, so naming the document and not naming it could
        # answer two different solids - and after catia_move_body the moved one is
        # the only one the caller cares about (2026-11-23 report, P1-N1, whose
        # step 6 only worked because the active route reads the active body).
        body = part.MainBody
        body_source = "main_body"
        if self._active_document_is(part):
            try:
                candidate = self.conn.get_active_part_body()
            except Exception:  # noqa: BLE001 - MainBody still answers
                candidate = None
            if candidate is not None:
                body, body_source = candidate, "active_body"
        if body.Shapes.Count == 0:
            raise PreconditionRejected(self._no_solid_reason(part, body, label))
        # Where the milliseconds of this route go, measured rather than inferred.
        # A 24000 mm3 box measured in 2 117.3 ms next to a 12-times smaller
        # 174.3 ms for another part is not explainable from `elapsed_ms` alone,
        # and the answer (a failed activation attempt) was only reachable from a
        # KNOWN bug described in another section of the same report (reported
        # 2026-10-28, §6.2).
        t_read = time.perf_counter()
        spa = doc.GetWorkbench("SPAWorkbench")
        measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
        payload: dict[str, Any] = {"document": label, "scope": body_source,
                                   "body": str(body.Name),
                                   "body_source": body_source}
        payload.update(self._measured_quantities(measurable))
        hidden = self._body_hidden(part, body)
        payload["body_visible"] = None if hidden is None else not hidden
        if hidden:
            payload["body_visible_note"] = (
                f"the body measured here ('{body.Name}') is HIDDEN. Hiding does not "
                "suppress: CATIA still counts it, and a part can hold a second, "
                "visible body with the same volume (catia_move_body leaves exactly "
                "that - the source hidden and the moved copy in a new body). "
                "catia_list_bodies reports visible_volume_mm3 and "
                "hidden_volume_mm3 separately.")
        measure_ms = round((time.perf_counter() - t_read) * 1000, 1)
        volume_mm3 = payload.get("volume_mm3")
        if density and volume_mm3 is not None:
            payload["mass_kg"] = round(density * volume_mm3 / 1e9, 6)
            payload["mass_g"] = round(density * volume_mm3 / 1e6, 3)
            payload["density_kg_m3"] = density
        # The tensor, WITHOUT borrowing the activation (2026-11-22 report,
        # P2-22). Until this release the route answered `tensor: null` with
        # `not_on_this_route`, and the documented way to get a matrix was to
        # call again with no `document` so that the part happened to be active -
        # which a caller checking nine parts in the background cannot arrange,
        # and which a part loaded in context cannot be made to do at all.
        #
        # The fix is not `borrow_focus` (the report's suggestion): the VBScript
        # takes the document as a parameter and asks THAT document for its SPA
        # workbench, so nothing is activated and ActiveDocument is the same
        # before and after. Measured on B30 2026-11-22 on a 40x40x40 block: the
        # matrix is identical to the active-document reading, and the focus did
        # not move.
        t_tensor = time.perf_counter()
        payload["tensor"] = None
        try:
            values = self._evaluate_floats(self._VBS_INERTIA_DOC,
                                           "catia_mcp_inertia_doc", [doc, body])
            payload.update(self._matrix_fields(values))
            # `tensor` was ALWAYS null on this route - a field named after the
            # answer that never held it, while the matrix sat under
            # `inertia_matrix_kg_m2`. A caller reading `tensor` had no way to
            # learn that (reported 2026-11-22, P2-22 quoted "tensor: null" as
            # the symptom). Both keys now carry the same matrix.
            payload["tensor"] = payload["inertia_matrix_kg_m2"]
            volume = payload.get("volume_mm3")
            mass = payload.get("mass_from_material_kg")
            if isinstance(volume, (int, float)) and volume > 0 \
                    and isinstance(mass, (int, float)):
                payload["density_implied_kg_m3"] = round(
                    float(mass) / (float(volume) * 1e-9), 3)
                if abs(payload["density_implied_kg_m3"] - 1000.0) <= 1.0:
                    payload["density_implied_note"] = (
                        "exactly 1000 kg/m3 - the density CATIA assumes when the "
                        "part has no material, so mass_from_material_kg and the "
                        "matrix are volume x 1000 here, not a material property. "
                        "Pass density=<kg/m3> for the mass you actually mean.")
            payload["tensor_route"] = (
                "read through THIS document's own SPA workbench, so no document "
                "was activated - ActiveDocument is the same before and after "
                "this call")
        except Exception as exc:  # noqa: BLE001 - the reading is reported
            payload["tensor_why"] = (
                "the inertia matrix could not be read from this document's own "
                f"SPA workbench: {str(exc).splitlines()[0][:120]}")
            payload["tensor_reason_code"] = "unreadable"
            payload["tensor_reason"] = (
                "volume / area / centre of gravity are complete; only the 3x3 "
                "matrix failed. Calling catia_get_inertia() with no 'document' "
                "measures whichever document CATIA has in front - this part is "
                "not it, so that route is not equivalent.")
        payload["note"] = (
            "measured on this document's own Part, independent of which document "
            "CATIA reports as active. The 3x3 matrix comes from this document's "
            "own SPA workbench, so asking for a document by name neither needs "
            "nor changes the active one.")
        tensor_ms = round((time.perf_counter() - t_tensor) * 1000, 1)
        # What this route cost, in the vocabulary the assembly route already uses,
        # so "174.3 ms here, 2 117.3 ms there, same tool" has an answer inside the
        # reply instead of in a bug report (reported 2026-10-28, §6.2).
        parts_ms = round((time.perf_counter() - started) * 1000, 1)
        # The residual, named. `parts_ms` is not "measure + tensor" - it also holds
        # fetching the main body, its shape count, the density arithmetic and
        # building this payload - and calling it a sum of two gave a caller who
        # added them a number 18-19 % short of the field beside it (reported
        # 2026-10-29, §6.1). Same failure as the four-key breakdown this release
        # fixed, one field over, so it gets the same treatment: a name for the
        # remainder, and a closure that holds to 0.1 ms.
        parts_other_ms, other_note = _cost_remainder(parts_ms, measure_ms,
                                                     tensor_ms)
        payload["parts_ms"] = parts_ms
        payload["measure_ms"] = measure_ms
        payload["tensor_ms"] = tensor_ms
        payload["parts_other_ms"] = parts_other_ms
        if other_note:
            payload["parts_other_note"] = other_note
        payload["overhead_note"] = _PART_COST_NOTE
        payload.update(self._mass_property_regime(
            part, route="inertia.part_document", payload=payload,
            elapsed_ms=parts_ms))
        return json.dumps(payload, indent=2)

    def _any_assembly_open(self) -> bool:
        """Is any Product document open? "Cannot tell" counts as yes.

        A part is only ever a component of an assembly that is OPEN, so a "no"
        here answers the nesting question without walking anything. A wrong "no"
        would hide a real cause, so the error paths return True and pay the old
        cost rather than assert something they could not read.
        """
        try:
            documents = self.conn.documents
            for index in range(1, documents.Count + 1):
                try:
                    if str(documents.Item(index).Type) == "ProductDocument":
                        return True
                except Exception:  # noqa: BLE001 - one unreadable doc is not "none"
                    continue
        except Exception:  # noqa: BLE001
            return True
        return False

    def _tensor_refusal(self, doc: Any, label: str) -> tuple[str, str]:
        """Why the tensor is missing, as a code AND a sentence that agree.

        One code could not say two different things. ``no_own_window`` asserted
        "this part is a component of an open assembly" about every part that
        could not be activated - including a part reached through
        ``document=`` that no assembly references at all, where the same reply's
        ``catia_list_documents`` output showed no ``component_of`` entry. The
        advice was wrong in the same way: it sent the caller to look for an
        assembly that does not hold the part (reported 2026-10-28, §6.3).

        So: ask the connection which assemblies reference this part (the reading
        the listing prints), and answer ``nested_in_assembly`` only when one does.
        Anything else is ``not_activated`` - CATIA kept another document in front,
        which ``catia_activate_document`` fixes.
        """
        why = getattr(self, "_tensor_why", None)
        try:
            doc_name = str(doc.Name)
        except Exception:  # noqa: BLE001 - the label is what the caller passed
            doc_name = str(label)
        users: list[str] = []
        # Only an open PRODUCT can make a part a component, so with no product
        # open the question is already answered and component_usage() - which
        # walks every open assembly - is not asked. It cost 3.1 s per call on a
        # 18-document session where all 18 were parts, paid to explain a tensor
        # that was never available in the first place (reported 2026-11-04).
        if self._any_assembly_open():
            try:
                users = list(self.conn.component_usage().get(doc_name) or [])
            except Exception:  # noqa: BLE001 - a refusal is not worth an exception
                users = []
        if users:
            holders = ", ".join(f"'{name}'" for name in users)
            return ("nested_in_assembly",
                    f"nested in an open assembly: CATIA computes the tensor only "
                    f"for the ACTIVE document, and {holders} uses this part as a "
                    "component, so Activate() leaves the assembly in front. Fix: "
                    f"catia_get_inertia(document='{label}') already reads its own "
                    "Part without needing the window - for the tensor itself, open "
                    "it as its own document (catia_open_document), activate it, then "
                    "call get_inertia without 'document'")
        if why == "unreadable":
            return ("unreadable",
                    "CATIA raised on the inertia query for this part's main body "
                    "(the message is in the plan's diagnostics): the part is in no "
                    "open assembly and CATIA did put it in front, so this is the "
                    "measurement itself. Check that the body holds a solid "
                    "(catia_measure_topology).")
        return ("not_activated",
                f"not activated: CATIA computes the tensor only for the ACTIVE "
                f"document, and activating '{doc_name}' did not leave it in front - "
                "it is in no open assembly, so this is a focus refusal, not a "
                "nested component. Fix: catia_activate_document('"
                f"{doc_name}') and retry, or double the route with "
                "catia_open_document if it was never opened as its own document.")

    def _measured_quantities(self, measurable: Any) -> dict[str, Any]:
        """`volume` / `area` / `center_of_gravity`, in one key table.

        Both part routes (`document=<part>` and "the active part") read the SAME
        measurable, and until 0.3.28 they published different subsets of it:
        `volume_cm3` / `area_cm2` / `mass_g` existed only on the active-part
        route, so `r["area_cm2"]` worked in one call shape and raised KeyError in
        the other - for the same document and the same numbers (reported
        2026-10-27). One reader, one set of keys, for both.

        A quantity that cannot be read is ``None`` with ``<name>_error`` beside
        it: never absent (a KeyError is not a diagnosis) and never a sentence
        where a number belongs (``"unavailable: …"`` in a float field broke the
        caller that tried to compare it).
        """
        fields: dict[str, Any] = {}
        volume_mm3 = None
        try:
            volume_mm3 = measurable.Volume * _M3_TO_MM3
        except Exception as exc:  # noqa: BLE001 - reported as a field
            fields["volume_error"] = str(exc).splitlines()[0][:90]
        fields["volume_mm3"] = None if volume_mm3 is None else round(volume_mm3, 4)
        fields["volume_cm3"] = (None if volume_mm3 is None
                                else round(volume_mm3 / 1000.0, 4))
        area_mm2 = None
        try:
            area_mm2 = measurable.Area * _M2_TO_MM2
        except Exception as exc:  # noqa: BLE001
            fields["area_error"] = str(exc).splitlines()[0][:90]
        fields["area_mm2"] = None if area_mm2 is None else round(area_mm2, 4)
        fields["area_cm2"] = None if area_mm2 is None else round(area_mm2 / 100.0, 4)
        try:
            cog = self._read_measurable_array(measurable, "GetCOG", 3)
            fields["center_of_gravity_mm"] = {k: round(v, 4)
                                              for k, v in zip("xyz", cog)}
        except Exception as exc:  # noqa: BLE001
            fields["center_of_gravity_mm"] = None
            fields["center_of_gravity_error"] = str(exc).splitlines()[0][:90]
        thickness = _uniform_thickness(volume_mm3, area_mm2)
        if thickness is not None:
            fields["uniform_thickness_mm"] = thickness
        return fields

    def _tensor_for(self, part: Any) -> dict[str, Any] | None:
        """Inertia tensor of a specific part, by borrowing the activation.

        Returns None when the part cannot be made active (a component with no
        window of its own), which is the one case where the caller still has to
        open the document first. ``self._tensor_why`` records WHICH case it was -
        ``activation_refused`` or ``unreadable`` - because the caller has to say
        something more useful than "no tensor" and the two need different advice
        (see ``_tensor_refusal``).

        The restore keeps the previous document as an OBJECT, not as a name. It
        used to search ``Documents`` for the old name and activate the first hit,
        so with two documents sharing a name - which this server itself creates,
        see ``CATIAConnection.resolve_document`` - measuring the SAVED copy left
        the UNSAVED copy in front, or the other way round (measured on B30
        2026-10-28: active went from the unsaved ``v36_dup.CATPart`` to the saved
        one after a named ``catia_get_inertia``). A measurement that silently
        changes which document is in front also changes what the NEXT no-argument
        call measures - which is how a wrong number appears two calls later.
        """
        doc = part.Parent
        self._tensor_why = None
        previous = None
        try:
            previous = self.conn.active_document
        except Exception:  # noqa: BLE001 - nothing was in front
            previous = None
        try:
            doc.Activate()
            # Identity, not name: two documents can share a name, and then a name
            # comparison says "activated" about whichever one CATIA left in front.
            active = self.conn.app.ActiveDocument
            same = None
            try:
                same = bool(active == doc)
            except Exception:  # noqa: BLE001 - not comparable on this build
                same = None
            if same is None:
                same = str(active.Name) == str(doc.Name)
            if not same:
                self._tensor_why = "activation_refused"
                return None
            body = part.MainBody
            if body.Shapes.Count == 0:
                self._tensor_why = "unreadable"
                return None
            vals = self._evaluate_floats(self._VBS_INERTIA, "catia_mcp_inertia", [body])
            return self._matrix_fields(vals)
        except Exception:  # noqa: BLE001 - the caller reports what is missing
            self._tensor_why = "unreadable"
            return None
        finally:
            if previous is not None:
                try:
                    previous.Activate()
                except Exception:  # noqa: BLE001 - best effort, as before
                    pass

    @staticmethod
    def _no_solid_reason(part: Any, body: Any, label: str) -> str:
        """Say why a part has no solid, without calling an empty part 'surface-only'.

        A brand-new part and a part made of GSD surfaces both have an empty main
        body, and they need different advice: the first one has nothing to measure
        at all, the second one is one close_surface away from a solid. Reported
        2026-10-24: a completely empty part was told it was "surface-only".
        """
        try:
            surfaces = sum(
                part.HybridBodies.Item(i).HybridShapes.Count
                for i in range(1, part.HybridBodies.Count + 1))
        except Exception:  # noqa: BLE001
            surfaces = -1
        if surfaces == 0:
            return (
                f"'{label}' is empty: '{getattr(body, 'Name', 'the main body')}' holds "
                "no solid and there is no surface geometry either, so volume / area / "
                "centroid are undefined. Build something first (catia_pad / "
                "catia_gsd_*)."
            )
        counted = ("no surface geometry either" if surfaces < 0
                   else f"{surfaces} surface element(s) and no solid")
        # The solids may be somewhere else in the same part, which is what
        # 2026-11-15 report C4 hit after catia_activate_document reset the active
        # body: the refusal advised closing surfaces that were already closed,
        # while the answer was "the solid is in another body".
        hint = ""
        others = []
        try:
            for index in range(1, int(part.Bodies.Count) + 1):
                candidate = part.Bodies.Item(index)
                if str(candidate.Name) == str(getattr(body, "Name", "")):
                    continue
                if int(candidate.Shapes.Count):
                    others.append(str(candidate.Name))
        except Exception:  # noqa: BLE001 - a hint, not the measurement
            others = []
        if others:
            hint = (" This part DOES hold solid(s), in "
                    + ", ".join(f"'{name}'" for name in others[:5])
                    + " - measure one with body='<name>' on catia_get_bounding_box, "
                      "or make it active with catia_set_active_body before calling "
                      "catia_get_inertia (which follows the ACTIVE body).")
        return (
            f"'{label}' has no solid in '{getattr(body, 'Name', 'the main body')}' "
            f"({counted}), so volume / area / centroid are undefined. Close the "
            "surfaces into a solid first (catia_gsd_close_surface) or measure the "
            "surfaces another way." + hint
        )

    def _get_inertia(self, density: float | None = None,
                     document: str | None = None,
                     scope: str | None = None,
                     position_unit: Any = None) -> str:
        # The schema restricts scope to the two words the reply itself uses;
        # this repeats it because a caller reaching the tool through a path that
        # skips validation should get the reason, not a silently ignored
        # argument. 'active_body' and 'main_body' name the same thing - which one
        # comes back depends on the call shape, not on the request.
        if scope is not None and scope not in ("main_body", "active_body"):
            raise ArgumentRejected(
                f"scope={scope!r} is not available for mass properties: they are "
                "defined for the whole solid, so the only values are 'main_body' "
                "and 'active_body' (both mean the same thing; the reply echoes "
                "whichever this call used). Nothing was measured.")
        self.conn.ensure_connected()
        # The assembly route has published elapsed_ms since 0.3.26; the two PART
        # routes did not, so the field's presence depended on which document
        # happened to be active - an asymmetry a caller budgeting a timeout runs
        # straight into (reported 2026-10-27).
        started = time.perf_counter()
        if document:
            self.opened_for_measurement = None
            doc = self._resolve_open_document(document)
            if self._is_product_document(doc):
                # A Product has no Part, but its mass properties are exactly what
                # the no-argument route returns when the assembly is active - and
                # naming it is the only unambiguous way to ask (a second client can
                # change ActiveDocument between two calls). Reaching for `.Part`
                # here produced "Active document 'X' exposes no 'Part'" about a
                # document the caller had just NAMED (reported 2026-10-27).
                return self._assembly_inertia(density, doc, position_unit)
            try:
                part = self.conn.part_of(doc)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"'{doc.Name}' is neither a Part nor a Product document ({exc})."
                ) from exc
            reply = self._stamp_elapsed(
                self._part_inertia(part, density, str(doc.Name)), started)
            if self.opened_for_measurement:
                payload = json.loads(reply)
                payload["opened"] = (
                    f"'{self.opened_for_measurement}' existed only as a component of "
                    "an open assembly, so it was opened as its own document to be "
                    "measured; it stays open (close it with catia_close_document)."
                )
                return json.dumps(payload, indent=2)
            return reply
        if self._document_kind() == "assembly":
            return self._assembly_inertia(density, position_unit=position_unit)
        spa = self._spa_workbench()
        part = self.conn.get_active_part()
        body = self.conn.get_active_part_body()
        # A part made only of surfaces has volume/area/centroid = undefined, and
        # SPA answers with placeholder strings that a caller then tries to use.
        # Say it here: run_plan records this as inertia_error and carries on.
        try:
            if body.Shapes.Count == 0:
                raise PreconditionRejected(self._no_solid_reason(part, body, part.Name))
        except RuntimeError:
            raise
        except Exception:  # noqa: BLE001 - Shapes is readable on every part
            pass
        ref = part.CreateReferenceFromObject(body)

        measurable = spa.GetMeasurable(ref)

        # WHICH BODY this number belongs to. Measured on B30 2026-11-15: the same
        # part gave 2 000 mm3 with 'SideView' in work and 24 000 mm3 with
        # 零件几何体 in work, and the reply said just "volume_mm3" both times - so
        # a plan with two bodies recorded one body's volume and looked like the
        # part's (2026-11-15 report, C6).
        result: dict[str, Any] = {"scope": "active_body", "body": str(body.Name),
                                  "body_source": "active_body"}
        # IS THE BODY IT MEASURED EVEN ON SCREEN? A hidden body still holds its
        # volume, and catia_move_body leaves the source hidden while putting the
        # moved solid in a new body - so "6000 mm3 at x=10" after a +50 mm move was
        # a true reading of the wrong body (2026-11-23 report, P1-N1).
        hidden = self._body_hidden(part, body)
        result["body_visible"] = None if hidden is None else not hidden
        if hidden:
            result["body_visible_note"] = (
                f"the body measured here ('{body.Name}') is HIDDEN - it is still in "
                "the part and still counted, but it is not what is on screen. If "
                "you just moved a solid, catia_move_body puts the moved copy in a "
                "NEW body and switches to it; this reading is of the source. "
                "catia_list_bodies shows both, with visible/hidden volumes.")
        # Same reader as the `document=` route: one key table for the same
        # reading (reported 2026-10-27 - `area_cm2` existed on this route only).
        t_read = time.perf_counter()
        result.update(self._measured_quantities(measurable))
        measure_ms = round((time.perf_counter() - t_read) * 1000, 1)
        volume_mm3 = result.get("volume_mm3")

        if density and volume_mm3 is not None:
            result["mass_kg"] = round(density * volume_mm3 / 1e9, 6)
            result["mass_g"] = round(density * volume_mm3 / 1e6, 3)
            result["density_kg_m3"] = density

        t_tensor = time.perf_counter()
        try:
            # Inertia data lives on the SPAWorkbench Inertia object, not on
            # Measurable (Measurable.GetInertia does not exist in V5).
            vals = self._evaluate_floats(self._VBS_INERTIA, "catia_mcp_inertia", [body])
            result.update(self._matrix_fields(vals))
            if "mass_kg" in result:
                result["mass_note"] = _MASS_NOTE
        except Exception as e:
            result["inertia_matrix_kg_m2"] = f"unavailable: {e}"
        tensor_ms = round((time.perf_counter() - t_tensor) * 1000, 1)

        # The same buckets the `document=` route publishes, measured from this
        # call's own start so `parts_ms + overhead_ms = elapsed_ms` holds here too
        # (reported 2026-10-28, §6.2: the ACTIVE part route was the one with
        # elapsed_ms and nothing else), including the residual that makes
        # `measure_ms + tensor_ms + parts_other_ms = parts_ms` close (reported
        # 2026-10-29, §6.1).
        parts_ms = round((time.perf_counter() - started) * 1000, 1)
        result["parts_ms"] = parts_ms
        result["measure_ms"] = measure_ms
        result["tensor_ms"] = tensor_ms
        result["parts_other_ms"], other_note = _cost_remainder(
            parts_ms, measure_ms, tensor_ms)
        if other_note:
            result["parts_other_note"] = other_note
        result["overhead_note"] = _PART_COST_NOTE
        result.update(self._mass_property_regime(
            part, route="inertia.part_active", payload=result,
            elapsed_ms=parts_ms))
        return self._stamp_elapsed(json.dumps(result, indent=2), started)

    @staticmethod
    def _matrix_fields(vals: list[float]) -> dict[str, Any]:
        """The tensor fields, from the 10 numbers the VBS macro returns."""
        inertia = vals[1:10]
        # Inertia spans 1e-9 .. 1e2 kg.m2, so a fixed number of DECIMALS is wrong
        # by construction: rounding to 4 places turned a 72 cm3 plate's three
        # principal moments (Ixx 2.1e-5, Izz 5.6e-5) into 0.0 / 0.0001 and a
        # 73 cm3 loft's into all zeros - a number a caller then compares against
        # CAD and reads as "0 % error" (reported 2026-10-24). Six significant
        # digits survive the whole range.
        matrix = [
            [_sig(inertia[0]), _sig(inertia[1]), _sig(inertia[2])],
            [_sig(inertia[3]), _sig(inertia[4]), _sig(inertia[5])],
            [_sig(inertia[6]), _sig(inertia[7]), _sig(inertia[8])],
        ]
        # Products of inertia come back as floating-point dust on a symmetric part
        # (-4.28e-50 was reported). Six significant digits keeps it, and a caller
        # then has to decide whether 1e-50 is an error. Anything below 1e-12 of
        # the largest principal moment is zero for every purpose this is used for.
        scale = max((abs(matrix[i][i]) for i in range(3)), default=0.0)
        if scale > 0:
            floor = 1e-12 * scale
            matrix = [[0.0 if abs(value) < floor else value for value in row]
                      for row in matrix]
        return {
            "mass_from_material_kg": round(vals[0], 6),
            # WHICH WAY THE BODY IS LONG (2026-12-12). The nail-clipper file was
            # revolved about the sketch's vertical on zx, which is +X, while its
            # bore was drawn along local Y: same volume, same area, same (0,0,0)
            # centre of gravity, a rotation-only assembly check that passes, and a
            # disc lying crosswise in the clipper. The tensor knows: two principal
            # moments equal means a solid of revolution, and the odd one is the
            # axis. Published with the spread so "0.276 % apart" is a number the
            # caller judges, not a verdict this tool hides.
            "principal_moments_kg_m2": _principal_moments(matrix),
            "axis_of_revolution": tensor.axis_of_revolution(matrix),
            "axis_of_revolution_note": (
                "the axis this body would spin about without wobbling, in the "
                "document's own axes, read off the measured tensor: when two "
                "principal moments agree, the third eigenvector is that axis. "
                "null is an answer, not a failure - a cube's three moments agree "
                "and a plate's do not pair up, and 'axis_of_revolution_note' says "
                "which. This is the one field that says a revolved part was turned "
                "the wrong way while its volume, area and centre of gravity all "
                "still matched: a Ø8 x 5 ring reported its axis as X on 2026-12-12 "
                "when the drawing's bore was Y"),
            # WHAT THAT MASS IS MADE OF (2026-12-11 report, P2-4). CATIA answers
            # `Inertia.` even for a part that carries no material, using its own
            # default density of 1000 kg/m3 - so a 380.95 mm3 solid came back as
            # 0.000381 kg, which is volume x 1000 and not a property of any
            # material. The implied density is published so that default is
            # visible as the round number it is, instead of looking measured.
            "mass_from_material_note": (
                "CATIA's own mass from the part's material. When NO material is "
                "applied it still answers, using a default density of 1000 kg/m3: "
                "a mass of exactly volume x 1000 is that default, not a measured "
                "material. Read density_implied_kg_m3 before quoting a mass."),
            "inertia_matrix_kg_m2": matrix,
            "inertia_matrix_unit": "kg*m^2",
            "inertia_matrix_about": (
                "component axes through the centre of gravity, in the document's "
                "own axis system (CATIA Inertia.GetInertiaMatrix); the diagonal is "
                "Ixx/Iyy/Izz, the off-diagonals are the products of inertia"
            ),
        }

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
            raw = read_measurable_points(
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

    def _assembly_inertia(self, density: float | None = None,
                          doc: Any | None = None,
                          position_unit: Any = None) -> str:
        """Volume, area and centre of gravity of an assembly, per component.

        Each component's own volume / area / COG are read from its part
        document and moved into world space by its placement; the totals are the
        volume-weighted sums. That is the number a placement script has to hit,
        and on a Product document it used to be unavailable (get_inertia
        required a Part).

        A SUB-ASSEMBLY is not a Part, and until 0.3.28 a component that was one
        was dropped with "part not loaded" while the totals kept the assembly's
        name - a two-level assembly holding 60 000 + 60 000 mm3 reported 60 000
        and a COG at the wrong end, with nothing in the reply saying so
        (reported 2026-10-27). It is aggregated now: the recursion composes the
        two placements, then every leaf is added up as if it had been placed
        directly. The totals also carry `complete` / `instances` /
        `incomplete_because`, the same vocabulary the bounding box uses, so a
        partial sum cannot be read as a total.

        ``doc`` names the assembly to measure; without it the active document is
        used (the older behaviour, and the only one before 0.3.27).
        """
        started = time.perf_counter()
        doc = doc if doc is not None else self.conn.active_document
        # Millimetres per Position unit - the same rule as the box route, from
        # the same table, so the two aggregators cannot disagree on one assembly.
        pose_scale = units.factor_for(position_unit)
        leaves: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        part_cache: dict[Any, Any] = {}
        # Same three buckets the bounding box publishes, accumulated during the
        # walk: reading the component tree (poses included), reading each part's
        # mass properties, and everything else. The box route has had a full cost
        # account since 0.3.34, so the two aggregators on ONE assembly could not be
        # compared - "4.2 s" with no breakdown, next to a box call that says where
        # every millisecond went (reported 2026-10-28, §5.6).
        cost = {"components_doc": 0.0, "part_props": 0.0}
        # Per PART (not per instance): what its mass properties cost and which
        # regime that reading came from. `leaves` answers "where is this instance";
        # this answers "which part is expensive", which is the question 28 parts
        # repeated 70 times cannot answer.
        parts_detail: dict[Any, dict[str, Any]] = {}
        self._poses_route = None
        self._inertia_collect(doc, [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0],
                                    [0.0, 0.0, 1.0]], [0.0, 0.0, 0.0],
                              1, "", leaves, skipped, part_cache, cost,
                              parts_detail, pose_scale)
        poses_route = self._poses_route
        t_walk = time.perf_counter()
        total = sum(entry["volume_mm3"] for entry in leaves)
        total_area = sum(entry["area_mm2"] for entry in leaves)
        acc = [0.0, 0.0, 0.0]
        for entry in leaves:
            cog = entry["center_of_gravity_mm"]
            for i, axis in enumerate("xyz"):
                acc[i] += entry["volume_mm3"] * cog[axis]
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        parts_ms = round(cost["part_props"] * 1000, 1)
        components_doc = round(cost["components_doc"] * 1000, 1)
        computed = round((t_walk - started) * 1000, 1)
        walk_other = round(max(computed - components_doc - parts_ms, 0.0), 1)
        overhead_ms = round(max(elapsed - parts_ms, 0.0), 1)
        report_ms = round(max(overhead_ms - components_doc - walk_other, 0.0), 1)
        cost_fields: dict[str, Any] = {
            "parts_ms": parts_ms,
            "overhead_ms": overhead_ms,
            "overhead_breakdown": {
                "components_doc_ms": components_doc,
                "walk_other_ms": walk_other,
                "report_ms": report_ms,
            },
            "overhead_note": (
                "the same three buckets catia_get_bounding_box publishes, so the "
                "two aggregators can be compared on one assembly: "
                "components_doc_ms is reading the component tree (placements "
                "included), walk_other_ms is transforming each leaf and aggregating, "
                "report_ms is what is left. parts_ms is the parts' own mass "
                "properties, cached per part, so multiple instances of one part "
                "count once. walk_other_ms is small HERE by nature, not by "
                "optimisation: this route moves one centroid per instance, while "
                "the same assembly's bounding box moves every part's whole vertex "
                "cloud into world coordinates - 9.4 ms against 463-486 ms for one "
                "70-instance assembly on B30 on 2026-10-28. Read the "
                "two blocks' walk_other_ms as different jobs, not as one job done "
                "faster"),
        }
        if poses_route:
            cost_fields["poses_route"] = poses_route
            cost_fields["poses_route_note"] = _pose_note(poses_route)
        # Which regime this call ran in, and which part is expensive: the box
        # route has answered both since 0.3.34 / 0.3.36 and this one answered
        # neither, so "is this inertia number cold or warm" had no answer on the
        # route that reads every part's mass properties - the exact question
        # after_cold exists for (reported 2026-10-29, §5.1).
        inertia_parts = list(parts_detail.values())
        session_first = sum(1 for entry in inertia_parts
                            if entry.get("first_measure"))
        cold_reasons: dict[str, int] = {}
        for entry in inertia_parts:
            if entry.get("first_measure"):
                reason = entry.get("cold_reason") or MASS_PROPERTIES
                cold_reasons[reason] = cold_reasons.get(reason, 0) + 1
        cost_fields["parts_total"] = len(inertia_parts)
        cost_fields["parts"] = inertia_parts
        try:
            doc_name = str(doc.Name)
        except Exception:  # noqa: BLE001 - the numbers are the point
            doc_name = None
        depth_max = max((entry["depth"] for entry in leaves), default=1)
        instances = {"total": len(leaves) + len(skipped),
                     "measured": len(leaves), "skipped": len(skipped)}

        if total <= 0:
            # Same shape as the bounding-box path, because a script that measures
            # volume first used to be stopped dead here while the box call happily
            # returned "which component, and why" (reported 2026-10-24: the tool
            # that needed the diagnosis most was the one that threw it away).
            #
            # "No component at all" is not "every component failed", and the two
            # must not be told apart by counting entries: the box route said
            # `instances.total: 1` with a placeholder in `skipped`, this one said
            # 0, for the same document in the same second (reported 2026-10-28,
            # §3.3). Both now say 0 instances, 0 skipped, and the reason in
            # `empty_assembly` + `incomplete_because`.
            empty_product = not leaves and not skipped
            return json.dumps({
                "volume_mm3": None,
                "volume_cm3": None,
                "area_mm2": None,
                "area_cm2": None,
                "center_of_gravity_mm": None,
                "components": [],
                "complete": False,
                "empty_assembly": empty_product,
                "instances": ({"total": 0, "measured": 0, "skipped": 0}
                              if empty_product else instances),
                "assembly_depth_max": depth_max,
                "elapsed_ms": elapsed,
                **cost_fields,
                **_BOOKS.describe(
                    book=BOOK_MASS,
                    route="inertia.empty",
                    measured=False,
                    parts_total=0,
                    session_first=0,
                    doc_key=doc_name or "",
                    empty_reason=(
                        "'parts_total' is 0 because this product holds no "
                        "component, so no part's regime is being reported"),
                ),
                **({"document": doc_name} if doc_name else {}),
                "skipped": [] if empty_product else skipped,
                "incomplete_because": (
                    f"'{doc_name or 'the active document'}' holds no component, so "
                    "there is no total - 'complete: false' here means 'nothing was "
                    "asked for', not 'the measurement failed', and 'skipped' is "
                    "empty because no component was skipped"
                    if empty_product else
                    "no component could be measured, so there is no total - not "
                    "even a partial one. A component without a solid "
                    "(surface-only, or an empty part) has no volume to add; each "
                    "reason is in 'skipped'."),
                "note": ("nothing was measured, so every total is null rather than "
                         "0 - a 0 here would read as 'this assembly weighs "
                         "nothing'."),
            }, indent=2)

        payload: dict[str, Any] = {
            "volume_mm3": round(total, 4),
            "volume_cm3": round(total / 1000.0, 4),
            "area_mm2": round(total_area, 4),
            "area_cm2": round(total_area / 100.0, 4),
            "center_of_gravity_mm": {k: round(acc[i] / total, 4)
                                     for i, k in enumerate("xyz")},
            "complete": not skipped,
            "instances": instances,
            "assembly_depth_max": depth_max,
            "elapsed_ms": elapsed,
            # Cost model before the 70-entry component list, for the reason
            # `_cost_first` exists: a truncated reply used to lose exactly the
            # fields that say which regime produced the number (reported
            # 2026-10-27). Same order here, since this route now carries them.
            **cost_fields,
            **_BOOKS.describe(
                book=BOOK_MASS,
                route="inertia.assembly",
                measured=True,
                parts_total=len(inertia_parts),
                session_first=session_first,
                cold_reasons=cold_reasons,
                doc_key=doc_name or "",
                elapsed_ms=elapsed,
                # What this call measured: the whole assembly, always - this route
                # has no `component=` narrowing - so the scope only has to record
                # how many instances it walked, which is what makes two calls of
                # different assemblies (or of the same one before and after an
                # insert) non-comparable rather than a delta.
                scope=("", instances["total"]),
            ),
            "components": leaves,
            # WHICH UNIT THE PLACEMENTS WERE READ IN (2026-12-12 report). CATIA's
            # Position is in the session's length unit and the option cannot be
            # read on this build (`SettingControllers.Count` answers 84 but
            # `Item(i)` raises for every index, measured 2026-12-12), so the caller
            # states it and this field says which statement produced the numbers.
            "position_unit_used": units.label_for(position_unit),
            **_placement_scale_check(leaves),
            "note": ("volume-weighted aggregation of the components' own volumes "
                     "and centres of gravity, moved into world space by each "
                     "component's placement. Surface area is summed (it is "
                     "additive for disjoint solids). A sub-assembly is expanded: "
                     "its leaves are reported with their path ('ASM/PART.1') and "
                     "its placement composed with theirs, so 'components' sums to "
                     "the totals. The inertia matrix is not aggregated (it would "
                     "need each part's tensor rotated by its placement)"),
        }
        if doc_name:
            payload["document"] = doc_name
        if density:
            payload["mass_kg"] = round(density * total / 1e9, 6)
            payload["mass_g"] = round(density * total / 1e6, 3)
            payload["density_kg_m3"] = density
        if skipped:
            payload["skipped"] = skipped
            payload["incomplete_because"] = (
                f"{len(skipped)} of {instances['total']} component(s) could not be "
                "measured, so volume_mm3, area_mm2 and center_of_gravity_mm are the "
                "sum of the ones that WERE measured - a PARTIAL result, not this "
                "assembly's total. What to try: read each reason in 'skipped' (a "
                "sub-assembly that could not be expanded says so), measure that "
                "component on its own with catia_get_inertia(document=...), and add "
                "it in yourself.")
        return json.dumps(payload, indent=2)

    _INERTIA_MAX_DEPTH = 8

    def _inertia_collect(self, doc: Any, matrix: list[list[float]],
                         translation: list[float], depth: int, prefix: str,
                         leaves: list[dict[str, Any]],
                         skipped: list[dict[str, Any]],
                         part_cache: dict[Any, Any],
                         cost: dict[str, float] | None = None,
                         parts_detail: dict[Any, dict[str, Any]] | None = None,
                         pose_scale: float = 1.0
                         ) -> None:
        """Flatten an assembly into world-space leaves, recursing into sub-assemblies.

        ``matrix``/``translation`` are the accumulated placement of the assembly
        being walked, so a leaf two levels down is placed by the composition of
        both, which is what makes a nested assembly's COG land where its parent
        put it.

        ``cost`` accumulates where the time went, so this route can publish the
        same three buckets as the box route.
        """
        read_started = time.perf_counter()
        rows = self._components_doc(doc)
        if cost is not None:
            cost["components_doc"] += time.perf_counter() - read_started
        if not rows and depth > 1:
            skipped.append({"component": f"<sub-assembly {prefix}>", "kind":
                            "sub_assembly", "path": prefix, "depth": depth,
                            "error": "the sub-assembly holds no components, so it "
                                     "contributes nothing to the totals"})
            return
        for row in rows:
            label = row["part_number"] or row["name"] or f"#{row['index']}"
            name = row["name"] or label
            path = f"{prefix}/{name}" if prefix else name
            if row["matrix"] is None or row["translation"] is None:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])
                                         or "its placement could not be read"})
                continue
            world_matrix = self._mat_mul(matrix, row["matrix"])
            # `pose_scale` converts THIS row's translation into millimetres and
            # nothing else: the inherited `translation` was scaled when it was
            # read, so applying the factor at every level would compound it. It is
            # not a preference - CATIA's Position is in the session's length unit,
            # and on the 2026-12-12 report's machine that unit was metres, which is
            # exactly why every one of its numbers is O/1000.
            world_t = [sum(matrix[i][k] * row["translation"][k] for k in range(3))
                       * pose_scale + translation[i] for i in range(3)]
            if row.get("kind") == "sub_assembly":
                nested = row.get("nested_doc")
                if nested is None:
                    skipped.append({"component": label, "path": path,
                                    "depth": depth, "kind": "sub_assembly",
                                    "error": "sub-assembly, but its document could "
                                             "not be read, so its components are not "
                                             "in these totals"})
                    continue
                if depth >= self._INERTIA_MAX_DEPTH:
                    skipped.append({"component": label, "path": path,
                                    "depth": depth, "kind": "sub_assembly",
                                    "error": f"nested deeper than "
                                             f"{self._INERTIA_MAX_DEPTH} levels, so "
                                             "this branch was not expanded"})
                    continue
                self._inertia_collect(nested, world_matrix, world_t, depth + 1,
                                      path, leaves, skipped, part_cache, cost,
                                      parts_detail, pose_scale)
                continue
            if row["part"] is None:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": row.get("kind", "unknown"),
                                "error": "; ".join(row["problems"])})
                continue
            props_started = time.perf_counter()
            props = self._part_mass_properties(row["part"], part_cache)
            props_ms = round((time.perf_counter() - props_started) * 1000, 1)
            if cost is not None:
                cost["part_props"] += time.perf_counter() - props_started
            if "error" in props:
                skipped.append({"component": label, "path": path, "depth": depth,
                                "kind": "part", "error": props["error"]})
                continue
            if parts_detail is not None:
                self._note_inertia_part(row["part"], label, props, props_ms,
                                        parts_detail)
            world = self._to_world(world_matrix, world_t, props["cog"])
            leaves.append({
                "component": label,
                "name": name,
                "path": path,
                "depth": depth,
                "volume_mm3": round(props["volume"], 4),
                "area_mm2": round(props["area"], 4),
                "center_of_gravity_mm": {k: round(v, 4)
                                         for k, v in zip("xyz", world)},
                # THE PLACEMENT THIS INSTANCE WAS MOVED BY, in mm. Published so a
                # caller can check the composition itself instead of trusting the
                # COG: `center_of_gravity_mm - this` is the rotated local offset,
                # and its length cannot exceed the part's own half-diagonal
                # (2026-12-12 report, §4.5 asked for exactly this check).
                "placement_mm": {k: round(v, 4) for k, v in zip("xyz", world_t)},
            })

    def _mass_property_regime(self, part: Any, *, route: str,
                              payload: dict[str, Any],
                              elapsed_ms: float) -> dict[str, Any]:
        """The regime fields for a ONE-part mass-properties call.

        The two part routes (`document='X'` and the active part) published
        `elapsed_ms`, `parts_ms`, `measure_ms` and `tensor_ms` and NOT ONE word
        about which regime produced them, so a caller holding 174 ms from one
        session and 2 117 ms from another had nothing to tell them apart - while
        the same tool's assembly route had answered that question since 0.3.38.
        Same route through the same book now, so the answer cannot depend on
        which argument shape reached the part.

        The two routes share `BOOK_MASS` with the assembly route's per-part
        reader: measuring this part's volume inside an assembly and outside one
        is the same job, and a second book would report "first time" twice.
        """
        identity = self._part_identity(part)
        first = _BOOKS.is_new(BOOK_MASS, identity)
        if first:
            _BOOKS.note(BOOK_MASS, identity, MASS_PROPERTIES)
        _BOOKS.record_time(BOOK_MASS, identity, elapsed_ms, first)
        payload["first_measure"] = first
        payload["cold_reason"] = (
            _BOOKS.reason_of(BOOK_MASS, identity) or MASS_PROPERTIES)
        payload.update(_BOOKS.time_of(BOOK_MASS, identity))
        return _BOOKS.describe(
            book=BOOK_MASS,
            route=route,
            measured=True,
            parts_total=1,
            session_first=1 if first else 0,
            cold_reasons={MASS_PROPERTIES: 1} if first else {},
            doc_key=_document_key(getattr(part, "Parent", None)),
            elapsed_ms=elapsed_ms,
            scope=("", 1),
        )

    def _note_inertia_part(self, part: Any, label: str, props: dict[str, Any],
                           props_ms: float,
                           parts_detail: dict[Any, dict[str, Any]]) -> None:
        """Record one part's mass-properties cost, and its two regimes.

        A book of its own (``BOOK_MASS``), not the box route's: the first reading
        in the session is the first mass-properties reading even if that part's
        BOX was measured long ago, because these are different jobs and they do
        not warm up together. Mixing them would report a cold/warm ratio across
        two different jobs, which is how the 21x-26x mesh-export ratios ended up
        looking like a property of CATIA (reported 2026-10-29, §5.2).
        """
        try:
            key = self._part_identity(part)
        except Exception:  # noqa: BLE001 - an unidentifiable part is still measured
            return
        entry = parts_detail.get(key)
        if entry is None:
            first = _BOOKS.is_new(BOOK_MASS, key)
            if first:
                _BOOKS.note(BOOK_MASS, key, MASS_PROPERTIES)
            _BOOKS.record_time(BOOK_MASS, key, props_ms, first)
            entry = {
                "part": label,
                "instances": 0,
                "volume_mm3": round(props["volume"], 4),
                "area_mm2": round(props["area"], 4),
                "elapsed_ms": props_ms,
                "first_measure": first,
                # Which job this part's first reading paid for. Same field name
                # as the box route's, because the question a caller asks is the
                # same one ("why was this part slow once?") and the answer has to
                # be readable without knowing which tool answered.
                "cold_reason": (_BOOKS.reason_of(BOOK_MASS, key)
                                or MASS_PROPERTIES),
            }
            entry.update(_BOOKS.time_of(BOOK_MASS, key))
            if "cold_warm_ratio" in entry:
                entry["cold_warm_note"] = _COLD_RATIO_NOTE
            parts_detail[key] = entry
        else:
            # A cached part costs nothing here, and saying 0.0 ms would read as
            # "this part got free"; the number stays the one from its first read
            # in THIS call and the instance count says why it is not paid again.
            pass
        entry["instances"] = entry.get("instances", 0) + 1

    def _part_mass_properties(self, part: Any,
                              cache: dict[Any, Any] | None = None
                              ) -> dict[str, Any]:
        """Volume, area and local COG of one part, read once per part.

        Once per PART, not per instance: 70 instances of 28 parts used to pay
        70 volume + 70 COG (and would pay 70 areas) for 28 distinct answers.
        The values are in the part's own coordinates, so every instance gets the
        same numbers and only the placement differs.
        """
        key = None
        if cache is not None:
            try:
                key = self._part_identity(part)
            except Exception:  # noqa: BLE001 - just read it again
                key = None
            if key is not None and key in cache:
                return cache[key]
        try:
            body = part.MainBody
            if body.Shapes.Count == 0:
                raise PreconditionRejected("no solid in the main body")
            spa = part.Parent.GetWorkbench("SPAWorkbench")
            measurable = spa.GetMeasurable(part.CreateReferenceFromObject(body))
            result = {
                "volume": measurable.Volume * _M3_TO_MM3,
                "area": measurable.Area * _M2_TO_MM2,
                "cog": self._read_measurable_array(measurable, "GetCOG", 3),
            }
        except Exception as exc:  # noqa: BLE001 - reported per component
            result = {"error": str(exc).splitlines()[0][:90]}
        if key is not None:
            cache[key] = result
        return result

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
        body_ref = part.CreateReferenceFromObject(body)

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
        return json.dumps(payload, indent=2, ensure_ascii=False)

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
        try:
            hybrid_total = int(part.HybridBodies.Count)
        except Exception:  # noqa: BLE001
            hybrid_total = 0
        if named_body and hybrid_total:
            hidden_records, hide_info = _hide_construct_geometry(
                part, getattr(self.conn, "hso", None))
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
            return reply
        if "error" in payload or payload.get("ok") is False:
            return reply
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
        return json.dumps(report, indent=2)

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
            return json.dumps(short, indent=2)
        return json.dumps(report, indent=2)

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
        return json.dumps(report, indent=2)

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
        raw = read_measurable_points(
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

    def _get_parameters(self, name_filter: str | None = None,
                          feature: str | None = None) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters

        result = []
        for i in range(1, params.Count + 1):
            param = params.Item(i)
            name = param.Name

            if name_filter and name_filter.lower() not in name.lower():
                continue
            # 0.3.203 (2026-12-23 report C2): a feature-name substring filter.
            if feature and str(feature).lower() not in name.lower():
                continue

            info: dict[str, Any] = {"name": name}
            try:
                info["value"] = param.Value
            except Exception:
                info["value"] = "N/A"
            try:
                info["comment"] = param.Comment
            except Exception:
                pass

            result.append(info)

        if not result:
            return "No parameters found" + (f" matching '{name_filter}'" if name_filter else "")
        return json.dumps(result, indent=2, ensure_ascii=False)

    @staticmethod
    def _driving_relations(part: Any, parameter_name: str) -> list[str]:
        """Which relations WRITE this parameter - the answer the raw error lacked.

        Measured on B30 2026-11-14: a Relation exposes ``NbOutParameters`` and
        ``GetOutParameter(i)``, so "StemLength is an output of DriveStem" is
        readable rather than guessed from the expression text. The 2026-11-14
        report (P1-2) got ``方法 Value 失败`` with no code and a diagnostic block
        pointing at in_work_object and the selection - all unrelated - and only
        deleting the relation made the same call work.
        """
        found: list[str] = []
        if not parameter_name:
            return found
        try:
            relations = part.Relations
            count = int(relations.Count)
        except Exception:  # noqa: BLE001 - no Relations collection to ask
            return found
        for index in range(1, count + 1):
            try:
                relation = relations.Item(index)
                outputs = int(relation.NbOutParameters)
            except Exception:  # noqa: BLE001
                continue
            for slot in range(1, outputs + 1):
                try:
                    driven = str(relation.GetOutParameter(slot).Name)
                except Exception:  # noqa: BLE001
                    continue
                if driven == parameter_name:
                    found.append(str(getattr(relation, "Name", "?")))
                    break
        return found

    def _set_parameter(self, name: str, value: float) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        params = part.Parameters

        # `params.Item(name)` answers a bare COM error when the name is not
        # there ("方法 Item 失败"), which reads as "CATIA failed" for what is a
        # misspelt name - the same complaint the 2026-11-15 report made about the
        # formula-locked branch, one entry earlier (its C4).
        try:
            param = params.Item(name)
        except Exception as error:  # noqa: BLE001 - reported as a coded refusal
            existing: list[str] = []
            try:
                for index in range(1, int(params.Count) + 1):
                    existing.append(str(params.Item(index).Name))
            except Exception:  # noqa: BLE001 - the list is a courtesy
                existing = []
            near = [item for item in existing
                    if str(name).lower() in item.lower()]
            raise CodedError(
                f"No parameter named '{name}' in this part, so nothing was "
                "changed (" + str(error).splitlines()[0][:100] + "). "
                "catia_get_parameters lists them, and `filter=` narrows the "
                "list - a 200-parameter part is not readable in one reply. "
                + (f" Closest names: {', '.join(near[:8])}." if near
                   else ("Parameters here: " + ", ".join(existing[:12])
                         + (" ..." if len(existing) > 12 else "") + "." )
                   if existing else "This part holds no parameters at all."),
                code="PARAMETER_NOT_FOUND", stage="validate",
                data={"name": str(name), "parameters": existing[:40],
                      "closest": near[:8]})
        full = str(getattr(param, "Name", name))
        # CHECK THE RELATIONS FIRST, because CATIA's own refusal is a bare COM
        # exception: "方法 Value 失败", no code, and a recovery block that talks
        # about the work object. A parameter that is an OUTPUT of a relation is
        # computed, not stored, so writing it cannot work by construction.
        drivers = self._driving_relations(part, full)
        if drivers:
            raise CodedError(
                f"Parameter '{name}' is DRIVEN BY A FORMULA ({', '.join(drivers)}), "
                "so its value is computed and cannot be assigned - CATIA answers "
                "only '方法 Value 失败'. Nothing was changed. Three ways out: "
                "(1) change what the formula reads (it is computed FROM those, so "
                "setting an input does move this one); (2) rewrite the relation "
                "with catia_set_formula; (3) remove it with catia_delete_relation "
                "and set the value directly. catia_list_relations lists them all.",
                code="PARAMETER_FORMULA_DRIVEN", stage="validate",
                data={"parameter": full, "relations": drivers},
                next_actions=[
                    "Set the parameter the formula READS instead - the driven one "
                    "then follows",
                    "Or catia_delete_relation(name=...) and set this value directly",
                ])
        old_value = param.Value
        try:
            param.Value = value
        except Exception as error:  # noqa: BLE001 - not a formula, something else
            raise CodedError(
                f"CATIA refused to set '{name}' to {value} "
                f"({str(error).splitlines()[0][:120]}). It is not driven by any "
                "relation (catia_list_relations shows none that writes it), so the "
                "cause is something else - a design table, or a read-only parameter "
                "type. It still reads " + str(old_value) + ".",
                code="PARAMETER_WRITE_FAILED", stage="execute") from error
        part.Update()

        self.conn.refresh_display()
        return f"Parameter '{name}' changed: {old_value} -> {value}"

    def _update_part(self) -> str:
        self.conn.ensure_connected()
        part = self.conn.get_active_part()
        try:
            part.Update()
        except Exception as error:  # noqa: BLE001 - diagnosed below
            # EVERY failing element, not the first one - and GSD included. The
            # 2026-11-10 report deleted two dead Part Design features and the
            # part still would not update, because the real culprit was a
            # projection inside a geometrical set: the probe only walked
            # bodies[].Shapes, so it could not name it and the reply said
            # "features that depended on it are now in error" about nothing.
            culprits = failing_elements(part)
            self._note_part_error(str(error))
            if culprits:
                raise RuntimeError(
                    f"Update failed, and " + describe(culprits) + " - every later "
                    "update stops there. A failed feature left in the tree does "
                    "exactly this (a rejected fillet leaves an empty 倒圆角.N "
                    "behind), and so does an element whose input was deleted. "
                    "Delete " + ("that element" if len(culprits) == 1 else
                                 "those elements") + " with catia_delete_feature("
                    + ("feature_name='%s'" % culprits[0] if len(culprits) == 1
                       else "names=[...]")
                    + ") and update again. "
                    f"Original error: {error}"
                ) from error
            raise RuntimeError(
                f"Update failed and no single element reproduces it on its own, so "
                f"the problem is a relation between features (a fillet whose support "
                f"moved, a pattern whose seed changed). Every body feature and every "
                f"geometrical-set element updates alone, which is why this one has "
                f"to be found by inspection rather than by bisection. "
                f"Original error: {error}"
            ) from error
        self._note_part_error(None)
        self.conn.refresh_display()
        return "Part updated successfully"

    def _note_part_error(self, message: str | None) -> None:
        """Remember whether the part is known to be in an update-error state.

        ``catia_list_bodies`` cannot tell: CATIA keeps answering with the last
        valid volume and face count while the tree is broken (2026-11-10 report,
        twice - the reporter trusted 168607.5 mm3 on a part whose update already
        failed). The one thing this server DOES know is its own update results,
        so that is what it publishes.
        """
        try:
            self.conn.part_in_error = message
        except Exception:  # noqa: BLE001 - a double without the attribute
            pass

    def _first_failing_feature(self, part: Any) -> str | None:
        """Name of the first feature that fails to update alone, or None.

        Only called when the whole-part update already failed, so the extra COM
        calls cost nothing in the normal path. Without it the answer to "why did
        Update fail" is a bare "方法 Update 失败", which is what made a 22-feature
        part look unrecoverable (reported 2026-10-24).
        """
        try:
            bodies = part.Bodies
        except Exception:  # noqa: BLE001
            return None
        for b in range(1, bodies.Count + 1):
            try:
                shapes = bodies.Item(b).Shapes
            except Exception:  # noqa: BLE001
                continue
            for i in range(1, shapes.Count + 1):
                shape = shapes.Item(i)
                try:
                    part.UpdateObject(shape)
                except Exception:  # noqa: BLE001 - this is the culprit
                    try:
                        return str(shape.Name)
                    except Exception:  # noqa: BLE001
                        return f"#{i} in '{bodies.Item(b).Name}'"
        return None
