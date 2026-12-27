"""Pure-math assembly BOM, mass/COG, and two-stage clearance/interference audit.

Zero COM dependency: callers may pass literal component records (with optional
``mesh_triangles`` for Stage 2 exact narrow-phase verification) for offline
evaluation, or ``AssemblyAuditMixin._assembly_audit`` populates records and
world-space meshes from the active CATProduct.
"""
from __future__ import annotations

import math
from typing import Any

from catia_mcp.results import ArgumentOutOfRange, ArgumentRejected

Vec3 = tuple[float, float, float]
Tri = tuple[Vec3, Vec3, Vec3]
Box3 = tuple[float, float, float, float, float, float]

_RAY_DIR: Vec3 = (1.0, 0.3713906763541037, 0.2194712119231854)


def _to_vec3(value: Any, label: str) -> list[float]:
    if isinstance(value, dict):
        if not all(k in value for k in ("x", "y", "z")):
            raise ArgumentRejected(f"{label} dict must contain x, y, z keys.")
        raw = [value["x"], value["y"], value["z"]]
    elif isinstance(value, (list, tuple)) and len(value) == 3:
        raw = list(value)
    else:
        raise ArgumentRejected(f"{label} must be a 3-element array or {{x,y,z}} dict.")
    out: list[float] = []
    for item in raw:
        try:
            num = float(item)
        except Exception as exc:  # noqa: BLE001
            raise ArgumentRejected(f"{label} entries must be finite numbers.") from exc
        if not math.isfinite(num):
            raise ArgumentOutOfRange(f"{label} entries must be finite numbers.")
        out.append(num)
    return out


def _normalize_box(box: dict[str, Any], label: str = "bbox") -> tuple[list[float], list[float]]:
    if not isinstance(box, dict) or "min" not in box or "max" not in box:
        raise ArgumentRejected(f"{label} must be a dict with 'min' and 'max'.")
    b_min = _to_vec3(box["min"], f"{label}.min")
    b_max = _to_vec3(box["max"], f"{label}.max")
    for idx, axis in enumerate(("x", "y", "z")):
        if b_min[idx] > b_max[idx]:
            raise ArgumentOutOfRange(
                f"{label}.min.{axis} ({b_min[idx]}) exceeds {label}.max.{axis} ({b_max[idx]})."
            )
    return b_min, b_max


def aabb_pair_clearance(
    box_a: dict[str, Any],
    box_b: dict[str, Any],
    *,
    touch_tol_mm: float = 0.05,
    clearance_threshold_mm: float = 1.0,
) -> dict[str, Any]:
    """Classify separation or envelope overlap between two axis-aligned boxes."""
    if touch_tol_mm < 0 or not math.isfinite(touch_tol_mm):
        raise ArgumentOutOfRange("touch_tol_mm must be a finite number >= 0.")
    if clearance_threshold_mm < 0 or not math.isfinite(clearance_threshold_mm):
        raise ArgumentOutOfRange("clearance_threshold_mm must be a finite number >= 0.")

    a_min, a_max = _normalize_box(box_a, "box_a")
    b_min, b_max = _normalize_box(box_b, "box_b")

    gaps = [max(a_min[i] - b_max[i], b_min[i] - a_max[i]) for i in range(3)]
    axis_gaps = {axis: round(gaps[i], 4) for i, axis in enumerate(("x", "y", "z"))}

    if gaps[0] < -touch_tol_mm and gaps[1] < -touch_tol_mm and gaps[2] < -touch_tol_mm:
        ov = [-gaps[i] for i in range(3)]
        return {
            "status": "overlap",
            "clearance_mm": round(-min(ov), 4),
            "axis_gaps_mm": axis_gaps,
            "overlap_mm": [round(v, 4) for v in ov],
            "overlap_volume_mm3": round(ov[0] * ov[1] * ov[2], 4),
        }

    dist = math.sqrt(sum(max(g, 0.0) ** 2 for g in gaps))
    if dist <= touch_tol_mm:
        status = "touching"
        clearance = 0.0
    elif dist <= clearance_threshold_mm:
        status = "near"
        clearance = round(dist, 4)
    else:
        status = "clear"
        clearance = round(dist, 4)
    return {
        "status": status,
        "clearance_mm": clearance,
        "axis_gaps_mm": axis_gaps,
        "overlap_mm": None,
        "overlap_volume_mm3": 0.0,
    }


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec3, s: float) -> Vec3:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _normalize_triangles(raw_tris: Any) -> list[Tri]:
    out: list[Tri] = []
    if not isinstance(raw_tris, (list, tuple)):
        return out
    for tri in raw_tris:
        if not isinstance(tri, (list, tuple)) or len(tri) != 3:
            continue
        pts: list[Vec3] = []
        valid = True
        for p in tri:
            if not isinstance(p, (list, tuple)) or len(p) != 3:
                valid = False
                break
            x, y, z = float(p[0]), float(p[1]), float(p[2])
            if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                valid = False
                break
            pts.append((x, y, z))
        if valid:
            out.append((pts[0], pts[1], pts[2]))
    return out


