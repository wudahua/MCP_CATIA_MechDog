"""Offset an OPEN profile into a closed wall band, from arithmetic alone.

Why a module of its own: the 2026-12-11 report (Q2) had to compute a 3 mm wall
for a ``RevolutionThin`` rim OUTSIDE this package - 17 segments in, 35 out, with
arcs that scale about their own centres, convex corners that get an R3
transition, and one R3 arc that degenerates away because R - t = 0. Every one of
those rules is arithmetic, so every one of them is a unit test here instead of a
probe against CATIA.

WHAT AN OFFSET IS, stated once because the rest of the file depends on it:

* a straight run moves along its normal by ``t``;
* an arc stays CONCENTRIC - R becomes R -/+ t, the centre does not move. This is
  the report's own finding ("arc endpoints scale along their radius rather than
  translating"), and it is also the only rule that keeps the band's thickness
  constant: a translated arc is an arc of the same radius through a shifted
  centre, which touches the original at one point and drifts everywhere else;
* a corner is MITRED when the wall turns toward the offset side, and ROUNDED
  with an arc of radius ``t`` about the corner when it turns away. Both are
  tangent by construction (both offset endpoints are exactly ``t`` from the
  corner), and the pair is what a constant-thickness wall actually is:
  erosion of a corner is sharp, dilation of a corner is round. Doing one where
  the other belongs changes the area - a miter on the round side removes
  ``t^2 (1 - pi/4)`` per 90 degree corner, which is 0.215 t^2 of material that
  was never asked for;
* an arc with R - t <= 0 is DROPPED, and its two neighbours are intersected
  directly: their offsets both pass through the arc's centre (each is ``t`` from
  a tangent line, and the centre is ``t`` from that same tangent line), so the
  intersection IS the point the collapsed arc left behind.

THE BAND: an open chain becomes one closed outline - the +t chain forward, a cap
across the end, the -t chain backward, a cap across the start. n segments in
gives 2n + 2 out before degeneracy; the report's 17 gave 35 because one R3 arc
collapsed on each side... it gave 34 + 2 - 1, i.e. one arc vanished on ONE of
the two sides, which is what R = t does to an outer corner and its inner
counterpart at once only when the arc is a full half circle.

WHAT THIS REFUSES, and why refusing beats building:

* an offset arc that would pass through its own centre (R - t < 0): the offset
  curve crosses itself, and a wall built on it has a fold where material is
  counted twice;
* a band whose two sides cross each other (``geometry2d.crossings``): that is
  the same failure one level up - the caller asked for a wall thicker than the
  space it has, and CATIA would build the fold happily;
* a hairpin corner (the chain doubles back within a degree), where no miter and
  no round corner is the geometry the caller meant.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

TAU = 2.0 * math.pi

#: Two offset endpoints closer than this are the same point. The coordinates
#: come from arithmetic on the caller's own numbers, so this only has to absorb
#: double rounding - 1e-7 mm is four orders under CATIA's 1e-3 mm modelling
#: precision, i.e. a threshold that cannot hide a real gap.
JOIN_TOL = 1e-7

#: R - t at or below this means the offset arc has collapsed to its centre.
#: 1e-6 mm, not 0: an R3 arc offset by exactly 3 arrives as 4.4e-16.
COLLAPSE_TOL = 1e-6

#: How far a miter may reach from its corner, in multiples of ``t``. A miter is
#: ``t / sin(theta/2)`` away; at 10 degrees that is 11.5 t, which is real
#: geometry for a sharp erosion. 20 t is where the corner is within ~6 degrees
#: of doubling back, and there the shape is a spike rather than a wall.
MITER_LIMIT = 20.0

#: A trim that shortens an arc by more than this is not a trim.
TRIM_LIMIT_DEG = 179.0


class OffsetRefused(ValueError):
    """The offset cannot be built as asked. ``code`` is the machine name."""

    def __init__(self, message: str, code: str = "OFFSET_REFUSED",
                 data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.data = data or {}


# ── elementary geometry ─────────────────────────────────────────────────────


def _sub(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return (a[0] + b[0], a[1] + b[1])


def _mul(a: tuple[float, float], k: float) -> tuple[float, float]:
    return (a[0] * k, a[1] * k)


def _cross(a: tuple[float, float], b: tuple[float, float]) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _norm(a: tuple[float, float]) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: tuple[float, float]) -> tuple[float, float]:
    length = _norm(a)
    if length < 1e-15:
        raise OffsetRefused(
            "A segment has zero length, so it has no normal to offset along. "
            "Nothing was drawn.", code="OFFSET_DEGENERATE_SEGMENT")
    return (a[0] / length, a[1] / length)


def _on_circle(center: tuple[float, float], radius: float,
               angle: float) -> tuple[float, float]:
    return (center[0] + radius * math.cos(angle),
            center[1] + radius * math.sin(angle))


def _line(a: tuple[float, float], b: tuple[float, float]) -> dict[str, Any]:
    return {"kind": "line", "a": a, "b": b}


def _arc(center: tuple[float, float], radius: float, start: float,
         sweep: float) -> dict[str, Any]:
    return {"kind": "arc", "c": center, "r": radius, "a0": start,
            "sweep": sweep, "a": _on_circle(center, radius, start),
            "b": _on_circle(center, radius, start + sweep)}


# ── from the profile plan ───────────────────────────────────────────────────


def from_plan(plan: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn ``_plan_segment`` output into offset elements.

    The plan already resolved every ambiguity that matters here: an arc's
    ``chosen_ccw`` and its ``sweep_deg`` are the arc CATIA will DRAW, not the
    one the caller described, so an offset of a reversed arc follows the drawn
    one - which is the only one that will exist in the sketch.
    """
    out: list[dict[str, Any]] = []
    for segment in plan:
        if segment["kind"] == "line":
            out.append(_line(tuple(segment["p1"]), tuple(segment["p2"])))
            continue
        center = (float(segment["center"][0]), float(segment["center"][1]))
        radius = float(segment["radius"])
        start = (float(segment["start"][0]), float(segment["start"][1]))
        angle = math.atan2(start[1] - center[1], start[0] - center[0])
        sweep = math.radians(abs(float(segment.get("sweep_deg") or 0.0)))
        if sweep <= 0.0:
            raise OffsetRefused(
                "An arc in this profile has a zero sweep, so it has no side to "
                "offset to. Nothing was drawn.", code="OFFSET_DEGENERATE_ARC")
        out.append(_arc(center, radius, angle,
                        sweep if segment.get("chosen_ccw") else -sweep))
    return out


