# -*- coding: utf-8 -*-
"""2D multi-loop sketch filtering for CrossCAD-IR ``region_anchors[]`` (Redline #6).

Pure-math, zero-COM pre-pass run in ``compile_ir_to_plan`` when a ``sketch``
node is immediately consumed by an ``extrude`` carrying ``region_anchors[]``.
Reuses :func:`_normalize_region_anchors` from ``extrude.py`` and never mutates
the caller's IR graph.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from catia_mcp.crosscad.lowering.extrude import _normalize_region_anchors
from catia_mcp.crosscad.units import m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected

_STITCH_TOL_MM = 1e-2
_CURVE_SAMPLES = 36


def _dot3(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _unit3(v: Any) -> list[float]:
    vec = [float(v[0]), float(v[1]), float(v[2])]
    mag = math.sqrt(_dot3(vec, vec))
    if mag <= 1e-12:
        return [0.0, 0.0, 0.0]
    return [vec[0] / mag, vec[1] / mag, vec[2] / mag]


def _project_3d_to_sketch_2d_mm(
    pt3_mm: list[float],
    frame: dict[str, Any] | None,
) -> list[float] | None:
    """Project a 3D point (mm) onto ``sketch.frame`` local (x, y) coordinates (mm)."""
    if not isinstance(frame, dict):
        return None
    if not all(k in frame for k in ("origin", "xdir", "ydir")):
        return None
    origin_mm = vec_m_to_mm(frame["origin"])
    u = _unit3(frame["xdir"])
    v = _unit3(frame["ydir"])
    if u == [0.0, 0.0, 0.0] or v == [0.0, 0.0, 0.0]:
        return None
    d = [pt3_mm[0] - origin_mm[0], pt3_mm[1] - origin_mm[1], pt3_mm[2] - origin_mm[2]]
    return [_dot3(d, u), _dot3(d, v)]


def _dist2(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _signed_area(poly: list[tuple[float, float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return 0.5 * acc


def _point_in_polygon(pt: tuple[float, float], poly: list[tuple[float, float]]) -> bool:
    """Standard even-odd ray-casting point-in-polygon check."""
    x, y = pt
    n = len(poly)
    if n < 3:
        return False
    inside = False
    x1, y1 = poly[-1]
    for x2, y2 in poly:
        if (y2 > y) != (y1 > y):
            x_int = (x1 - x2) * (y - y2) / (y1 - y2) + x2
            if x < x_int:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def _polygon_centroid(poly: list[tuple[float, float]]) -> tuple[float, float]:
    n = len(poly)
    if n == 0:
        return (0.0, 0.0)
    return (sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n)


def _sample_arc_points(
    cx: float,
    cy: float,
    r: float,
    a1: float,
    sweep: float,
    segments: int = 16,
) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    steps = max(4, segments)
    for k in range(steps + 1):
        ang = a1 + sweep * (k / steps)
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


def _normalize_spline_pts_mm(raw_pts: Any) -> list[tuple[float, float]]:
    if not isinstance(raw_pts, list) or not raw_pts:
        return []
    if isinstance(raw_pts[0], (list, tuple)):
        return [(m_to_mm(p[0]), m_to_mm(p[1])) for p in raw_pts]
    if len(raw_pts) >= 4 and len(raw_pts) % 2 == 0:
        return [
            (m_to_mm(raw_pts[k]), m_to_mm(raw_pts[k + 1]))
            for k in range(0, len(raw_pts), 2)
        ]
    return []


def _extract_entity_geometry(
    ent: dict[str, Any],
) -> tuple[bool, list[tuple[float, float]]]:
    """Return ``(is_closed, polyline_mm)`` for a non-construction sketch entity."""
    etype = str(ent.get("kind") or ent.get("type") or "").lower()
    if etype == "rectangle":
        p1 = ent.get("corner1") or ent.get("p1") or ent.get("start")
        p2 = ent.get("corner2") or ent.get("p2") or ent.get("end")
        if p1 is not None and p2 is not None:
            x1, y1 = m_to_mm(p1[0]), m_to_mm(p1[1])
            x2, y2 = m_to_mm(p2[0]), m_to_mm(p2[1])
            return True, [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        if "width" in ent and "height" in ent:
            if "cx" in ent or "cy" in ent:
                cx, cy = m_to_mm(ent.get("cx", 0.0)), m_to_mm(ent.get("cy", 0.0))
            else:
                c = ent.get("center") or [0.0, 0.0]
                cx, cy = m_to_mm(c[0]), m_to_mm(c[1])
            hw, hh = m_to_mm(ent["width"]) * 0.5, m_to_mm(ent["height"]) * 0.5
            return True, [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)]
        return False, []

    if etype == "circle":
        if "cx" in ent or "cy" in ent:
            cx, cy = m_to_mm(ent.get("cx", 0.0)), m_to_mm(ent.get("cy", 0.0))
        else:
            c = ent.get("center") or [0.0, 0.0]
            cx, cy = m_to_mm(c[0]), m_to_mm(c[1])
        r = m_to_mm(ent["diameter"]) * 0.5 if "diameter" in ent else m_to_mm(ent.get("radius", 0.0))
        if r <= 0.0:
            return False, []
        pts = _sample_arc_points(cx, cy, r, 0.0, 2.0 * math.pi, _CURVE_SAMPLES)[:-1]
        return True, pts

    if etype == "ellipse":
        if all(k in ent for k in ("x1", "y1", "x2", "y2")):
            cx = m_to_mm(ent.get("cx", 0.0))
            cy = m_to_mm(ent.get("cy", 0.0))
            a = m_to_mm(math.hypot(float(ent["x1"]) - float(ent.get("cx", 0.0)), float(ent["y1"]) - float(ent.get("cy", 0.0))))
            b = m_to_mm(math.hypot(float(ent["x2"]) - float(ent.get("cx", 0.0)), float(ent["y2"]) - float(ent.get("cy", 0.0))))
            ang0 = math.atan2(float(ent["y1"]) - float(ent.get("cy", 0.0)), float(ent["x1"]) - float(ent.get("cx", 0.0)))
        else:
            c = ent.get("center") or [0.0, 0.0]
            cx, cy = m_to_mm(ent.get("cx", c[0])), m_to_mm(ent.get("cy", c[1]))
            a = m_to_mm(ent.get("major", 0.0))
            b = m_to_mm(ent.get("minor", 0.0))
            ang0 = float(ent.get("angle", 0.0))
        if a <= 0.0 or b <= 0.0:
            return False, []
        ca, sa = math.cos(ang0), math.sin(ang0)
        pts = []
        for k in range(_CURVE_SAMPLES):
            t = 2.0 * math.pi * k / _CURVE_SAMPLES
            lx, ly = a * math.cos(t), b * math.sin(t)
            pts.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
        return True, pts

    if etype == "slot":
        if not all(k in ent for k in ("x1", "y1", "x2", "y2", "width")):
            return False, []
        x1, y1 = m_to_mm(ent["x1"]), m_to_mm(ent["y1"])
        x2, y2 = m_to_mm(ent["x2"]), m_to_mm(ent["y2"])
        r = m_to_mm(ent["width"]) * 0.5
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length <= 1e-9 or r <= 0.0:
            return False, []
        ang = math.atan2(dy, dx)
        a_cap1 = _sample_arc_points(x2, y2, r, ang - math.pi * 0.5, math.pi, 12)
        a_cap2 = _sample_arc_points(x1, y1, r, ang + math.pi * 0.5, math.pi, 12)
        return True, a_cap1 + a_cap2

    if etype == "line":
        if all(k in ent for k in ("x1", "y1", "x2", "y2")):
            p1 = (m_to_mm(ent["x1"]), m_to_mm(ent["y1"]))
            p2 = (m_to_mm(ent["x2"]), m_to_mm(ent["y2"]))
        else:
            s = ent.get("start") or ent.get("p1") or [0.0, 0.0]
            e = ent.get("end") or ent.get("p2") or [0.0, 0.0]
            p1 = (m_to_mm(s[0]), m_to_mm(s[1]))
            p2 = (m_to_mm(e[0]), m_to_mm(e[1]))
        return False, [p1, p2]

    if etype == "arc":
        if all(k in ent for k in ("cx", "cy", "x1", "y1", "x2", "y2")):
            cx, cy = m_to_mm(ent["cx"]), m_to_mm(ent["cy"])
            x1, y1 = m_to_mm(ent["x1"]), m_to_mm(ent["y1"])
            x2, y2 = m_to_mm(ent["x2"]), m_to_mm(ent["y2"])
            r = math.hypot(x1 - cx, y1 - cy)
            a1 = math.atan2(y1 - cy, x1 - cx)
            a2 = math.atan2(y2 - cy, x2 - cx)
            dir_val = int(ent.get("dir", 1))
            delta_ccw = (a2 - a1) % (2.0 * math.pi)
            sweep = delta_ccw if dir_val >= 0 else -((2.0 * math.pi - delta_ccw) % (2.0 * math.pi))
            if abs(sweep) <= 1e-9:
                sweep = 2.0 * math.pi if dir_val >= 0 else -2.0 * math.pi
            return False, _sample_arc_points(cx, cy, r, a1, sweep, 16)
        c = ent.get("center") or [0.0, 0.0]
        cx, cy = m_to_mm(c[0]), m_to_mm(c[1])
        r = m_to_mm(ent.get("radius", 0.0))
        a1 = float(ent.get("start_angle", 0.0))
        a2 = float(ent.get("end_angle", math.pi))
        return False, _sample_arc_points(cx, cy, r, a1, a2 - a1, 16)

    if etype == "arc_3point":
        if all(k in ent for k in ("x1", "y1", "xm", "ym", "x2", "y2")):
            p1 = (m_to_mm(ent["x1"]), m_to_mm(ent["y1"]))
            pm = (m_to_mm(ent["xm"]), m_to_mm(ent["ym"]))
            p2 = (m_to_mm(ent["x2"]), m_to_mm(ent["y2"]))
        else:
            s, m, e = ent["start"], ent["mid"], ent["end"]
            p1 = (m_to_mm(s[0]), m_to_mm(s[1]))
            pm = (m_to_mm(m[0]), m_to_mm(m[1]))
            p2 = (m_to_mm(e[0]), m_to_mm(e[1]))
        x1, y1 = p1
        xm, ym = pm
        x2, y2 = p2
        d = 2.0 * (x1 * (ym - y2) + xm * (y2 - y1) + x2 * (y1 - ym))
        if abs(d) <= 1e-9:
            return False, [p1, pm, p2]
        s1 = x1 * x1 + y1 * y1
        sm = xm * xm + ym * ym
        s2 = x2 * x2 + y2 * y2
        cx = (s1 * (ym - y2) + sm * (y2 - y1) + s2 * (y1 - ym)) / d
        cy = (s1 * (x2 - xm) + sm * (x1 - x2) + s2 * (xm - x1)) / d
        r = math.hypot(x1 - cx, y1 - cy)
        a1 = math.atan2(y1 - cy, x1 - cx)
        a2 = math.atan2(y2 - cy, x2 - cx)
        cross = (xm - x1) * (y2 - ym) - (ym - y1) * (x2 - xm)
        delta_ccw = (a2 - a1) % (2.0 * math.pi)
        sweep = delta_ccw if cross > 0.0 else -((2.0 * math.pi - delta_ccw) % (2.0 * math.pi))
        return False, _sample_arc_points(cx, cy, r, a1, sweep, 16)

    if etype == "spline":
        pts = _normalize_spline_pts_mm(
            ent.get("points") or ent.get("through_points") or ent.get("control_points")
        )
        is_closed = bool(ent.get("closed", False))
        if is_closed and len(pts) >= 3:
            if _dist2(pts[0], pts[-1]) <= _STITCH_TOL_MM:
                pts = pts[:-1]
            return True, pts
        return False, pts

    return False, []


def _stitch_open_entities(
    open_items: list[tuple[int, list[tuple[float, float]]]],
    tol_mm: float = _STITCH_TOL_MM,
) -> tuple[list[tuple[list[int], list[tuple[float, float]]]], list[int]]:
    """Stitch open polylines into closed loops within ``tol_mm``."""
    remaining = list(open_items)
    loops: list[tuple[list[int], list[tuple[float, float]]]] = []
    leftover: list[int] = []

    while remaining:
        seed_idx, seed_pts = remaining.pop(0)
        if len(seed_pts) < 2:
            leftover.append(seed_idx)
            continue
        chain_idxs = [seed_idx]
        chain_pts = list(seed_pts)
        progressed = True
        while progressed and _dist2(chain_pts[0], chain_pts[-1]) > tol_mm:
            progressed = False
            tail = chain_pts[-1]
            head = chain_pts[0]
            for pos, (cand_idx, cand_pts) in enumerate(remaining):
                if len(cand_pts) < 2:
                    continue
                if _dist2(tail, cand_pts[0]) <= tol_mm:
                    chain_pts.extend(cand_pts[1:])
                    chain_idxs.append(cand_idx)
                    remaining.pop(pos)
                    progressed = True
                    break
                if _dist2(tail, cand_pts[-1]) <= tol_mm:
                    chain_pts.extend(reversed(cand_pts[:-1]))
                    chain_idxs.append(cand_idx)
                    remaining.pop(pos)
                    progressed = True
                    break
                if _dist2(head, cand_pts[-1]) <= tol_mm:
                    chain_pts = list(cand_pts[:-1]) + chain_pts
                    chain_idxs.append(cand_idx)
                    remaining.pop(pos)
                    progressed = True
                    break
                if _dist2(head, cand_pts[0]) <= tol_mm:
                    chain_pts = list(reversed(cand_pts[1:])) + chain_pts
                    chain_idxs.append(cand_idx)
                    remaining.pop(pos)
                    progressed = True
                    break
        if len(chain_pts) >= 4 and _dist2(chain_pts[0], chain_pts[-1]) <= tol_mm:
            loops.append((chain_idxs, chain_pts[:-1]))
        else:
            leftover.extend(chain_idxs)

    return loops, leftover


def _loop_contains_loop(
    outer: list[tuple[float, float]],
    inner: list[tuple[float, float]],
) -> bool:
    return _point_in_polygon(_polygon_centroid(inner), outer)


def filter_sketch_for_region_anchors(
    sketch_node: dict[str, Any],
    raw_anchors: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(filtered_sketch_copy, metadata)`` honoring ``region_anchors[]``.

    Behavior:
      - ``< 2`` closed loops: pass-through (``applied=False``).
      - ``>= 2`` closed loops: pick the innermost positive loop containing each
        normalized anchor point (2D preferred, 3D ``center``/``near`` projected
        onto ``sketch.frame`` as fallback).
      - Direct (depth-1) nested inner loops inside a selected outer loop are
        preserved as holes when they match ``excluded_points_2d_mm`` (if given
        on that anchor), or automatically when no explicit exclusion list is
        provided and the inner loop does not contain another positive anchor.
      - ``construction: true`` entities are always preserved unchanged.
    """
    norm_anchors = _normalize_region_anchors(raw_anchors)
    if not norm_anchors:
        return sketch_node, {"applied": False, "reason": "no_valid_anchors"}

    profile = sketch_node.get("profile")
    if isinstance(profile, dict):
        entities = list(profile.get("entities") or [])
        profile_is_dict = True
    elif isinstance(profile, list):
        entities = list(profile)
        profile_is_dict = False
    else:
        return sketch_node, {"applied": False, "reason": "no_profile"}

    frame = sketch_node.get("frame") or (sketch_node.get("ref") or {}).get("frame")

    construction_idxs: list[int] = []
    closed_loops: list[tuple[list[int], list[tuple[float, float]]]] = []
    open_items: list[tuple[int, list[tuple[float, float]]]] = []

    for idx, ent in enumerate(entities):
        if not isinstance(ent, dict):
            continue
        if bool(ent.get("construction", False)):
            construction_idxs.append(idx)
            continue
        is_closed, pts = _extract_entity_geometry(ent)
        if is_closed and len(pts) >= 3:
            closed_loops.append(([idx], pts))
        elif len(pts) >= 2:
            open_items.append((idx, pts))

    stitched_loops, leftover_idxs = _stitch_open_entities(open_items)
    closed_loops.extend(stitched_loops)

    if len(closed_loops) < 2:
        return sketch_node, {
            "applied": False,
            "reason": "single_or_no_loop",
            "loop_count": len(closed_loops),
        }

    areas = [abs(_signed_area(poly)) for _idxs, poly in closed_loops]
    exact_areas = []
    for idxs, poly in closed_loops:
        ea = abs(_signed_area(poly))
        if len(idxs) == 1:
            e0 = entities[idxs[0]]
            ek = str(e0.get("kind") or e0.get("type") or "").lower()
            if ek == "circle":
                r_mm = m_to_mm(e0["diameter"]) * 0.5 if "diameter" in e0 else m_to_mm(e0.get("radius", 0.0))
                ea = math.pi * r_mm * r_mm
            elif ek == "rectangle" and "width" in e0 and "height" in e0:
                ea = m_to_mm(e0["width"]) * m_to_mm(e0["height"])
        exact_areas.append(ea)
    # Precompute loop containment hierarchy (direct parent for each loop).
    parents: list[int | None] = [None] * len(closed_loops)
    for i in range(len(closed_loops)):
        best_parent: int | None = None
        best_area = float("inf")
        for j in range(len(closed_loops)):
            if i == j or areas[j] <= areas[i] + 1e-9:
                continue
            if _loop_contains_loop(closed_loops[j][1], closed_loops[i][1]) and areas[j] < best_area:
                best_area = areas[j]
                best_parent = j
        parents[i] = best_parent

    selected_pos: set[int] = set()
    anchor_reports: list[dict[str, Any]] = []
    anchor_excl_map: dict[int, list[tuple[float, float]]] = {}

    for a in norm_anchors:
        pt2: list[float] | None = a.get("point_2d_mm")
        basis = a.get("selection_basis", "sketch_2d")
        if pt2 is None and a.get("fallback_3d_mm") is not None:
            pt2 = _project_3d_to_sketch_2d_mm(a["fallback_3d_mm"], frame)
            basis = "3d_projected"
        if pt2 is None:
            continue
        p = (float(pt2[0]), float(pt2[1]))
        containing = [
            li for li, (_idxs, poly) in enumerate(closed_loops)
            if _point_in_polygon(p, poly)
        ]
        if not containing:
            anchor_reports.append({
                "point_2d_mm": [round(p[0], 4), round(p[1], 4)],
                "selection_basis": basis,
                "matched_loop": None,
            })
            continue
        innermost = min(containing, key=lambda li: areas[li])
        selected_pos.add(innermost)
        excl_pts = [(float(ep[0]), float(ep[1])) for ep in (a.get("excluded_points_2d_mm") or [])]
        if excl_pts:
            anchor_excl_map.setdefault(innermost, []).extend(excl_pts)
        anchor_reports.append({
            "point_2d_mm": [round(p[0], 4), round(p[1], 4)],
            "selection_basis": basis,
            "matched_loop": innermost,
        })

    if not selected_pos:
        return sketch_node, {
            "applied": False,
            "reason": "no_loop_matched_anchors",
            "loop_count": len(closed_loops),
            "anchors": anchor_reports,
        }

    keep_loops: set[int] = set(selected_pos)
    excluded_holes: list[int] = []
    for outer_idx in sorted(selected_pos):
        direct_children = [ci for ci, pi in enumerate(parents) if pi == outer_idx]
        explicit_excl = anchor_excl_map.get(outer_idx)
        for ci in direct_children:
            if ci in selected_pos:
                continue
            if explicit_excl:
                if any(_point_in_polygon(ep, closed_loops[ci][1]) for ep in explicit_excl):
                    keep_loops.add(ci)
                    excluded_holes.append(ci)
            else:
                keep_loops.add(ci)
                excluded_holes.append(ci)

    keep_entity_idxs: set[int] = set(construction_idxs)
    for li in keep_loops:
        keep_entity_idxs.update(closed_loops[li][0])

    filtered_entities = [
        copy.deepcopy(entities[i])
        for i in range(len(entities))
        if i in keep_entity_idxs
    ]
    new_node = copy.deepcopy(sketch_node)
    if profile_is_dict:
        new_node["profile"]["entities"] = filtered_entities
    else:
        new_node["profile"] = filtered_entities

    dropped_loops = sorted(set(range(len(closed_loops))) - keep_loops)
    selected_area_mm2 = sum(exact_areas[li] for li in selected_pos) - sum(exact_areas[li] for li in excluded_holes)
    expected_area_mm2 = sum(
        float(a["expected_area_mm2"]) for a in norm_anchors if a.get("expected_area_mm2") is not None
    )
    area_rel_error: float | None = None
    if expected_area_mm2 > 0.0:
        area_rel_error = abs(selected_area_mm2 - expected_area_mm2) / expected_area_mm2
        if area_rel_error > 0.02:
            raise ArgumentRejected(
                f"Selected 2D region area ({selected_area_mm2:.4f} mm2) disagrees with "
                f"expected_area_m2 ({expected_area_mm2:.4f} mm2, rel_err={area_rel_error:.4f}).",
                code="REGION_ANCHOR_AREA_MISMATCH",
                stage="validate",
                modified=False,
            )
    return new_node, {
        "applied": True,
        "loop_count": len(closed_loops),
        "kept_loops": sorted(keep_loops),
        "selected_positive_loops": sorted(selected_pos),
        "kept_hole_loops": sorted(excluded_holes),
        "dropped_loops": dropped_loops,
        "dropped_entity_count": len(entities) - len(filtered_entities),
        "leftover_open_entity_count": len(leftover_idxs),
        "selected_area_mm2": round(selected_area_mm2, 6),
        "area_rel_error": area_rel_error,
        "anchors": anchor_reports,
    }