def _tri_box(t: Tri) -> Box3:
    a, b, c = t
    return (
        min(a[0], b[0], c[0]),
        min(a[1], b[1], c[1]),
        min(a[2], b[2], c[2]),
        max(a[0], b[0], c[0]),
        max(a[1], b[1], c[1]),
        max(a[2], b[2], c[2]),
    )


def _boxes_dist_sq(a: Box3, b: Box3) -> float:
    dx = max(0.0, a[0] - b[3], b[0] - a[3])
    dy = max(0.0, a[1] - b[4], b[1] - a[4])
    dz = max(0.0, a[2] - b[5], b[2] - a[5])
    return dx * dx + dy * dy + dz * dz


def _boxes_overlap(a: Box3, b: Box3, eps: float = 1e-6) -> bool:
    return (
        a[0] <= b[3] + eps
        and b[0] <= a[3] + eps
        and a[1] <= b[4] + eps
        and b[1] <= a[4] + eps
        and a[2] <= b[5] + eps
        and b[2] <= a[5] + eps
    )


def _point_triangle_dist_sq(p: Vec3, a: Vec3, b: Vec3, c: Vec3) -> float:
    """Exact squared distance from point ``p`` to triangle ``(a, b, c)`` (Ericson §5.1.5)."""
    ab = _sub(b, a)
    ac = _sub(c, a)
    ap = _sub(p, a)
    d1 = _dot(ab, ap)
    d2 = _dot(ac, ap)
    if d1 <= 0.0 and d2 <= 0.0:
        return _dot(ap, ap)

    bp = _sub(p, b)
    d3 = _dot(ab, bp)
    d4 = _dot(ac, bp)
    if d3 >= 0.0 and d4 <= d3:
        return _dot(bp, bp)

    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        v = d1 / (d1 - d3)
        diff = _sub(p, _add(a, _scale(ab, v)))
        return _dot(diff, diff)

    cp = _sub(p, c)
    d5 = _dot(ab, cp)
    d6 = _dot(ac, cp)
    if d6 >= 0.0 and d5 <= d6:
        return _dot(cp, cp)

    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        w = d2 / (d2 - d6)
        diff = _sub(p, _add(a, _scale(ac, w)))
        return _dot(diff, diff)

    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        diff = _sub(p, _add(b, _scale(_sub(c, b), w)))
        return _dot(diff, diff)

    denom = va + vb + vc
    if abs(denom) < 1e-18:
        return _dot(ap, ap)
    v = vb / denom
    w = vc / denom
    closest = _add(_add(a, _scale(ab, v)), _scale(ac, w))
    diff = _sub(p, closest)
    return _dot(diff, diff)


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


def _segment_segment_dist_sq(p1: Vec3, q1: Vec3, p2: Vec3, q2: Vec3) -> float:
    """Exact squared distance between 3D segments ``p1-q1`` and ``p2-q2``."""
    d1 = _sub(q1, p1)
    d2 = _sub(q2, p2)
    r = _sub(p1, p2)
    a = _dot(d1, d1)
    e = _dot(d2, d2)
    f = _dot(d2, r)
    eps = 1e-12
    if a <= eps and e <= eps:
        return _dot(r, r)
    if a <= eps:
        s = 0.0
        t = _clamp01(f / e)
    else:
        c = _dot(d1, r)
        if e <= eps:
            t = 0.0
            s = _clamp01(-c / a)
        else:
            b = _dot(d1, d2)
            denom = a * e - b * b
            s = _clamp01((b * f - c * e) / denom) if denom > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = _clamp01(-c / a)
            elif t > 1.0:
                t = 1.0
                s = _clamp01((b - c) / a)
    c1 = _add(p1, _scale(d1, s))
    c2 = _add(p2, _scale(d2, t))
    diff = _sub(c1, c2)
    return _dot(diff, diff)


def _segment_intersects_triangle(p0: Vec3, p1: Vec3, tri: Tri, eps: float = 1e-6) -> bool:
    """True when segment ``p0-p1`` strictly pierces triangle ``tri``."""
    a, b, c = tri
    seg = _sub(p1, p0)
    e1 = _sub(b, a)
    e2 = _sub(c, a)
    h = _cross(seg, e2)
    det = _dot(e1, h)
    if abs(det) < 1e-12:
        return False
    inv_det = 1.0 / det
    s = _sub(p0, a)
    u = inv_det * _dot(s, h)
    if u < eps or u > 1.0 - eps:
        return False
    q = _cross(s, e1)
    v = inv_det * _dot(seg, q)
    if v < eps or u + v > 1.0 - eps:
        return False
    t = inv_det * _dot(e2, q)
    return eps < t < 1.0 - eps