def to_segments(elements: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Elements as ``catia_sketch_profile`` segment arguments.

    ``major`` is set from the sweep, and ``direction`` from its sign, so the
    generated arc survives the profile's own short-arc rule instead of being
    reversed into the other half - the rule the 2026-12-06 report lost 34 % of
    a part to.
    """
    out: list[dict[str, Any]] = []
    for element in elements:
        if element["kind"] == "line":
            out.append({"type": "line",
                        "p1": [element["a"][0], element["a"][1]],
                        "p2": [element["b"][0], element["b"][1]]})
            continue
        sweep_deg = math.degrees(element["sweep"])
        if abs(abs(sweep_deg) - 360.0) < 1e-9:
            raise OffsetRefused(
                "A corner came out as a full circle, which is a hole rather "
                "than a wall. Nothing was drawn.",
                code="OFFSET_FULL_CIRCLE")
        out.append({"type": "arc", "center": [element["c"][0], element["c"][1]],
                    "radius": abs(element["r"]),
                    "p1": [element["a"][0], element["a"][1]],
                    "p2": [element["b"][0], element["b"][1]],
                    "direction": "ccw" if element["sweep"] > 0 else "cw",
                    "major": abs(sweep_deg) > 180.0})
    return out


# ── the offset itself ───────────────────────────────────────────────────────


def _tangent(element: dict[str, Any], at_end: bool) -> tuple[float, float]:
    """Unit direction of travel at one end of the element."""
    if element["kind"] == "line":
        return _unit(_sub(element["b"], element["a"]))
    radial = _unit(_sub(element["b"] if at_end else element["a"], element["c"]))
    left = (-radial[1], radial[0])
    return left if element["sweep"] > 0 else (-left[0], -left[1])


def _offset_one(element: dict[str, Any], distance: float) -> dict[str, Any] | None:
    """One element moved ``distance`` to the LEFT of its direction of travel.

    ``None`` means the arc collapsed (R - t <= 0) and has to be replaced by the
    intersection of its neighbours; that is a normal outcome at R = t, not an
    error - it is the report's R3 arc with a 3 mm wall.
    """
    if element["kind"] == "line":
        direction = _unit(_sub(element["b"], element["a"]))
        normal = (-direction[1], direction[0])
        move = _mul(normal, distance)
        return _line(_add(element["a"], move), _add(element["b"], move))
    # A ccw arc's left is its inside, so the radius SHRINKS by t; a cw arc's
    # left is its outside.
    radius = element["r"] - distance * (1.0 if element["sweep"] > 0 else -1.0)
    if radius < -COLLAPSE_TOL:
        raise OffsetRefused(
            "An arc of R"
            f"{element['r']:.6f} mm cannot carry a {abs(distance):.6f} mm "
            f"offset on this side: the offset radius would be "
            f"{radius:.6f} mm, i.e. the offset curve passes through the arc's "
            "own centre and folds back over itself. A wall built on it has "
            "material counted twice, and CATIA builds that fold without a "
            "word. Nothing was drawn. Use a smaller distance, or draw the "
            "profile of the wall directly.",
            code="OFFSET_ARC_COLLAPSES",
            data={"arc_radius_mm": round(element["r"], 6),
                  "distance_mm": round(abs(distance), 6),
                  "offset_radius_mm": round(radius, 6)})
    if radius <= COLLAPSE_TOL:
        return None
    return _arc(element["c"], radius, element["a0"], element["sweep"])


def _set_end(element: dict[str, Any], point: tuple[float, float]) -> None:
    """Move where the element ENDS, keeping its start and its support."""
    if element["kind"] == "line":
        element["b"] = point
        return
    angle = math.atan2(point[1] - element["c"][1], point[0] - element["c"][0])
    delta = angle - element["a0"]
    # The sweep keeps its sign, so a clockwise arc is trimmed by a clockwise
    # angle: -((a0 - angle) mod 2pi) is the cw travel from a0 to angle.
    if element["sweep"] > 0:
        delta %= TAU
    else:
        delta = -((element["a0"] - angle) % TAU)
    if abs(math.degrees(delta)) > TRIM_LIMIT_DEG:
        raise OffsetRefused(
            "Joining this band would have to re-cut an arc by "
            f"{abs(math.degrees(delta)):.3f} degrees, which is a different arc, "
            "not a trim. Nothing was drawn.",
            code="OFFSET_TRIM_TOO_LARGE")
    element["sweep"] = delta
    element["b"] = _on_circle(element["c"], element["r"], element["a0"] + delta)


def _set_start(element: dict[str, Any], point: tuple[float, float]) -> None:
    """Move where the element STARTS, keeping its end and its support."""
    if element["kind"] == "line":
        element["a"] = point
        return
    end_angle = element["a0"] + element["sweep"]
    angle = math.atan2(point[1] - element["c"][1], point[0] - element["c"][0])
    # The travel from the new start to the (fixed) end, in the arc's own sense.
    if element["sweep"] > 0:
        travel = (end_angle - angle) % TAU
    else:
        travel = -((angle - end_angle) % TAU)
    if abs(math.degrees(travel)) > TRIM_LIMIT_DEG:
        raise OffsetRefused(
            "Joining this band would have to re-cut an arc by "
            f"{abs(math.degrees(travel)):.3f} degrees, which is a different arc, "
            "not a trim. Nothing was drawn.",
            code="OFFSET_TRIM_TOO_LARGE")
    element["a0"] = end_angle - travel
    element["sweep"] = travel
    element["a"] = _on_circle(element["c"], element["r"], element["a0"])


def _line_line(p: dict[str, Any], q: dict[str, Any]) -> list[tuple[float, float]]:
    p1, p2, q1, q2 = p["a"], p["b"], q["a"], q["b"]
    d1, d2 = _sub(p2, p1), _sub(q2, q1)
    denominator = _cross(d1, d2)
    if abs(denominator) < 1e-12:
        return []
    offset = _sub(q1, p1)
    t = _cross(offset, d2) / denominator
    return [(p1[0] + t * d1[0], p1[1] + t * d1[1])]


def _line_circle(line: dict[str, Any],
                 arc: dict[str, Any]) -> list[tuple[float, float]]:
    p1, p2 = line["a"], line["b"]
    center, radius = arc["c"], abs(arc["r"])
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    fx, fy = p1[0] - center[0], p1[1] - center[1]
    a = dx * dx + dy * dy
    if a < 1e-18:
        return []
    b = 2.0 * (fx * dx + fy * dy)
    c = fx * fx + fy * fy - radius * radius
    discriminant = b * b - 4.0 * a * c
    if discriminant < 0.0:
        return []
    root = math.sqrt(discriminant)
    return [(p1[0] + t * dx, p1[1] + t * dy)
            for t in ((-b - root) / (2.0 * a), (-b + root) / (2.0 * a))]


def _circle_circle(one: dict[str, Any],
                   other: dict[str, Any]) -> list[tuple[float, float]]:
    (x1, y1), r1 = one["c"], abs(one["r"])
    (x2, y2), r2 = other["c"], abs(other["r"])
    dx, dy = x2 - x1, y2 - y1
    distance = math.hypot(dx, dy)
    if distance < 1e-12 or distance > r1 + r2 or distance < abs(r1 - r2):
        return []
    along = (r1 * r1 - r2 * r2 + distance * distance) / (2.0 * distance)
    height = math.sqrt(max(0.0, r1 * r1 - along * along))
    mid = (x1 + along * dx / distance, y1 + along * dy / distance)
    step = (-dy * height / distance, dx * height / distance)
    return [(mid[0] + step[0], mid[1] + step[1]),
            (mid[0] - step[0], mid[1] - step[1])]


def _intersections(one: dict[str, Any],
                   other: dict[str, Any]) -> list[tuple[float, float]]:
    """Where the two elements' SUPPORTS meet - the lines and circles, not the
    trimmed spans, because a miter is exactly an extension past the end."""
    if one["kind"] == "line" and other["kind"] == "line":
        return _line_line(one, other)
    if one["kind"] == "line":
        return _line_circle(one, other)
    if other["kind"] == "line":
        return _line_circle(other, one)
    return _circle_circle(one, other)


def _round_corner(corner: tuple[float, float], start: tuple[float, float],
                  end: tuple[float, float], radius: float) -> dict[str, Any]:
    """An arc of ``radius`` about ``corner`` from ``start`` to ``end``.

    Both ends are ``radius`` from the corner by construction - every offset
    point is ``t`` from the vertex it came from - so the arc is tangent to both
    offset elements without any fitting. The SHORT way is taken: a corner turns
    by less than 180 degrees by definition, and the long way would wrap the
    wall around itself.
    """
    first = math.atan2(start[1] - corner[1], start[0] - corner[0])
    second = math.atan2(end[1] - corner[1], end[0] - corner[0])
    delta = (second - first + math.pi) % TAU - math.pi
    if abs(delta) < 1e-12:
        raise OffsetRefused(
            "A corner's two offset points are in the same direction from the "
            "corner, so there is no arc between them. Nothing was drawn.",
            code="OFFSET_DEGENERATE_CORNER")
    if abs(abs(delta) - math.pi) < 1e-9:
        raise OffsetRefused(
            "The profile doubles back on itself (a 180 degree corner): a wall "
            "there has no inside, and neither a miter nor a round corner is "
            "the shape you meant. Nothing was drawn. Split this into two "
            "profiles, or move the corner off the reversal.",
            code="OFFSET_HAIRPIN", data={"corner": list(corner)})
    arc = _arc(corner, radius, first, delta)
    # Snap the two neighbours onto the arc's own ends: the arithmetic above
    # already put them within a rounding error, and leaving that error in would
    # make the profile report a gap it invented.
    arc["_start_target"] = (arc["a"], arc["b"])
    return arc


def _join(previous: dict[str, Any], following: dict[str, Any],
          corner: tuple[float, float], distance: float,
          force_miter: bool = False) -> dict[str, Any] | None:
    """Join two consecutive offset elements; returns an inserted patch or None.

    The patch is ``None`` when the two already meet (a tangent junction - their
    offsets are the same point), a MITER is applied by trimming both to one
    point, or a round arc is returned to be inserted between them.
    """
    end, start = previous["b"], following["a"]
    if _norm(_sub(end, start)) <= JOIN_TOL:
        middle = ((end[0] + start[0]) / 2.0, (end[1] + start[1]) / 2.0)
        _set_end(previous, middle)
        _set_start(following, middle)
        return None

    toward = _cross(_tangent(previous, True), _tangent(following, False)) * distance
    if force_miter or toward > 0.0:
        candidates = _intersections(previous, following)
        if candidates:
            chosen = min(candidates, key=lambda point: math.dist(point, corner))
            reach = math.dist(chosen, corner)
            if reach <= MITER_LIMIT * abs(distance) + JOIN_TOL:
                _set_end(previous, chosen)
                _set_start(following, chosen)
                return None
            raise OffsetRefused(
                "A corner miter would reach "
                f"{reach:.6f} mm from its corner - "
                f"{reach / abs(distance):.3f} x the wall thickness - which is "
                "the profile doubling back on itself rather than a wall. "
                f"Nothing was drawn. The corner is at ({corner[0]:.4f}, "
                f"{corner[1]:.4f}).",
                code="OFFSET_MITER_TOO_LONG",
                data={"corner": list(corner), "miter_mm": round(reach, 6),
                      "distance_mm": round(abs(distance), 6)})
    return _round_corner(corner, end, start, abs(distance))


def _chain(elements: list[dict[str, Any]],
           distance: float) -> tuple[list[dict[str, Any]], list[int]]:
    """One side of the band: offset every element, then join what is left.

    The second value is the segments whose arc collapsed (R - t <= 0); the reply
    names them, because a caller comparing segment counts needs to know which
    one went missing rather than guess.
    """
    offsets: list[dict[str, Any] | None] = []
    collapsed: list[int] = []
    for index, element in enumerate(elements):
        moved = _offset_one(element, distance)
        offsets.append(moved)
        if moved is None:
            collapsed.append(index)
    if len(collapsed) > 1 and any(b - a == 1 for a, b in
                                  zip(collapsed, collapsed[1:])):
        raise OffsetRefused(
            "Two ADJACENT arcs both collapse at this distance (R - t <= 0), so "
            "there is no neighbour pair left to intersect. Nothing was drawn. "
            "Use a smaller distance.",
            code="OFFSET_ADJACENT_COLLAPSE",
            data={"segments": [index + 1 for index in collapsed],
                  "distance_mm": round(abs(distance), 6)})

    kept = [(index, offset) for index, offset in enumerate(offsets)
            if offset is not None]
    if not kept:
        raise OffsetRefused(
            "Every element on this side collapsed at this distance, so there is "
            "no chain left to offset. Nothing was drawn. Use a smaller distance.",
            code="OFFSET_CHAIN_COLLAPSED")

    out: list[dict[str, Any]] = [kept[0][1]]  # type: ignore[list-item]
    previous_index = kept[0][0]
    for index, offset in kept[1:]:
        previous = out[-1]
        if index - previous_index == 1:
            corner = elements[previous_index]["b"]
            force = False
        else:
            # A collapsed arc sat between them: its centre is the point its two
            # neighbours' offsets both pass through, so the join is a miter
            # there and the corner to measure from is that centre.
            gone = elements[previous_index + 1]
            if gone["kind"] != "arc":
                raise OffsetRefused(
                    "A straight segment offset to nothing, which cannot happen "
                    "without a degeneracy this module does not model. Nothing "
                    "was drawn.", code="OFFSET_INTERNAL")
            corner = gone["c"]
            force = True
        patch = _join(previous, offset, corner, distance, force_miter=force)
        if patch is not None:
            start_point, end_point = patch.pop("_start_target")
            _set_end(previous, start_point)
            _set_start(offset, end_point)
            out.append(patch)
        out.append(offset)
        previous_index = index
    return out, [index + 1 for index in collapsed]


def _reverse(element: dict[str, Any]) -> dict[str, Any]:
    if element["kind"] == "line":
        return _line(element["b"], element["a"])
    return _arc(element["c"], element["r"],
                element["a0"] + element["sweep"], -element["sweep"])


def _crossing_view(elements: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Elements in the shape ``geometry2d`` reads, for the self-crossing check."""
    view: list[dict[str, Any]] = []
    for index, element in enumerate(elements, start=1):
        label = f"{element['kind']} #{index} (offset)"
        if element["kind"] == "line":
            view.append({"kind": "line", "source": index, "label": label,
                         "a": element["a"], "b": element["b"]})
        else:
            view.append({"kind": "arc", "source": index, "label": label,
                         "a": element["a"], "b": element["b"],
                         "c": element["c"], "r": abs(element["r"]),
                         "start": element["a0"], "sweep": element["sweep"]})
    return view


def self_crossings(elements: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Places where the band runs over itself - ``geometry2d.crossings`` rules.

    This is the guard for ``distance`` being larger than the space the profile
    has: at that point the two sides of the wall meet, and what comes out is not
    a wall but a loop with a fold. CATIA builds the fold without complaint, so
    the only place it can be caught is here.
    """
    from . import geometry2d  # noqa: PLC0415 - no cycle, but no need either

    return [item for item in geometry2d.crossings(_crossing_view(elements))
            if item.get("kind") == "crossing"]


def overruns(chain: list[dict[str, Any]],
             source: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Places where one side of the wall crosses the profile it came from.

    The second guard, and the one that catches the case the outline check
    cannot: a slot NARROWER than 2t. There the two inward offsets do not meet
    each other - each one runs out through the opposite wall and out the far
    side, and the closed outline that comes back is still a simple polygon. It
    is simply not a wall: the inner boundary has to be trimmed against the
    profile, and trimming is a planar boolean this build has not got.

    Every offset point is exactly ``t`` from the element it came from, so a
    crossing here cannot be arithmetic noise - it means the wall has more room
    than the profile does.
    """
    from . import geometry2d  # noqa: PLC0415

    chain_view = _crossing_view(chain)
    source_view = _crossing_view(source)
    for index, item in enumerate(source_view):
        item["label"] = f"{item['label'].replace(' (offset)', '')} (profile)"
        item["source"] = 10000 + index
    found = geometry2d.crossings(chain_view + source_view)
    return [item for item in found if item.get("kind") == "crossing"]


def band(elements: list[dict[str, Any]], distance: float,
         side: str = "left") -> dict[str, Any]:
    """The closed wall outline around an OPEN chain.

    ``side`` chooses which way the FIRST half of the band runs (``"left"`` is
    the left of the chain's own direction); the band itself covers both sides,
    so ``left`` and ``right`` differ only in whether the outline is traversed
    clockwise or counter-clockwise. It matters for one thing only: which of the
    two caps comes first, and therefore the SIGN of the area.
    """
    if not elements:
        raise OffsetRefused(
            "There is no profile to offset. Nothing was drawn.",
            code="OFFSET_EMPTY")
    if distance <= 0:
        raise OffsetRefused(
            f"An offset needs a distance greater than zero; got {distance:g}. "
            "Nothing was drawn.", code="BAD_ARGUMENT")
    if _norm(_sub(elements[0]["a"], elements[-1]["b"])) <= JOIN_TOL:
        raise OffsetRefused(
            "This profile is already CLOSED, and closing it into a wall would "
            "give two separate loops with no caps - and where the inner loop "
            "runs out of room the offset has to be trimmed against itself, "
            "which is a planar boolean this build does not have. Nothing was "
            "drawn. This version offsets an OPEN section (the one a thin-walled "
            "revolve needs); for a closed outline, offset it as two open halves "
            "or draw the wall directly.",
            code="OFFSET_CLOSED_PROFILE")
    sign = 1.0 if str(side).lower() == "left" else -1.0
    first, collapsed_first = _chain(elements, sign * distance)
    second, collapsed_second = _chain(elements, -sign * distance)
    for chain, which in ((first, "first"), (second, "second")):
        hit = overruns(chain, elements)
        if hit:
            first_hit = hit[0]
            raise OffsetRefused(
                f"A {distance:.6f} mm wall does not fit this profile: its "
                f"{which} side crosses the profile itself in {len(hit)} place(s) "
                f"- first at ({first_hit['point'][0]:.4f}, "
                f"{first_hit['point'][1]:.4f}), where "
                f"'{first_hit['label_a']}' crosses '{first_hit['label_b']}'. "
                "Every offset point is exactly one distance from the segment it "
                "came from, so this is not rounding: some part of the profile "
                "is closer to another part than twice the wall. Trimming the "
                "inner boundary there is a planar boolean this build has not "
                "got, and building it untrimmed gives a shape whose walls have "
                "gone through each other. Nothing was drawn. Use a smaller "
                "distance, or split the profile where it comes close to "
                "itself.",
                code="OFFSET_OVERRUNS_PROFILE",
                data={"distance_mm": round(distance, 6),
                      "side": which, "crossings": len(hit),
                      "first": {"point": list(first_hit["point"]),
                                "a": first_hit["label_a"],
                                "b": first_hit["label_b"]}})
    caps = [
        _line(first[-1]["b"], second[-1]["b"]),
        _line(second[0]["a"], first[0]["a"]),
    ]
    outline = first + [caps[0]] + [_reverse(element)
                                   for element in reversed(second)] + [caps[1]]
    crossed = self_crossings(outline)
    if crossed:
        first_hit = crossed[0]
        raise OffsetRefused(
            f"At {distance:.6f} mm the two sides of this wall run over each "
            f"other in {len(crossed)} place(s) - first at "
            f"({first_hit['point'][0]:.4f}, {first_hit['point'][1]:.4f}), where "
            f"'{first_hit['label_a']}' crosses '{first_hit['label_b']}'. A wall "
            "that folds over itself has material counted twice and CATIA builds "
            "it without a word. Nothing was drawn. The distance is larger than "
            "the space the profile has at that point; use a smaller one, or "
            "split the profile there.",
            code="OFFSET_SELF_INTERSECTION",
            data={"distance_mm": round(distance, 6),
                  "crossings": len(crossed),
                  "first": {"point": list(first_hit["point"]),
                            "a": first_hit["label_a"], "b": first_hit["label_b"]}})
    return {"elements": outline,
            "source_segments": len(elements),
            "first_side": len(first), "second_side": len(second),
            "caps": 2, "distance": distance, "side": "left" if sign > 0 else "right",
            "cap_mm": [_norm(_sub(caps[0]["a"], caps[0]["b"])),
                       _norm(_sub(caps[1]["a"], caps[1]["b"]))],
            "collapsed": {"first": collapsed_first, "second": collapsed_second}}


# ── measuring the result ────────────────────────────────────────────────────


def area(elements: Iterable[dict[str, Any]]) -> float:
    """Signed area, exactly - Green's theorem, arc term included.

    No polygon approximation: a band with a 90 degree R3 corner rounded to 64
    chords would be 0.03 mm2 short of 7.07, and every volume prediction below
    would inherit that error.
    """
    total = 0.0
    for element in elements:
        if element["kind"] == "line":
            (x1, y1), (x2, y2) = element["a"], element["b"]
            total += 0.5 * (x1 * y2 - x2 * y1)
            continue
        (cx, cy), r = element["c"], element["r"]
        t1, t2 = element["a0"], element["a0"] + element["sweep"]
        total += 0.5 * (r * cx * (math.sin(t2) - math.sin(t1))
                        - r * cy * (math.cos(t2) - math.cos(t1))
                        + r * r * (t2 - t1))
    return total


def _arc_moment_x(element: dict[str, Any]) -> float:
    """Contribution of an arc to the first moment about the VERTICAL axis.

    ``integral of x dA == contour integral of x^2/2 dy`` (divergence theorem
    with the field (x^2/2, 0)), and on the arc ``x = cx + r cos t``,
    ``dy = r cos t dt``.
    """
    (cx, _cy), r = element["c"], element["r"]
    t1, t2 = element["a0"], element["a0"] + element["sweep"]
    span = t2 - t1
    cos2 = span / 2.0 + (math.sin(2.0 * t2) - math.sin(2.0 * t1)) / 4.0
    cos3 = ((math.sin(t2) - math.sin(t2) ** 3 / 3.0)
            - (math.sin(t1) - math.sin(t1) ** 3 / 3.0))
    return 0.5 * (r * cx * cx * (math.sin(t2) - math.sin(t1))
                  + 2.0 * r * r * cx * cos2
                  + r ** 3 * cos3)


def _arc_moment_y(element: dict[str, Any]) -> float:
    """Contribution of an arc to the first moment about the HORIZONTAL axis."""
    (_cx, cy), r = element["c"], element["r"]
    t1, t2 = element["a0"], element["a0"] + element["sweep"]
    span = t2 - t1
    sin2 = span / 2.0 - (math.sin(2.0 * t2) - math.sin(2.0 * t1)) / 4.0
    sin3 = ((-(math.cos(t2) - math.cos(t2) ** 3 / 3.0))
            - (-(math.cos(t1) - math.cos(t1) ** 3 / 3.0)))
    return 0.5 * r * (cy * cy * (-(math.cos(t2) - math.cos(t1)))
                      + 2.0 * r * cy * sin2
                      + r * r * sin3)


def moment_x(elements: Iterable[dict[str, Any]]) -> float:
    """First moment of the enclosed area about the VERTICAL axis (x = 0)."""
    total = 0.0
    for element in elements:
        if element["kind"] == "line":
            (x1, y1), (x2, y2) = element["a"], element["b"]
            total += (y2 - y1) * (x1 * x1 + x1 * x2 + x2 * x2) / 6.0
        else:
            total += _arc_moment_x(element)
    return total


def moment_y(elements: Iterable[dict[str, Any]]) -> float:
    """First moment of the enclosed area about the HORIZONTAL axis (y = 0)."""
    total = 0.0
    for element in elements:
        if element["kind"] == "line":
            (x1, y1), (x2, y2) = element["a"], element["b"]
            total -= (x2 - x1) * (y1 * y1 + y1 * y2 + y2 * y2) / 6.0
        else:
            total += _arc_moment_y(element)
    return total


def bbox(elements: Iterable[dict[str, Any]]) -> dict[str, float]:
    """The band's extent, so a caller can see which way the wall went."""
    xs: list[float] = []
    ys: list[float] = []
    for element in elements:
        for point in (element["a"], element["b"]):
            xs.append(point[0])
            ys.append(point[1])
        if element["kind"] == "arc":
            # The extreme of an arc is at a multiple of 90 degrees inside it.
            t1, t2 = element["a0"], element["a0"] + element["sweep"]
            low, high = min(t1, t2), max(t1, t2)
            step = math.pi / 2.0
            angle = math.ceil(low / step) * step
            while angle <= high + 1e-12:
                point = _on_circle(element["c"], element["r"], angle)
                xs.append(point[0])
                ys.append(point[1])
                angle += step
    return {"x_min": min(xs), "x_max": max(xs),
            "y_min": min(ys), "y_max": max(ys)}


def volume_by_pappus(elements: Iterable[dict[str, Any]],
                     axis: str = "vertical") -> float:
    """Volume of the band revolved once about an axis through the origin.

    Pappus: ``V = 2 pi * (first moment of area about the axis)`` - which is the
    centroid radius times the area, computed exactly rather than by locating a
    centroid. It holds only while the band lies wholly on ONE side of the axis;
    a band that crosses it is refused by the caller, because the two halves
    would sweep the same space twice.
    """
    items = list(elements)
    moment = moment_x(items) if axis == "vertical" else moment_y(items)
    return 2.0 * math.pi * abs(moment)
