"""Chain edges into loops, and measure them - no CATIA needed.

Written for ``catia_face_loops`` (2026-12-04 report, P2-2: "no way to read the
number of loops or holes on a planar face"). This build exposes no loop, wire or
face-adjacency member on a Face or an Edge (measured on B30 2026-12-04:
``GetIDsOfNames`` answers Name / Type / Value / Reference / GetCoordinates only),
so the answer has to be reconstructed from the edges that lie in the plane: join
their endpoints, walk each cycle, and measure the polygon.

Everything here is pure arithmetic so it can be tested without a session:

* :func:`assemble` turns ``[(start, end, payload), ...]`` into cycles and open
  chains, using a tolerance for "these two endpoints are the same corner";
* :func:`polygon_area` is the shoelace sum, signed (counter-clockwise positive);
* :func:`classify` says which polygons sit inside which, so the caller can call
  one loop the outer boundary and the rest holes.
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from catia_mcp.results import ArgumentOutOfRange

Point = Sequence[float]


def _distance(first: Point, second: Point) -> float:
    return math.dist(first, second)


def assemble(segments: Sequence[tuple[Point, Point, Any]],
             tolerance: float = 1e-3) -> tuple[list[list[int]], list[list[int]]]:
    """Join segments into closed cycles and open chains.

    ``segments`` is ``[(start, end, payload), ...]``; the return is
    ``(cycles, chains)``, each a list of SEGMENT INDICES in walking order.
    Endpoints within ``tolerance`` of each other are one node. A cycle is a
    connected component where every node has degree 2 - which is what a hole rim
    or an outer boundary is; anything else is reported as a chain, because a
    face boundary that does not close is a fact the caller needs, not something
    to round away.
    """
    if tolerance <= 0:
        raise ArgumentOutOfRange(
            f"tolerance={tolerance:g} has to be positive: it is how close two "
            "endpoints have to be to count as one corner. Nothing was chained.",
            code="TOLERANCE_OUT_OF_RANGE", stage="validate")
    nodes: list[Point] = []

    def node_of(point: Point) -> int:
        for index, existing in enumerate(nodes):
            if _distance(point, existing) <= tolerance:
                return index
        nodes.append(point)
        return len(nodes) - 1

    edges: list[tuple[int, int]] = []
    for start, end, _payload in segments:
        edges.append((node_of(start), node_of(end)))

    adjacency: dict[int, list[int]] = {}
    for segment_index, (a, b) in enumerate(edges):
        adjacency.setdefault(a, []).append(segment_index)
        adjacency.setdefault(b, []).append(segment_index)

    # Connected components over the node graph.
    seen: set[int] = set()
    components: list[list[int]] = []
    for node in list(adjacency):
        if node in seen:
            continue
        stack = [node]
        members: list[int] = []
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            for segment_index in adjacency.get(current, ()):
                a, b = edges[segment_index]
                other = b if a == current else a
                members.append(segment_index)
                if other not in seen:
                    stack.append(other)
        components.append(sorted(set(members)))

    cycles: list[list[int]] = []
    chains: list[list[int]] = []
    for component in components:
        degree: dict[int, int] = {}
        for segment_index in component:
            a, b = edges[segment_index]
            degree[a] = degree.get(a, 0) + 1
            degree[b] = degree.get(b, 0) + 1
        closed = all(count == 2 for count in degree.values()) and len(degree) == len(component)
        if not closed:
            chains.append(component)
            continue
        cycles.append(_walk(component, edges))
    return cycles, chains


def _walk(component: list[int], edges: list[tuple[int, int]]) -> list[int]:
    """Order one closed component's segment indices into a cycle."""
    by_node: dict[int, list[int]] = {}
    for segment_index in component:
        a, b = edges[segment_index]
        by_node.setdefault(a, []).append(segment_index)
        by_node.setdefault(b, []).append(segment_index)
    start_segment = component[0]
    a, b = edges[start_segment]
    order = [start_segment]
    used = {start_segment}
    current = b
    while len(order) < len(component):
        nxt = None
        for segment_index in by_node.get(current, ()):
            if segment_index not in used:
                nxt = segment_index
                break
        if nxt is None:
            break
        order.append(nxt)
        used.add(nxt)
        ca, cb = edges[nxt]
        current = cb if ca == current else ca
    return order


def polygon_area(points: Sequence[Point]) -> float:
    """Signed area of a closed polygon (counter-clockwise positive)."""
    total = 0.0
    count = len(points)
    for index in range(count):
        x1, y1 = points[index][0], points[index][1]
        x2, y2 = points[(index + 1) % count][0], points[(index + 1) % count][1]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def point_inside(point: Point, polygon: Sequence[Point]) -> bool:
    """Ray casting, for "is this hole inside that outer boundary"."""
    x, y = point[0], point[1]
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index][0], polygon[index][1]
        x2, y2 = polygon[(index + 1) % count][0], polygon[(index + 1) % count][1]
        if (y1 > y) != (y2 > y):
            crossing = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if crossing > x:
                inside = not inside
    return inside


def classify(polygons: Sequence[Sequence[Point]]) -> list[dict[str, Any]]:
    """``outer`` for a boundary that sits in no other, else ``inner``.

    ``depth`` is how many other loops contain it: 1 is a hole in the outer
    boundary, 2 would be an island inside a hole. The caller prints it, so a
    part that is more than one level deep is visible rather than flattened into
    "hole".
    """
    result: list[dict[str, Any]] = []
    for index, polygon in enumerate(polygons):
        probe = polygon[0] if polygon else None
        depth = 0
        if probe is not None:
            for other_index, other in enumerate(polygons):
                if other_index == index or not other:
                    continue
                if point_inside(probe, other):
                    depth += 1
        result.append({"kind": "outer" if depth == 0 else "inner", "depth": depth})
    return result