def _triangles_intersect(t1: Tri, t2: Tri, eps: float = 1e-6) -> bool:
    """True when two 3D triangles strictly cross each other."""
    e1 = ((t1[0], t1[1]), (t1[1], t1[2]), (t1[2], t1[0]))
    for p0, p1 in e1:
        if _segment_intersects_triangle(p0, p1, t2, eps=eps):
            return True
    e2 = ((t2[0], t2[1]), (t2[1], t2[2]), (t2[2], t2[0]))
    for p0, p1 in e2:
        if _segment_intersects_triangle(p0, p1, t1, eps=eps):
            return True
    return False


def _triangle_triangle_dist_sq(t1: Tri, t2: Tri) -> float:
    best = float("inf")
    for p in t1:
        d = _point_triangle_dist_sq(p, t2[0], t2[1], t2[2])
        if d < best:
            best = d
    for p in t2:
        d = _point_triangle_dist_sq(p, t1[0], t1[1], t1[2])
        if d < best:
            best = d
    e1 = ((t1[0], t1[1]), (t1[1], t1[2]), (t1[2], t1[0]))
    e2 = ((t2[0], t2[1]), (t2[1], t2[2]), (t2[2], t2[0]))
    for p1, q1 in e1:
        for p2, q2 in e2:
            d = _segment_segment_dist_sq(p1, q1, p2, q2)
            if d < best:
                best = d
    return best


def _ray_hits_triangle(origin: Vec3, direction: Vec3, tri: Tri) -> float | None:
    """Möller–Trumbore ray hit parameter ``t > 1e-6`` (or ``None``)."""
    a, b, c = tri
    e1 = _sub(b, a)
    e2 = _sub(c, a)
    h = _cross(direction, e2)
    det = _dot(e1, h)
    if abs(det) < 1e-12:
        return None
    inv_det = 1.0 / det
    s = _sub(origin, a)
    u = inv_det * _dot(s, h)
    if u < 0.0 or u > 1.0:
        return None
    q = _cross(s, e1)
    v = inv_det * _dot(direction, q)
    if v < 0.0 or u + v > 1.0:
        return None
    t = inv_det * _dot(e2, q)
    return t if t > 1e-6 else None


def point_in_closed_mesh(point: Vec3, triangles: list[Tri]) -> bool:
    """Odd-even ray parity test along an off-axis ray for a closed triangle mesh."""
    if not triangles:
        return False
    hits = 0
    for tri in triangles:
        if _ray_hits_triangle(point, _RAY_DIR, tri) is not None:
            hits += 1
    return (hits % 2) == 1


def _sample_centroids(tris: list[Tri], limit: int = 24) -> list[Vec3]:
    if not tris:
        return []
    step = max(1, len(tris) // limit)
    out: list[Vec3] = []
    for i in range(0, len(tris), step):
        a, b, c = tris[i]
        out.append(((a[0] + b[0] + c[0]) / 3.0, (a[1] + b[1] + c[1]) / 3.0, (a[2] + b[2] + c[2]) / 3.0))
        if len(out) >= limit:
            break
    return out


def _mesh_box(boxes: list[Box3]) -> Box3:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        min(b[2] for b in boxes),
        max(b[3] for b in boxes),
        max(b[4] for b in boxes),
        max(b[5] for b in boxes),
    )


def _point_inside_box(p: Vec3, b: Box3, eps: float = 1e-5) -> bool:
    return (
        b[0] + eps < p[0] < b[3] - eps
        and b[1] + eps < p[1] < b[4] - eps
        and b[2] + eps < p[2] < b[5] - eps
    )


def _point_to_mesh_dist_sq(p: Vec3, tris: list[Tri], boxes: list[Box3]) -> float:
    best = float("inf")
    for tri, bx in zip(tris, boxes):
        dx = max(0.0, bx[0] - p[0], p[0] - bx[3])
        dy = max(0.0, bx[1] - p[1], p[1] - bx[4])
        dz = max(0.0, bx[2] - p[2], p[2] - bx[5])
        if dx * dx + dy * dy + dz * dz >= best:
            continue
        d = _point_triangle_dist_sq(p, tri[0], tri[1], tri[2])
        if d < best:
            best = d
    return best


def _unique_vertices_in_box(tris: list[Tri], box: Box3, limit: int = 256) -> list[Vec3]:
    seen: set[tuple[int, int, int]] = set()
    out: list[Vec3] = []
    for tri in tris:
        for p in tri:
            if not _point_inside_box(p, box, eps=-1e-5):
                continue
            key = (round(p[0] * 1000.0), round(p[1] * 1000.0), round(p[2] * 1000.0))
            if key in seen:
                continue
            seen.add(key)
            out.append(p)
            if len(out) >= limit:
                return out
    return out


def _segment_triangle_pierce_depth(p0: Vec3, p1: Vec3, tri: Tri, eps: float = 1e-6) -> float:
    """Normal-projected penetration depth for a segment piercing a triangle."""
    a, b, c = tri
    seg = _sub(p1, p0)
    e1 = _sub(b, a)
    e2 = _sub(c, a)
    h = _cross(seg, e2)
    det = _dot(e1, h)
    if abs(det) < 1e-12:
        return 0.0
    inv_det = 1.0 / det
    s = _sub(p0, a)
    u = inv_det * _dot(s, h)
    if u < eps or u > 1.0 - eps:
        return 0.0
    q = _cross(s, e1)
    v = inv_det * _dot(seg, q)
    if v < eps or u + v > 1.0 - eps:
        return 0.0
    t = inv_det * _dot(e2, q)
    if not (eps < t < 1.0 - eps):
        return 0.0
    normal = _cross(e1, e2)
    nlen = math.sqrt(_dot(normal, normal))
    if nlen < 1e-12:
        return 0.0
    normal = _scale(normal, 1.0 / nlen)
    d0 = abs(_dot(_sub(p0, a), normal))
    d1 = abs(_dot(_sub(p1, a), normal))
    return min(d0, d1)


def _estimate_penetration_depth_mm(
    tris_a: list[Tri],
    boxes_a: list[Box3],
    whole_a: Box3,
    tris_b: list[Tri],
    boxes_b: list[Box3],
    whole_b: Box3,
    cand_a: list[int],
    cand_b: list[int],
) -> float:
    """Estimate max surface penetration depth (mm) between two interfering meshes."""
    best = 0.0
    # 1. Vertices & centroids of A inside closed mesh B -> distance to surface B.
    sub_a = [tris_a[i] for i in cand_a] if cand_a else tris_a
    pts_a = _unique_vertices_in_box(sub_a, whole_b) + _sample_centroids(sub_a, limit=64)
    for pt in pts_a:
        if _point_inside_box(pt, whole_b, eps=-1e-5) and point_in_closed_mesh(pt, tris_b):
            d = math.sqrt(max(0.0, _point_to_mesh_dist_sq(pt, tris_b, boxes_b)))
            if d > best:
                best = d
    # 2. Symmetrically, vertices & centroids of B inside closed mesh A.
    sub_b = [tris_b[i] for i in cand_b] if cand_b else tris_b
    pts_b = _unique_vertices_in_box(sub_b, whole_a) + _sample_centroids(sub_b, limit=64)
    for pt in pts_b:
        if _point_inside_box(pt, whole_a, eps=-1e-5) and point_in_closed_mesh(pt, tris_a):
            d = math.sqrt(max(0.0, _point_to_mesh_dist_sq(pt, tris_a, boxes_a)))
            if d > best:
                best = d
    if best > 1e-6:
        return best
    # 3. Fallback for thin crossed slabs with no vertex inside the opposing box.
    for ia in cand_a:
        ta, ba = tris_a[ia], boxes_a[ia]
        ea = ((ta[0], ta[1]), (ta[1], ta[2]), (ta[2], ta[0]))
        for ib in cand_b:
            bb = boxes_b[ib]
            if not _boxes_overlap(ba, bb, eps=1e-6):
                continue
            tb = tris_b[ib]
            for p0, p1 in ea:
                d = _segment_triangle_pierce_depth(p0, p1, tb)
                if d > best:
                    best = d
            eb = ((tb[0], tb[1]), (tb[1], tb[2]), (tb[2], tb[0]))
            for p0, p1 in eb:
                d = _segment_triangle_pierce_depth(p0, p1, ta)
                if d > best:
                    best = d
    return best


def mesh_pair_clearance(
    raw_tris_a: Any,
    raw_tris_b: Any,
    *,
    touch_tol_mm: float = 0.05,
    clearance_threshold_mm: float = 1.0,
    interference_tol_mm: float = 0.05,
) -> dict[str, Any]:
    """Exact Stage 2 narrow-phase distance, penetration depth, and fit check."""
    tris_a = _normalize_triangles(raw_tris_a)
    tris_b = _normalize_triangles(raw_tris_b)
    if not tris_a or not tris_b:
        return {
            "status": "unverified",
            "exact_clearance_mm": None,
            "penetration_depth_mm": 0.0,
            "penetrating": False,
            "method": "mesh_exact",
            "triangles_checked": 0,
        }

    boxes_a = [_tri_box(t) for t in tris_a]
    boxes_b = [_tri_box(t) for t in tris_b]
    whole_a = _mesh_box(boxes_a)
    whole_b = _mesh_box(boxes_b)

    # 1. Check strict triangle-triangle crossing on overlapping triangle AABBs.
    checked = 0
    if _boxes_overlap(whole_a, whole_b, eps=1e-5):
        cand_a = [idx for idx, bx in enumerate(boxes_a) if _boxes_overlap(bx, whole_b, eps=1e-5)]
        cand_b = [idx for idx, bx in enumerate(boxes_b) if _boxes_overlap(bx, whole_a, eps=1e-5)]
        for ia in cand_a:
            ta, ba = tris_a[ia], boxes_a[ia]
            for ib in cand_b:
                bb = boxes_b[ib]
                if not _boxes_overlap(ba, bb, eps=1e-6):
                    continue
                checked += 1
                if _triangles_intersect(ta, tris_b[ib]):
                    pen = _estimate_penetration_depth_mm(
                        tris_a, boxes_a, whole_a,
                        tris_b, boxes_b, whole_b,
                        cand_a, cand_b,
                    )
                    if interference_tol_mm > 0.0 and pen <= interference_tol_mm:
                        return {
                            "status": "nominal_fit",
                            "exact_clearance_mm": 0.0,
                            "penetration_depth_mm": round(pen, 4),
                            "penetrating": False,
                            "method": "mesh_exact",
                            "reason": "nominal_fit_within_tol",
                            "triangles_checked": checked,
                        }
                    return {
                        "status": "true_interference",
                        "exact_clearance_mm": 0.0,
                        "penetration_depth_mm": round(pen, 4),
                        "penetrating": True,
                        "method": "mesh_exact",
                        "reason": "triangle_crossing",
                        "triangles_checked": checked,
                    }

        # 2. Check enclosure (one solid sitting strictly inside another, no surface crossing).
        for pt in _sample_centroids(tris_a):
            if not _point_inside_box(pt, whole_b):
                continue
            if _point_to_mesh_dist_sq(pt, tris_b, boxes_b) > 1e-4 and point_in_closed_mesh(pt, tris_b):
                pen = _estimate_penetration_depth_mm(
                    tris_a, boxes_a, whole_a,
                    tris_b, boxes_b, whole_b,
                    cand_a, cand_b,
                )
                if interference_tol_mm > 0.0 and pen <= interference_tol_mm:
                    return {
                        "status": "nominal_fit",
                        "exact_clearance_mm": 0.0,
                        "penetration_depth_mm": round(pen, 4),
                        "penetrating": False,
                        "method": "mesh_exact",
                        "reason": "nominal_fit_within_tol",
                        "triangles_checked": checked,
                    }
                return {
                    "status": "true_interference",
                    "exact_clearance_mm": 0.0,
                    "penetration_depth_mm": round(pen, 4),
                    "penetrating": True,
                    "method": "mesh_exact",
                    "reason": "enclosed_a_in_b",
                    "triangles_checked": checked,
                }
        for pt in _sample_centroids(tris_b):
            if not _point_inside_box(pt, whole_a):
                continue
            if _point_to_mesh_dist_sq(pt, tris_a, boxes_a) > 1e-4 and point_in_closed_mesh(pt, tris_a):
                pen = _estimate_penetration_depth_mm(
                    tris_a, boxes_a, whole_a,
                    tris_b, boxes_b, whole_b,
                    cand_a, cand_b,
                )
                if interference_tol_mm > 0.0 and pen <= interference_tol_mm:
                    return {
                        "status": "nominal_fit",
                        "exact_clearance_mm": 0.0,
                        "penetration_depth_mm": round(pen, 4),
                        "penetrating": False,
                        "method": "mesh_exact",
                        "reason": "nominal_fit_within_tol",
                        "triangles_checked": checked,
                    }
                return {
                    "status": "true_interference",
                    "exact_clearance_mm": 0.0,
                    "penetration_depth_mm": round(pen, 4),
                    "penetrating": True,
                    "method": "mesh_exact",
                    "reason": "enclosed_b_in_a",
                    "triangles_checked": checked,
                }

    # 3. Compute exact minimum distance with AABB lower-bound pruning.
    order_a = sorted(range(len(tris_a)), key=lambda i: _boxes_dist_sq(boxes_a[i], whole_b))
    order_b = sorted(range(len(tris_b)), key=lambda i: _boxes_dist_sq(boxes_b[i], whole_a))
    best_sq = float("inf")
    for ia in order_a:
        ba = boxes_a[ia]
        if _boxes_dist_sq(ba, whole_b) >= best_sq:
            break
        ta = tris_a[ia]
        for ib in order_b:
            bb = boxes_b[ib]
            if _boxes_dist_sq(ba, bb) >= best_sq:
                continue
            d_sq = _triangle_triangle_dist_sq(ta, tris_b[ib])
            if d_sq < best_sq:
                best_sq = d_sq
                if best_sq <= 1e-12:
                    break
        if best_sq <= 1e-12:
            break

    min_dist = math.sqrt(max(0.0, best_sq))
    if min_dist <= touch_tol_mm:
        status = "contact"
    elif min_dist <= clearance_threshold_mm:
        status = "near"
    else:
        status = "clear"
    return {
        "status": status,
        "exact_clearance_mm": round(min_dist, 4),
        "penetration_depth_mm": 0.0,
        "penetrating": False,
        "method": "mesh_exact",
        "triangles_checked": checked,
    }


def _optional_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except Exception:  # noqa: BLE001
        return None
    return num if math.isfinite(num) else None


def audit_assembly_records(
    components: list[dict[str, Any]],
    *,
    clearance_threshold_mm: float = 1.0,
    touch_tol_mm: float = 0.05,
    interference_tol_mm: float = 0.05,
    include_clearance: bool = True,
    verify_overlaps: bool = True,
    max_pairs: int = 500,
) -> dict[str, Any]:
    """Compute BOM, totals/COG, Sweep-and-Prune AABB clearance, and Stage 2 mesh check."""
    if not isinstance(components, list):
        raise ArgumentRejected("components must be a list of component records.")
    if clearance_threshold_mm < 0 or not math.isfinite(clearance_threshold_mm):
        raise ArgumentOutOfRange("clearance_threshold_mm must be >= 0.")
    if touch_tol_mm < 0 or not math.isfinite(touch_tol_mm):
        raise ArgumentOutOfRange("touch_tol_mm must be >= 0.")
    if interference_tol_mm < 0 or not math.isfinite(interference_tol_mm):
        raise ArgumentOutOfRange("interference_tol_mm must be >= 0.")
    if max_pairs < 1:
        raise ArgumentOutOfRange("max_pairs must be >= 1.")

    bom_groups: dict[str, dict[str, Any]] = {}
    total_vol = 0.0
    total_area = 0.0
    has_area = False
    measured_vol_count = 0
    total_mass = 0.0
    mass_count = 0

    mass_cog_w = 0.0
    mass_cog_acc = [0.0, 0.0, 0.0]
    vol_cog_w = 0.0
    vol_cog_acc = [0.0, 0.0, 0.0]

    bounded: list[tuple[str, dict[str, Any], Any]] = []
    unmeasured_instances = 0

    for idx, comp in enumerate(components, start=1):
        if not isinstance(comp, dict):
            raise ArgumentRejected(f"components[{idx - 1}] must be an object.")
        name = str(comp.get("name") or comp.get("path") or comp.get("component") or f"component_{idx}")
        part_number = str(comp.get("part_number") or comp.get("component") or name)
        vol = _optional_float(comp.get("volume_mm3"))
        area = _optional_float(comp.get("area_mm2"))
        mass = _optional_float(comp.get("mass_kg"))
        cog_raw = comp.get("center_of_gravity_mm")
        cog = (
            _to_vec3(cog_raw, f"components[{idx - 1}].center_of_gravity_mm")
            if cog_raw is not None
            else None
        )

        grp = bom_groups.setdefault(
            part_number,
            {
                "part_number": part_number,
                "quantity": 0,
                "instances": [],
                "unit_volume_mm3": None,
                "total_volume_mm3": None,
                "unit_mass_kg": None,
                "total_mass_kg": None,
            },
        )
        grp["quantity"] += 1
        grp["instances"].append(name)

        if vol is not None:
            measured_vol_count += 1
            total_vol += vol
            if grp["unit_volume_mm3"] is None:
                grp["unit_volume_mm3"] = round(vol, 4)
            grp["total_volume_mm3"] = round((grp["total_volume_mm3"] or 0.0) + vol, 4)
            if cog is not None and vol > 0:
                vol_cog_w += vol
                for i in range(3):
                    vol_cog_acc[i] += cog[i] * vol

        if area is not None:
            has_area = True
            total_area += area

        if mass is not None:
            mass_count += 1
            total_mass += mass
            if grp["unit_mass_kg"] is None:
                grp["unit_mass_kg"] = round(mass, 6)
            grp["total_mass_kg"] = round((grp["total_mass_kg"] or 0.0) + mass, 6)
            if cog is not None and mass > 0:
                mass_cog_w += mass
                for i in range(3):
                    mass_cog_acc[i] += cog[i] * mass

        box = comp.get("bbox")
        if include_clearance:
            if isinstance(box, dict) and "min" in box and "max" in box:
                _normalize_box(box, f"components[{idx - 1}].bbox")
                bounded.append((name, box, comp.get("mesh_triangles")))
            else:
                unmeasured_instances += 1

    bom = [bom_groups[k] for k in sorted(bom_groups)]

    cog_out: dict[str, float] | None = None
    cog_basis: str | None = None
    if measured_vol_count > 0 and mass_count == measured_vol_count and mass_cog_w > 0:
        cog_out = {axis: round(mass_cog_acc[i] / mass_cog_w, 4) for i, axis in enumerate(("x", "y", "z"))}
        cog_basis = "mass_weighted"
    elif vol_cog_w > 0:
        cog_out = {axis: round(vol_cog_acc[i] / vol_cog_w, 4) for i, axis in enumerate(("x", "y", "z"))}
        cog_basis = "volume_weighted"

    totals: dict[str, Any] = {
        "instance_count": len(components),
        "unique_parts": len(bom),
        "measured_volume_instances": measured_vol_count,
        "total_volume_mm3": round(total_vol, 4) if measured_vol_count > 0 else None,
        "total_area_mm2": round(total_area, 4) if has_area else None,
        "total_mass_kg": round(total_mass, 6) if mass_count > 0 else None,
        "center_of_gravity_mm": cog_out,
        "cog_basis": cog_basis,
    }

    overlaps = 0
    true_interferences = 0
    nominal_fits = 0
    aabb_fp_eliminated = 0
    contacts = 0
    touching = 0
    near = 0
    clear = 0
    pairs_checked = 0
    candidate_pairs_evaluated = 0
    pairs_truncated = False
    narrowphase_used = False
    issues: list[dict[str, Any]] = []

    if include_clearance and len(bounded) >= 2:
        # 1D Sweep-and-Prune along the widest-spread axis to avoid O(N^2) work on large assemblies.
        norm_boxes = [_normalize_box(b, "bbox") for _nm, b, _tr in bounded]
        spreads = [
            max(nb[1][ax] for nb in norm_boxes) - min(nb[0][ax] for nb in norm_boxes)
            for ax in range(3)
        ]
        sweep_axis = max(range(3), key=lambda ax: spreads[ax])
        order = sorted(range(len(bounded)), key=lambda idx: norm_boxes[idx][0][sweep_axis])
        gap_cutoff = clearance_threshold_mm + touch_tol_mm
        n_bounded = len(order)

        for pos_i in range(n_bounded):
            i = order[pos_i]
            name_a, box_a, tris_a = bounded[i]
            a_max_s = norm_boxes[i][1][sweep_axis]
            for pos_j in range(pos_i + 1, n_bounded):
                j = order[pos_j]
                if norm_boxes[j][0][sweep_axis] > a_max_s + gap_cutoff:
                    skipped_clear = n_bounded - pos_j
                    clear += skipped_clear
                    pairs_checked += skipped_clear
                    break
                if candidate_pairs_evaluated >= max_pairs:
                    pairs_truncated = True
                    break
                candidate_pairs_evaluated += 1
                name_b, box_b, tris_b = bounded[j]
                res = aabb_pair_clearance(
                    box_a,
                    box_b,
                    touch_tol_mm=touch_tol_mm,
                    clearance_threshold_mm=clearance_threshold_mm,
                )
                pairs_checked += 1
                broad_status = res["status"]
                if verify_overlaps and broad_status in ("overlap", "touching", "near") and tris_a and tris_b:
                    narrow = mesh_pair_clearance(
                        tris_a,
                        tris_b,
                        touch_tol_mm=touch_tol_mm,
                        clearance_threshold_mm=clearance_threshold_mm,
                        interference_tol_mm=interference_tol_mm,
                    )
                    if narrow["status"] != "unverified":
                        narrowphase_used = True
                        res["broadphase_status"] = broad_status
                        res["narrowphase_method"] = narrow["method"]
                        res["exact_clearance_mm"] = narrow["exact_clearance_mm"]
                        res["penetration_depth_mm"] = narrow["penetration_depth_mm"]
                        res["penetrating"] = narrow["penetrating"]
                        ns = narrow["status"]
                        if ns == "true_interference":
                            res["status"] = "true_interference"
                            res["clearance_mm"] = 0.0
                            true_interferences += 1
                            issues.append({"pair": [name_a, name_b], **res})
                        elif ns == "nominal_fit":
                            res["status"] = "nominal_fit"
                            res["clearance_mm"] = 0.0
                            nominal_fits += 1
                            issues.append({"pair": [name_a, name_b], **res})
                        elif ns == "contact":
                            res["status"] = "contact"
                            res["clearance_mm"] = narrow["exact_clearance_mm"]
                            contacts += 1
                            touching += 1
                            if broad_status == "overlap":
                                res["aabb_false_positive"] = True
                                res["narrowphase_status"] = "aabb_only_overlap"
                                aabb_fp_eliminated += 1
                            issues.append({"pair": [name_a, name_b], **res})
                        elif ns == "near":
                            res["status"] = "near"
                            res["clearance_mm"] = narrow["exact_clearance_mm"]
                            near += 1
                            if broad_status == "overlap":
                                res["aabb_false_positive"] = True
                                res["narrowphase_status"] = "aabb_only_overlap"
                                aabb_fp_eliminated += 1
                            issues.append({"pair": [name_a, name_b], **res})
                        else:
                            res["status"] = "clear"
                            res["clearance_mm"] = narrow["exact_clearance_mm"]
                            clear += 1
                            if broad_status == "overlap":
                                res["aabb_false_positive"] = True
                                res["narrowphase_status"] = "aabb_only_overlap"
                                aabb_fp_eliminated += 1
                        continue

                if broad_status == "overlap":
                    overlaps += 1
                    issues.append({"pair": [name_a, name_b], **res})
                elif broad_status == "touching":
                    touching += 1
                elif broad_status == "near":
                    near += 1
                    issues.append({"pair": [name_a, name_b], **res})
                else:
                    clear += 1
            if pairs_truncated:
                break

    _rank = {"true_interference": 0, "overlap": 1, "nominal_fit": 2, "contact": 3, "near": 4}
    issues.sort(
        key=lambda item: (
            _rank.get(item["status"], 9),
            -(item.get("penetration_depth_mm") or 0.0)
            if item["status"] in ("true_interference", "nominal_fit")
            else (
                -(item.get("overlap_volume_mm3") or 0.0)
                if item["status"] == "overlap"
                else (item.get("clearance_mm") or 0.0)
            ),
        )
    )

    if true_interferences > 0:
        verdict = "TRUE_INTERFERENCE"
    elif overlaps > 0:
        verdict = "INTERFERENCE_SUSPECTED"
    elif include_clearance and unmeasured_instances > 0:
        verdict = "INCOMPLETE"
    elif near > 0:
        verdict = "NEAR_CLEARANCE"
    elif nominal_fits > 0:
        verdict = "NOMINAL_FIT"
    elif contacts > 0:
        verdict = "CONTACT"
    else:
        verdict = "CLEAR"

    return {
        "verdict": verdict,
        "bom": bom,
        "totals": totals,
        "clearance_summary": {
            "method": "two_stage_aabb_mesh" if narrowphase_used else "aabb_envelope",
            "broadphase_algorithm": "sweep_and_prune",
            "included": bool(include_clearance),
            "verify_overlaps": bool(verify_overlaps),
            "pairs_checked": pairs_checked,
            "candidate_pairs_evaluated": candidate_pairs_evaluated,
            "overlaps": overlaps,
            "true_interferences": true_interferences,
            "nominal_fits": nominal_fits,
            "aabb_false_positives_eliminated": aabb_fp_eliminated,
            "contacts": contacts,
            "touching": touching,
            "near": near,
            "clear": clear,
            "unmeasured_instances": unmeasured_instances,
            "pairs_truncated": pairs_truncated,
            "clearance_threshold_mm": clearance_threshold_mm,
            "touch_tol_mm": touch_tol_mm,
            "interference_tol_mm": interference_tol_mm,
        },
        "issues": issues,
    }


def render_assembly_audit_markdown(report: dict[str, Any]) -> str:
    """Render an assembly audit report dict as clean Markdown."""
    totals = report.get("totals") or {}
    cs = report.get("clearance_summary") or {}
    cog = totals.get("center_of_gravity_mm")
    cog_str = (
        f"({cog['x']}, {cog['y']}, {cog['z']}) mm [{totals.get('cog_basis')}]"
        if isinstance(cog, dict)
        else "N/A"
    )
    lines = [
        "# Assembly Audit Report",
        "",
        f"- **Verdict**: `{report.get('verdict', 'UNKNOWN')}`",
        f"- **Document**: `{report.get('document') or report.get('source') or 'unknown'}`",
        f"- **Instances / Unique Parts**: `{totals.get('instance_count', 0)}` / `{totals.get('unique_parts', 0)}`",
        f"- **Total Volume**: `{totals.get('total_volume_mm3')}` mm³",
        f"- **Total Area**: `{totals.get('total_area_mm2')}` mm²",
        f"- **Total Mass**: `{totals.get('total_mass_kg')}` kg",
        f"- **Center of Gravity**: {cog_str}",
        f"- **Clearance Method**: `{cs.get('method', 'aabb_envelope')}`",
        (
            f"- **Summary**: pairs={cs.get('pairs_checked', 0)}, "
            f"candidates={cs.get('candidate_pairs_evaluated', cs.get('pairs_checked', 0))}, "
            f"true_interferences={cs.get('true_interferences', 0)}, "
            f"nominal_fits={cs.get('nominal_fits', 0)}, "
            f"unverified_overlaps={cs.get('overlaps', 0)}, "
            f"aabb_fp_eliminated={cs.get('aabb_false_positives_eliminated', 0)}, "
            f"contacts={cs.get('contacts', 0)}, near={cs.get('near', 0)}, clear={cs.get('clear', 0)}"
        ),
        "",
        "## BOM",
        "",
        "| Part Number | Qty | Unit Vol (mm³) | Total Vol (mm³) | Instances |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for row in report.get("bom") or []:
        inst = ", ".join(str(x) for x in (row.get("instances") or []))
        lines.append(
            f"| `{row.get('part_number')}` | {row.get('quantity')} | "
            f"{row.get('unit_volume_mm3')} | {row.get('total_volume_mm3')} | {inst} |"
        )
    issues = report.get("issues") or []
    lines.extend(["", "## Clearance & Interference Findings", ""])
    if not issues:
        lines.append("No clearance or interference issues reported.")
    else:
        lines.extend([
            "| Pair | Status | Broadphase | Clearance (mm) | Penetration (mm) | Penetrating |",
            "| --- | --- | --- | ---: | ---: | :---: |",
        ])
        for item in issues:
            pair = " vs ".join(str(x) for x in (item.get("pair") or []))
            lines.append(
                f"| `{pair}` | `{item.get('status')}` | `{item.get('broadphase_status', item.get('status'))}` | "
                f"{item.get('clearance_mm')} | {item.get('penetration_depth_mm', 0.0)} | "
                f"{item.get('penetrating', False)} |"
            )
    return "\n".join(lines) + "\n"
