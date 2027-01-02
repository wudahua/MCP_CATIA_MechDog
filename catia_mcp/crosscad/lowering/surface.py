# -*- coding: utf-8 -*-
"""Profile 1.2 primitive & surface node lowering (box, surface_planar, surface_cut)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.profile_gate import CONTINUITY_KEYS, requests_uncalibrated_continuity
from catia_mcp.crosscad.units import (
    _cross,
    _dot,
    _norm,
    m_to_mm,
    rad_to_deg,
    resolve_extrude_direction,
    vec_m_to_mm,
)
from catia_mcp.results import ArgumentRejected

_CANONICAL_PLANES = (
    ("xy", (0.0, 0.0, 1.0), 2),
    ("yz", (1.0, 0.0, 0.0), 0),
    ("zx", (0.0, 1.0, 0.0), 1),
)


def _axis_letter(vec: list[float] | tuple[float, ...], default: str = "y") -> str:
    if len(vec) >= 3:
        ax = [(abs(float(vec[0])), "x"), (abs(float(vec[1])), "y"), (abs(float(vec[2])), "z")]
        mag, name = max(ax)
        if mag > 0.9:
            return name
    return default


def lower_base_brep(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.5 ``base_brep`` (Node #41, RFC-004 P1-3) to ``_catia_base_brep``."""
    nid = str(node["id"])
    args: dict[str, Any] = {
        "step_file": str(node["step_file"]),
        "step_sha256": str(node["step_sha256"]),
        "step_units": str(node.get("step_units") or "millimeters"),
        "body_count": int(node.get("body_count") or 1),
    }
    if isinstance(node.get("frame_anchor"), dict):
        args["frame_anchor"] = dict(node["frame_anchor"])
    return [{"id": nid, "node_id": nid, "tool": "_catia_base_brep", "args": args, "expect": {}}]


def lower_box(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``box`` (meters -> mm) to sketch + rectangle + pad.

    Honors CrossCAD-IR ``spec/UNITS_AND_FRAMES.md`` §2.1:
      * Explicit ``frame`` takes precedence.
      * Otherwise ``ref: {datum, offset?}`` selects ``front`` (+Z, default),
        ``top`` (+Y), or ``right`` (+X).
      * Omitting ``ref`` / ``ref.datum`` defaults to ``front`` (XY plane,
        centered in XY, extruded ``+Z`` from ``0`` to ``height``).
    """
    nid = str(node["id"])
    w_mm = m_to_mm(float(node["width"]))
    d_mm = m_to_mm(float(node["depth"]))
    h_mm = m_to_mm(float(node["height"]))

    frame = node.get("frame")
    ref = node.get("ref") if isinstance(node.get("ref"), dict) else None
    if isinstance(frame, dict):
        origin_mm = vec_m_to_mm(frame["origin"])
        u_vec = [float(x) for x in frame["xdir"]]
        v_vec = [float(x) for x in frame["ydir"]]
    elif ref and ref.get("datum"):
        datum = str(ref["datum"]).strip().lower()
        off_mm = m_to_mm(float(ref.get("offset", 0.0) or 0.0))
        if datum == "top":
            origin_mm = [0.0, off_mm, 0.0]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 0.0, -1.0]
        elif datum == "right":
            origin_mm = [off_mm, 0.0, 0.0]
            u_vec = [0.0, 1.0, 0.0]
            v_vec = [0.0, 0.0, 1.0]
        else:  # "front" (default)
            origin_mm = [0.0, 0.0, off_mm]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 1.0, 0.0]
    else:
        raw_origin = node.get("origin") or node.get("center") or [0.0, 0.0, 0.0]
        origin_mm = vec_m_to_mm(raw_origin)
        u_vec = [1.0, 0.0, 0.0]
        v_vec = [0.0, 1.0, 0.0]

    hw = w_mm * 0.5
    hd = d_mm * 0.5
    sk_name = f"{nid}_sketch"
    return [
        {
            "id": f"{nid}_sk_create",
            "node_id": nid,
            "tool": "catia_create_sketch",
            "args": {
                "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                "name": sk_name,
            },
            "expect": {},
        },
        {
            "id": f"{nid}_rect",
            "node_id": nid,
            "tool": "catia_sketch_rectangle",
            "args": {"x1": -hw, "y1": -hd, "x2": hw, "y2": hd},
            "expect": {},
        },
        {
            "id": f"{nid}_sk_close",
            "node_id": nid,
            "tool": "catia_close_sketch",
            "args": {},
            "expect": {},
        },
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_pad",
            "args": {
                "sketch_name": sk_name,
                "height": h_mm,
                "direction": "normal",
                "auto_flip": False,
            },
            "expect": {},
        },
    ]


def _resolve_surface_revolve_axis(
    raw_axis: Any,
    sketch_id: str,
    nid: str,
    angle1_deg: float,
    angle2_deg: float,
    ctx: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    """Resolve ``surface_revolve.axis`` (PR #49 2D segment dict or legacy string/omitted)."""
    if raw_axis is None or (isinstance(raw_axis, str) and not raw_axis.strip()):
        frame = (ctx.get("sketch_frames") or {}).get(sketch_id) or {}
        return [], _axis_letter(frame.get("ydir") or [0.0, 1.0, 0.0], default="y")

    if isinstance(raw_axis, dict):
        if not all(k in raw_axis for k in ("x1", "y1", "x2", "y2")):
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis object must specify x1, y1, x2, y2.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        try:
            x1 = float(raw_axis["x1"])
            y1 = float(raw_axis["y1"])
            x2 = float(raw_axis["x2"])
            y2 = float(raw_axis["y2"])
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis endpoints must be numeric.",
                code="BAD_ARGUMENT",
                stage="validate",
            ) from exc
        if math.hypot(x2 - x1, y2 - y1) <= 1e-12:
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis segment endpoints must not coincide.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        frame = (ctx.get("sketch_frames") or {}).get(sketch_id)
        if isinstance(frame, dict) and all(k in frame for k in ("origin", "xdir", "ydir")):
            origin_mm = vec_m_to_mm(frame["origin"])
            u_vec = [float(c) for c in frame["xdir"]]
            v_vec = [float(c) for c in frame["ydir"]]
        else:
            origin_mm = [0.0, 0.0, 0.0]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 1.0, 0.0]

        x1_mm, y1_mm = m_to_mm(x1), m_to_mm(y1)
        x2_mm, y2_mm = m_to_mm(x2), m_to_mm(y2)
        p1_mm = [round(origin_mm[i] + x1_mm * u_vec[i] + y1_mm * v_vec[i], 9) for i in range(3)]
        p2_mm = [round(origin_mm[i] + x2_mm * u_vec[i] + y2_mm * v_vec[i], 9) for i in range(3)]

        d_vec = _norm([p2_mm[i] - p1_mm[i] for i in range(3)])
        cross_od = _cross(p1_mm, d_vec)
        dist_origin = math.sqrt(sum(c * c for c in cross_od))
        is_full_turn = abs(angle1_deg + angle2_deg - 360.0) <= 1e-4
        if dist_origin <= 1e-6:
            for idx, letter in ((0, "x"), (1, "y"), (2, "z")):
                if d_vec[idx] > 0.999999 or (is_full_turn and abs(d_vec[idx]) > 0.999999):
                    return [], letter

        line_name = f"{nid}_axis"
        line_step = {
            "id": line_name,
            "node_id": nid,
            "tool": "catia_gsd_line",
            "args": {"point1": p1_mm, "point2": p2_mm, "name": line_name},
            "expect": {},
        }
        return [line_step], line_name

    if isinstance(raw_axis, str):
        return [], raw_axis.strip()

    raise ArgumentRejected(
        f"surface_revolve node {nid!r} axis must be an {{x1, y1, x2, y2}} object or string.",
        code="BAD_ARGUMENT",
        stage="validate",
    )


def lower_surface_revolve(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.1/1.3 ``surface_revolve`` to ``catia_gsd_revolve``."""
    nid = str(node["id"])
    sketch = str(node.get("sketch") or "")
    if not sketch:
        raise ArgumentRejected(
            f"surface_revolve node {nid!r} missing required 'sketch' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    angle1_deg = round(rad_to_deg(float(node.get("angle", 2.0 * math.pi))), 6)
    angle2_deg = round(rad_to_deg(float(node.get("angle2", 0.0))), 6)
    pre_steps, axis_ref = _resolve_surface_revolve_axis(
        node.get("axis"), sketch, nid, angle1_deg, angle2_deg, ctx
    )
    return pre_steps + [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_revolve",
            "args": {
                "profile": sketch,
                "axis": axis_ref,
                "angle1": angle1_deg,
                "angle2": angle2_deg,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_sweep(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``sweep`` (boss via GSD sweep + CloseSurface or solid tube; cut via sweep_cut)."""
    nid = str(node["id"])
    path = str(node.get("path") or "")
    if not path:
        raise ArgumentRejected(
            f"sweep node {nid!r} missing required 'path' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    op = str(node.get("operation", "boss")).strip().lower()
    sketch = node.get("sketch")
    circ_d = node.get("circular_diameter")

    if op == "cut":
        if not sketch:
            raise ArgumentRejected(
                f"sweep cut node {nid!r} requires a 'sketch' profile reference.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_sweep_cut",
                "args": {"profile": str(sketch), "guide": path},
                "expect": {},
            }
        ]

    if circ_d is not None:
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_solid_tube",
                "args": {"curve": path, "radius": m_to_mm(float(circ_d)) * 0.5, "name": nid},
                "expect": {},
            }
        ]

    if not sketch:
        raise ArgumentRejected(
            f"sweep boss node {nid!r} requires either 'sketch' or 'circular_diameter'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    surf_name = f"{nid}_surf"
    return [
        {
            "id": surf_name,
            "node_id": nid,
            "tool": "catia_gsd_sweep",
            "args": {"profile": str(sketch), "guide": path, "name": surf_name},
            "expect": {},
        },
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_close_surface",
            "args": {"surface": surf_name},
            "expect": {},
        },
    ]


def _point_in_polygon_2d(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon check for a simple 2D polygon."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    x0, y0 = poly[-1]
    for x1, y1 in poly:
        if (y1 > y) != (y0 > y):
            x_int = (x0 - x1) * (y - y1) / (y0 - y1) + x1
            if x < x_int:
                inside = not inside
        x0, y0 = x1, y1
    return inside


def _min_dist_to_poly_edges_2d(x: float, y: float, poly: list[tuple[float, float]]) -> float:
    """Minimum Euclidean distance from ``(x, y)`` to any edge of ``poly``."""
    best = float("inf")
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        seg_len2 = dx * dx + dy * dy
        if seg_len2 <= 1e-18:
            d = math.hypot(x - x1, y - y1)
        else:
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / seg_len2))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
        if d < best:
            best = d
    return best


def _polygon_interior_point_2d(poly: list[tuple[float, float]]) -> tuple[float, float]:
    """Return a guaranteed strictly-interior point for a simple convex or concave polygon."""
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    u_min, u_max = min(xs), max(xs)
    v_min, v_max = min(ys), max(ys)
    span = max(u_max - u_min, v_max - v_min, 1.0)
    cx = 0.5 * (u_min + u_max)
    cy = 0.5 * (v_min + v_max)
    if _point_in_polygon_2d(cx, cy, poly) and _min_dist_to_poly_edges_2d(cx, cy, poly) > 1e-3 * span:
        return cx, cy

    uniq_ys = sorted({round(y, 9) for y in ys})
    best_pt = (cx, cy)
    best_width = -1.0
    n = len(poly)
    for idx in range(len(uniq_ys) - 1):
        y_mid = 0.5 * (uniq_ys[idx] + uniq_ys[idx + 1])
        crossings: list[float] = []
        for i in range(n):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % n]
            if (y1 > y_mid) != (y2 > y_mid):
                crossings.append(x1 + (y_mid - y1) * (x2 - x1) / (y2 - y1))
        crossings.sort()
        for k in range(0, len(crossings) - 1, 2):
            w = crossings[k + 1] - crossings[k]
            if w > best_width:
                best_width = w
                best_pt = (0.5 * (crossings[k] + crossings[k + 1]), y_mid)
    return best_pt


def _sample_arc_points_mm(ent: dict[str, Any], segments: int = 8) -> list[tuple[float, float]] | None:
    """Sample a 2D arc entity into ``segments + 1`` ordered chord points in mm."""
    if all(k in ent for k in ("cx", "cy", "x1", "y1", "x2", "y2")):
        cx, cy = m_to_mm(float(ent["cx"])), m_to_mm(float(ent["cy"]))
        x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
        x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
        r = math.hypot(x1 - cx, y1 - cy)
        if r <= 1e-9:
            return None
        a1 = math.atan2(y1 - cy, x1 - cx)
        a2 = math.atan2(y2 - cy, x2 - cx)
        ccw = bool(ent.get("ccw", True))
        if ccw:
            sweep = (a2 - a1) % (2.0 * math.pi)
            if sweep <= 1e-9:
                sweep = 2.0 * math.pi
        else:
            sweep = -((a1 - a2) % (2.0 * math.pi))
            if abs(sweep) <= 1e-9:
                sweep = -2.0 * math.pi
        return [
            (cx + r * math.cos(a1 + sweep * i / segments), cy + r * math.sin(a1 + sweep * i / segments))
            for i in range(segments + 1)
        ]

    if "radius" in ent and ("start_angle" in ent or "end_angle" in ent):
        if "cx" in ent or "cy" in ent:
            cx, cy = m_to_mm(float(ent.get("cx", 0.0))), m_to_mm(float(ent.get("cy", 0.0)))
        else:
            c = ent.get("center") or [0.0, 0.0]
            cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
        r = m_to_mm(float(ent["radius"]))
        if r <= 1e-9:
            return None
        a1 = math.radians(float(ent.get("start_angle", 0.0)))
        a2 = math.radians(float(ent.get("end_angle", 180.0)))
        sweep = a2 - a1
        return [
            (cx + r * math.cos(a1 + sweep * i / segments), cy + r * math.sin(a1 + sweep * i / segments))
            for i in range(segments + 1)
        ]

    if all(k in ent for k in ("p1", "pm", "p2")):
        p1 = (m_to_mm(float(ent["p1"][0])), m_to_mm(float(ent["p1"][1])))
        pm = (m_to_mm(float(ent["pm"][0])), m_to_mm(float(ent["pm"][1])))
        p2 = (m_to_mm(float(ent["p2"][0])), m_to_mm(float(ent["p2"][1])))
        ax, ay = p1
        bx, by = pm
        cx, cy = p2
        d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
        if abs(d) <= 1e-9:
            return [p1, pm, p2]
        ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
        uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
        r = math.hypot(ax - ux, ay - uy)
        a1 = math.atan2(ay - uy, ax - ux)
        am = math.atan2(by - uy, bx - ux)
        a2 = math.atan2(cy - uy, cx - ux)
        # Choose direction that passes through am
        ccw_2 = (a2 - a1) % (2.0 * math.pi)
        ccw_m = (am - a1) % (2.0 * math.pi)
        if ccw_m <= ccw_2:
            sweep = ccw_2
        else:
            sweep = -((a1 - a2) % (2.0 * math.pi))
        return [
            (ux + r * math.cos(a1 + sweep * i / segments), uy + r * math.sin(a1 + sweep * i / segments))
            for i in range(segments + 1)
        ]

    return None


def _extract_bounded_profile_2d(
    profile: Any,
) -> tuple[str, Any, tuple[float, float] | None]:
    """Classify a sketch profile for bounded ``surface_planar`` lowering.

    Returns ``(kind, payload, keep_point_2d_mm)`` where ``kind`` is:
      * ``"rectangle"``: single non-construction rectangle; ``payload`` is ``(cx, cy, w, h)`` in mm.
      * ``"single_loop"``: single closed non-rectangular loop; ``payload`` is ``(u_min, v_min, u_max, v_max)`` in mm.
      * ``"unsupported"``: empty, open, or multi-loop profile; ``payload`` is a human-readable reason.
    """
    if isinstance(profile, dict):
        raw_ents = profile.get("entities") or []
    elif isinstance(profile, list):
        raw_ents = profile
    else:
        raw_ents = []

    ents = [e for e in raw_ents if isinstance(e, dict) and not bool(e.get("construction", False))]
    if not ents:
        return "unsupported", "sketch has no non-construction entities", None

    if len(ents) == 1:
        ent = ents[0]
        kind = str(ent.get("kind") or ent.get("type") or "").lower()
        if kind == "rectangle":
            p1 = ent.get("corner1") or ent.get("p1") or ent.get("start")
            p2 = ent.get("corner2") or ent.get("p2") or ent.get("end")
            if p1 is not None and p2 is not None:
                x1, y1 = m_to_mm(float(p1[0])), m_to_mm(float(p1[1]))
                x2, y2 = m_to_mm(float(p2[0])), m_to_mm(float(p2[1]))
                return "rectangle", (0.5 * (x1 + x2), 0.5 * (y1 + y2), abs(x2 - x1), abs(y2 - y1)), (0.5 * (x1 + x2), 0.5 * (y1 + y2))
            if "width" in ent and "height" in ent:
                if "cx" in ent or "cy" in ent:
                    cx, cy = m_to_mm(float(ent.get("cx", 0.0))), m_to_mm(float(ent.get("cy", 0.0)))
                else:
                    c = ent.get("center") or [0.0, 0.0]
                    cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
                return "rectangle", (cx, cy, m_to_mm(float(ent["width"])), m_to_mm(float(ent["height"]))), (cx, cy)
            return "unsupported", "rectangle entity missing dimensions", None

        if kind == "circle":
            if "cx" in ent or "cy" in ent:
                cx, cy = m_to_mm(float(ent.get("cx", 0.0))), m_to_mm(float(ent.get("cy", 0.0)))
            else:
                c = ent.get("center") or [0.0, 0.0]
                cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
            r = m_to_mm(float(ent["diameter"])) * 0.5 if "diameter" in ent else m_to_mm(float(ent.get("radius", 0.0)))
            if r <= 1e-9:
                return "unsupported", "circle entity has non-positive radius", None
            return "single_loop", (cx - r, cy - r, cx + r, cy + r), (cx, cy)

        if kind == "ellipse":
            if all(k in ent for k in ("x1", "y1", "x2", "y2")):
                cx = m_to_mm(float(ent.get("cx", 0.0)))
                cy = m_to_mm(float(ent.get("cy", 0.0)))
                rx = math.hypot(m_to_mm(float(ent["x1"])) - cx, m_to_mm(float(ent["y1"])) - cy)
                ry = math.hypot(m_to_mm(float(ent["x2"])) - cx, m_to_mm(float(ent["y2"])) - cy)
                rmax = max(rx, ry)
            else:
                if "cx" in ent or "cy" in ent:
                    cx, cy = m_to_mm(float(ent.get("cx", 0.0))), m_to_mm(float(ent.get("cy", 0.0)))
                else:
                    c = ent.get("center") or [0.0, 0.0]
                    cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
                rmax = max(m_to_mm(float(ent.get("major", ent.get("major_radius", 0.0)))), m_to_mm(float(ent.get("minor", ent.get("minor_radius", 0.0)))))
            if rmax <= 1e-9:
                return "unsupported", "ellipse entity has non-positive semi-axis", None
            return "single_loop", (cx - rmax, cy - rmax, cx + rmax, cy + rmax), (cx, cy)

        if kind == "slot":
            x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
            x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
            r = m_to_mm(float(ent["width"])) * 0.5
            if r <= 1e-9:
                return "unsupported", "slot entity has non-positive width", None
            u_min, u_max = min(x1, x2) - r, max(x1, x2) + r
            v_min, v_max = min(y1, y2) - r, max(y1, y2) + r
            return "single_loop", (u_min, v_min, u_max, v_max), (0.5 * (x1 + x2), 0.5 * (y1 + y2))

        if kind == "spline":
            if not bool(ent.get("closed", False)):
                return "unsupported", "spline entity is open (closed=false)", None
            raw_pts = ent.get("points") or []
            if not raw_pts:
                return "unsupported", "closed spline has no control points", None
            if isinstance(raw_pts[0], (list, tuple)):
                pts = [(m_to_mm(float(p[0])), m_to_mm(float(p[1]))) for p in raw_pts]
            elif len(raw_pts) >= 6 and len(raw_pts) % 2 == 0:
                pts = [(m_to_mm(float(raw_pts[k])), m_to_mm(float(raw_pts[k + 1]))) for k in range(0, len(raw_pts), 2)]
            else:
                return "unsupported", "closed spline has fewer than 3 control points", None
            if len(pts) < 3:
                return "unsupported", "closed spline has fewer than 3 control points", None
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            return "single_loop", (min(xs), min(ys), max(xs), max(ys)), _polygon_interior_point_2d(pts)

        return "unsupported", f"unsupported single sketch entity kind {kind!r}", None

    # Multi-segment profile: chain line/arc segments into one closed loop.
    chains: list[list[tuple[float, float]]] = []
    for ent in ents:
        kind = str(ent.get("kind") or ent.get("type") or "").lower()
        if kind == "line":
            if all(k in ent for k in ("x1", "y1", "x2", "y2")):
                p1 = (m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"])))
                p2 = (m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"])))
            else:
                s = ent.get("start") or ent.get("p1") or [0.0, 0.0]
                e = ent.get("end") or ent.get("p2") or [0.0, 0.0]
                p1 = (m_to_mm(float(s[0])), m_to_mm(float(s[1])))
                p2 = (m_to_mm(float(e[0])), m_to_mm(float(e[1])))
            chains.append([p1, p2])
        elif kind == "arc":
            pts = _sample_arc_points_mm(ent)
            if not pts or len(pts) < 2:
                return "unsupported", "arc segment could not be sampled", None
            chains.append(pts)
        else:
            return "unsupported", f"multi-entity profile contains non-chainable kind {kind!r} (multi-loop bounded planar surfaces are unsupported)", None

    tol = 1e-3
    used = [False] * len(chains)
    used[0] = True
    loop: list[tuple[float, float]] = list(chains[0])

    for _ in range(len(chains) - 1):
        cur_end = loop[-1]
        matched = False
        for j, seg in enumerate(chains):
            if used[j]:
                continue
            if math.hypot(seg[0][0] - cur_end[0], seg[0][1] - cur_end[1]) <= tol:
                loop.extend(seg[1:])
                used[j] = True
                matched = True
                break
            if math.hypot(seg[-1][0] - cur_end[0], seg[-1][1] - cur_end[1]) <= tol:
                loop.extend(reversed(seg[:-1]))
                used[j] = True
                matched = True
                break
        if not matched:
            return "unsupported", "profile segments do not form a single closed loop (open or multi-loop)", None

    if not all(used):
        return "unsupported", "profile contains multiple disjoint loops", None
    if math.hypot(loop[-1][0] - loop[0][0], loop[-1][1] - loop[0][1]) > tol:
        return "unsupported", "profile segment chain is open", None

    poly = loop[:-1]
    if len(poly) < 3:
        return "unsupported", "closed loop has fewer than 3 vertices", None
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return "single_loop", (min(xs), min(ys), max(xs), max(ys)), _polygon_interior_point_2d(poly)


def lower_surface_planar(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2/1.3 ``surface_planar``.

    When referenced by ``surface_offset`` (Profile 1.3 open offset sheet):
      * Single ``rectangle`` sketch emits an associative 1-line constrained
        sketch (``{nid}_edge_sk``) + ``catia_gsd_extrude`` (preserves exact
        ``mvp_09`` / ``surface_offset_open_v13`` behavior).
      * Any other single closed loop (``circle``, ``ellipse``, ``slot``,
        closed ``spline``, or closed ``line``/``arc`` chain including concave
        polygons) emits a generous finite planar base sheet +
        ``catia_gsd_split`` by ``sk_id`` with a guaranteed strictly-interior
        ``keep_point``, preserving full parametric associativity to downstream
        ``HybridShapeOffset``.
      * Multi-loop (e.g. concentric ring) or open profiles fail closed with
        ``GAP_UNSUPPORTED_BOUNDED_PLANAR_PROFILE`` rather than falling back to
        an infinite datum plane.

    Otherwise (e.g. ``surface_cut``, ``trim_surface``) keeps the infinite datum
    plane path.
    """
    nid = str(node["id"])
    sk_id = str(node["sketch"]) if node.get("sketch") else ""
    frame = node.get("frame")
    if frame is None and sk_id:
        frame = (ctx.get("sketch_frames") or {}).get(sk_id)
    if not isinstance(frame, dict):
        raise ArgumentRejected(
            f"surface_planar node {nid!r} requires a resolved sketch frame or explicit 'frame'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    origin_mm = vec_m_to_mm(frame["origin"])
    u_vec = [float(x) for x in frame["xdir"]]
    v_vec = [float(x) for x in frame["ydir"]]
    normal = _norm(_cross(u_vec, v_vec))
    ctx.setdefault("surface_normals", {})[nid] = normal

    # Bounded open sheet path for surface_offset consumers.
    if nid in (ctx.get("bounded_planar_surfaces") or set()) and sk_id:
        sk_node = (ctx.get("sketch_nodes") or {}).get(sk_id) or {}
        kind, payload, keep_2d = _extract_bounded_profile_2d(sk_node.get("profile"))
        if kind == "rectangle":
            cx, cy, w_mm, h_mm = payload
            u_min = cx - w_mm * 0.5
            u_max = cx + w_mm * 0.5
            v_min = cy - h_mm * 0.5
            edge_sk_name = f"{nid}_edge_sk"
            ctx.setdefault("bounded_surface_normals", {})[nid] = normal
            return [
                {
                    "id": f"{edge_sk_name}_create",
                    "node_id": nid,
                    "tool": "catia_create_sketch",
                    "args": {
                        "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                        "name": edge_sk_name,
                    },
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_line",
                    "node_id": nid,
                    "tool": "catia_sketch_line",
                    "args": {"x1": u_min, "y1": v_min, "x2": u_max, "y2": v_min},
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_w_cst",
                    "node_id": nid,
                    "tool": "catia_sketch_constraint",
                    "args": {"type": "distance", "geometry_index_1": 2, "value": w_mm},
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_close",
                    "node_id": nid,
                    "tool": "catia_close_sketch",
                    "args": {},
                    "expect": {},
                },
                {
                    "id": nid,
                    "node_id": nid,
                    "tool": "catia_gsd_extrude",
                    "args": {
                        "profile": edge_sk_name,
                        "direction": v_vec,
                        "limit1": h_mm,
                        "limit2": 0.0,
                        "name": nid,
                    },
                    "expect": {},
                },
            ]

        if kind == "single_loop" and keep_2d is not None:
            u_min, v_min, u_max, v_max = payload
            u_in, v_in = keep_2d
            span = max(u_max - u_min, v_max - v_min, 10.0)
            margin = max(span * 2.0, 100.0)
            su_min = u_min - margin
            su_max = u_max + margin
            sv_min = v_min - margin
            sv_len = (v_max - v_min) + 2.0 * margin
            p1 = [origin_mm[i] + su_min * u_vec[i] + sv_min * v_vec[i] for i in range(3)]
            p2 = [origin_mm[i] + su_max * u_vec[i] + sv_min * v_vec[i] for i in range(3)]
            keep_pt = [origin_mm[i] + u_in * u_vec[i] + v_in * v_vec[i] for i in range(3)]
            base_edge = f"{nid}_base_edge"
            base_sheet = f"{nid}_base_sheet"
            ctx.setdefault("bounded_surface_normals", {})[nid] = normal
            return [
                {
                    "id": base_edge,
                    "node_id": nid,
                    "tool": "catia_gsd_line",
                    "args": {"point1": p1, "point2": p2, "name": base_edge},
                    "expect": {},
                },
                {
                    "id": base_sheet,
                    "node_id": nid,
                    "tool": "catia_gsd_extrude",
                    "args": {
                        "profile": base_edge,
                        "direction": v_vec,
                        "limit1": sv_len,
                        "limit2": 0.0,
                        "name": base_sheet,
                    },
                    "expect": {},
                },
                {
                    "id": nid,
                    "node_id": nid,
                    "tool": "catia_gsd_split",
                    "args": {
                        "element": base_sheet,
                        "cutter": sk_id,
                        "keep_point": keep_pt,
                        "name": nid,
                    },
                    "expect": {},
                },
            ]

        raise ArgumentRejected(
            f"Bounded surface_planar node {nid!r} (sketch {sk_id!r}) cannot be lowered for surface_offset: {payload}.",
            code="GAP_UNSUPPORTED_BOUNDED_PLANAR_PROFILE",
            stage="validate",
        )

    for plane_name, canonical_n, axis_idx in _CANONICAL_PLANES:
        dot_val = _dot(normal, canonical_n)
        if abs(dot_val) > 0.999:
            offset_mm = float(origin_mm[axis_idx])
            ctx.setdefault("surface_flip", {})[nid] = dot_val < 0.0
            return [
                {
                    "id": nid,
                    "node_id": nid,
                    "tool": "catia_gsd_plane_offset",
                    "args": {
                        "base_plane": plane_name,
                        "offset": offset_mm,
                        "name": nid,
                    },
                    "expect": {},
                }
            ]

    # Oblique plane: 3 points (origin, origin + u, origin + v)
    p1 = origin_mm
    p2 = [origin_mm[i] + u_vec[i] * 100.0 for i in range(3)]
    p3 = [origin_mm[i] + v_vec[i] * 100.0 for i in range(3)]
    ctx.setdefault("surface_flip", {})[nid] = False
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_plane_3points",
            "args": {"point1": p1, "point2": p2, "point3": p3, "name": nid},
            "expect": {},
        }
    ]


def lower_surface_extrude(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Core ``surface_extrude`` (open profile -> open sheet) to ``catia_gsd_extrude``."""
    nid = str(node["id"])
    sketch = str(node.get("sketch") or "").strip()
    if not sketch:
        raise ArgumentRejected(
            f"surface_extrude node {nid!r} requires a 'sketch' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    raw_depth = node.get("depth") if node.get("depth") is not None else node.get("distance")
    try:
        depth_m = float(raw_depth)
    except (TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"surface_extrude node {nid!r} requires positive numeric 'depth' (meters).",
            code="BAD_ARGUMENT",
            stage="validate",
        ) from exc
    if not math.isfinite(depth_m) or depth_m <= 0.0:
        raise ArgumentRejected(
            f"surface_extrude node {nid!r} depth must be finite and > 0, got {raw_depth!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    depth_mm = m_to_mm(depth_m)

    raw_dir = node.get("direction")
    if isinstance(raw_dir, (list, tuple)) and len(raw_dir) == 3:
        d_vec = [float(c) for c in raw_dir]
        if math.sqrt(sum(c * c for c in d_vec)) <= 1e-12:
            raise ArgumentRejected(
                f"surface_extrude node {nid!r} direction cannot be zero vector.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        world_dir = _norm(d_vec)
    else:
        frame = (ctx.get("sketch_frames") or {}).get(sketch)
        basis = ctx.get("extrude_direction_basis")
        reversed_flag = bool(node.get("reversed", False))
        datum_hint = (ctx.get("sketch_datum_hints") or {}).get(sketch)
        offset_m = (ctx.get("sketch_offsets") or {}).get(sketch)
        if isinstance(frame, dict):
            w_dir, _catia_dir, _warns = resolve_extrude_direction(
                frame, basis, reversed_flag, datum_hint=datum_hint, offset_m=offset_m
            )
            world_dir = list(w_dir)
        else:
            world_dir = [0.0, 0.0, -1.0 if reversed_flag else 1.0]

    end_mode = str(node.get("end") or "blind").strip().lower()
    if end_mode in ("mid_plane", "symmetric"):
        l1 = depth_mm * 0.5
        l2 = depth_mm * 0.5
    elif end_mode == "blind":
        l1 = depth_mm
        l2 = 0.0
    else:
        raise ArgumentRejected(
            f"surface_extrude node {nid!r} unsupported end={end_mode!r}; expected 'blind' or 'mid_plane'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_extrude",
            "args": {
                "profile": sketch,
                "direction": list(world_dir),
                "limit1": l1,
                "limit2": l2,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_knit_surface(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Core ``knit_surface`` to ``catia_gsd_join`` with exact tolerance pass-through."""
    nid = str(node["id"])
    raw_surfs = node.get("surfaces")
    if not isinstance(raw_surfs, list) or len(raw_surfs) < 2:
        raise ArgumentRejected(
            f"knit_surface node {nid!r} requires 'surfaces' with at least 2 surface node ids.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    surfaces = [str(s).strip() for s in raw_surfs if str(s).strip()]
    if len(surfaces) < 2:
        raise ArgumentRejected(
            f"knit_surface node {nid!r} requires at least 2 non-empty surface node ids.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    join_args: dict[str, Any] = {
        "elements": surfaces,
        "name": nid,
        "check_connexity": False,
    }
    raw_tol = node.get("knit_tolerance") if "knit_tolerance" in node else node.get("tolerance")
    if raw_tol is not None:
        try:
            tol_m = float(raw_tol)
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                f"knit_surface node {nid!r} knit_tolerance must be a positive number (meters), got {raw_tol!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            ) from exc
        if not math.isfinite(tol_m) or tol_m <= 0.0:
            raise ArgumentRejected(
                f"knit_surface node {nid!r} knit_tolerance must be finite and > 0 (meters), got {raw_tol!r}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        # Pass exact tolerance verbatim (m -> mm); NEVER auto-widen.
        join_args["merging_distance"] = m_to_mm(tol_m)

    steps: list[dict[str, Any]] = [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_join",
            "args": join_args,
            "expect": {},
        }
    ]
    if node.get("try_form_solid") is True or node.get("create_solid") is True:
        steps.append(
            {
                "id": f"{nid}_solid",
                "node_id": nid,
                "tool": "catia_gsd_close_surface",
                "args": {"surface": nid, "name": f"{nid}_solid"},
                "expect": {},
            }
        )
    return steps


def lower_surface_offset(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.3 open ``surface_offset`` (``closed=false``) to ``catia_gsd_offset_surface``."""
    nid = str(node["id"])
    surface = str(node.get("surface") or "")
    if not surface:
        raise ArgumentRejected(
            f"surface_offset node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if node.get("closed") is True:
        raise ArgumentRejected(
            f"surface_offset node {nid!r} forbids closed=true (Profile 1.3 requires open offset sheet).",
            code="CROSSCAD_PROFILE_INVALID",
            stage="validate",
        )
    dist_mm = m_to_mm(float(node["distance"]))
    has_canon = "reversed" in node and node.get("reversed") is not None
    if has_canon and not isinstance(node["reversed"], bool):
        raise ArgumentRejected(
            f"surface_offset node {nid!r} 'reversed' must be a boolean, got {node['reversed']!r}.",
            code="CROSSCAD_PROFILE_INVALID",
            stage="validate",
        )
    has_legacy = "reverse" in node
    if has_legacy:
        raw_legacy = node.get("reverse")
        if not isinstance(raw_legacy, bool):
            raise ArgumentRejected(
                f"surface_offset node {nid!r} legacy 'reverse' must be a boolean, got {raw_legacy!r}.",
                code="CROSSCAD_PROFILE_INVALID",
                stage="validate",
            )
        if has_canon and bool(node["reversed"]) != raw_legacy:
            raise ArgumentRejected(
                f"surface_offset node {nid!r} has conflicting direction keys: "
                f"reversed={node['reversed']!r} vs legacy reverse={raw_legacy!r}.",
                code="CROSSCAD_PROFILE_INVALID",
                stage="validate",
            )
        sv = str(ctx.get("schema_version") or "")
        pv = str(ctx.get("profile_version") or "")
        if sv.endswith(("/1.3", "/1.4")) or pv.startswith(("1.3", "1.4")):
            raise ArgumentRejected(
                f"surface_offset node {nid!r} forbids legacy 'reverse' under profile {pv or sv}; "
                "use canonical 'reversed'.",
                code="CROSSCAD_PROFILE_INVALID",
                stage="validate",
            )
        warns = ctx.setdefault("warnings", [])
        if not any(
            isinstance(w, dict) and w.get("code") == "CROSSCAD_PROFILE_INVALID" and w.get("node_id") == nid
            for w in warns
        ):
            warns.append({
                "code": "CROSSCAD_PROFILE_INVALID",
                "node_id": nid,
                "message": (
                    f"surface_offset node {nid!r} uses legacy 'reverse' alias; "
                    "prefer canonical 'reversed'."
                ),
            })
    reverse = bool(node["reversed"]) if has_canon else bool(node.get("reverse", False))
    if surface in (ctx.get("bounded_surface_normals") or {}):
        # B30 SP0 measured: HybridShapeExtrude sheet from edge+v has -sketch_normal
        # orientation, so AddNewOffset(reverse=True) moves along +sketch_normal.
        reverse = not reverse
    if dist_mm < 0.0:
        dist_mm = abs(dist_mm)
        reverse = not reverse
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_offset_surface",
            "args": {
                "surface": surface,
                "offset": dist_mm,
                "reverse": reverse,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_surface_cut(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``surface_cut`` to ``catia_split_solid``.

    Empirically calibrated on CATIA V5-6R2020 (B30 SP0) against
    ``conformance/valid/core/surface_cut_var_fillet.json`` (edge anchor
    ``[0.04, 0.03, 0.007]``):
      * ``side == 'positive'`` cuts away ``+normal`` and keeps ``-normal`` -> ``keep='back'``
      * ``side == 'negative'`` cuts away ``-normal`` and keeps ``+normal`` -> ``keep='front'``
    If the backing datum plane normal was inverted relative to the sketch frame
    normal (``surface_flip[surface] == True``), ``keep`` flips accordingly.
    """
    nid = str(node["id"])
    surface = str(node.get("surface") or "")
    if not surface:
        raise ArgumentRejected(
            f"surface_cut node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    side = str(node.get("side") or "positive").strip().lower()
    if side not in ("positive", "negative"):
        raise ArgumentRejected(
            f"surface_cut node {nid!r} side must be 'positive' or 'negative', got {side!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    keep = "back" if side == "positive" else "front"
    if (ctx.get("surface_flip") or {}).get(surface, False):
        keep = "front" if keep == "back" else "back"
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_split_solid",
            "args": {"cutter": surface, "keep": keep},
            "expect": {},
        }
    ]


def lower_loft(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower CrossCAD-IR ``loft`` (``profiles[]``) to ``catia_solid_loft``."""
    nid = str(node["id"])
    for ckey in CONTINUITY_KEYS:
        if ckey in node and requests_uncalibrated_continuity(node[ckey]):
            raise ArgumentRejected(
                f"loft node {nid!r} requests uncalibrated continuity via '{ckey}'={node[ckey]!r}; "
                "CrossCAD-IR adapters must fail closed rather than silently downgrading G1/G2.",
                code="GAP_EXT_PRECONDITION_FAILED",
                stage="validate",
            )
    profiles = node.get("profiles") or node.get("sections") or []
    if not isinstance(profiles, list) or len(profiles) < 2:
        raise ArgumentRejected(
            f"loft node {nid!r} requires at least 2 profile sketch references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_solid_loft",
            "args": {"sections": [str(p) for p in profiles], "name": nid},
            "expect": {"delta_volume_sign": "+"},
        }
    ]


def lower_surface_sweep(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``surface_sweep`` to an open ``catia_gsd_sweep`` surface."""
    nid = str(node["id"])
    sketch = str(node.get("sketch") or "").strip()
    path = str(node.get("path") or "").strip()
    if not sketch or not path:
        raise ArgumentRejected(
            f"surface_sweep node {nid!r} requires both 'sketch' and 'path' references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if sketch == path:
        raise ArgumentRejected(
            f"surface_sweep node {nid!r} requires distinct 'sketch' and 'path' references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_sweep",
            "args": {"profile": sketch, "guide": path, "name": nid},
            "expect": {},
        }
    ]


def lower_trim_surface(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``trim_surface`` to ``catia_gsd_split`` (with ``keep_point``) or mutual ``catia_gsd_trim``."""
    nid = str(node["id"])
    pick_points = node.get("pick_points")
    if not isinstance(pick_points, list) or not pick_points:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} requires non-empty 'pick_points' (3D coordinates in meters).",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    raw_pick = pick_points[0]
    if not isinstance(raw_pick, (list, tuple)) or len(raw_pick) != 3:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} pick_points[0] must be a 3-element coordinate array.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    bodies = [str(b) for b in (node.get("surface_bodies") or []) if str(b).strip()]
    if bool(node.get("mutual", False)):
        if len(bodies) < 2:
            raise ArgumentRejected(
                f"trim_surface node {nid!r} with mutual=true requires at least 2 surface_bodies.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        if len(bodies) > 2:
            raise ArgumentRejected(
                f"trim_surface node {nid!r} with mutual=true supports at most 2 surface_bodies on CATIA "
                f"(got {len(bodies)}: {bodies!r}).",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        trim_args: dict[str, Any] = {
            "element1": bodies[0],
            "element2": bodies[1],
            "name": nid,
        }
        if "reverse1" in node:
            trim_args["reverse1"] = bool(node["reverse1"])
        if "reverse2" in node:
            trim_args["reverse2"] = bool(node["reverse2"])
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_gsd_trim",
                "args": trim_args,
                "expect": {},
            }
        ]

    target = str(node.get("surface") or (bodies[0] if bodies else "")).strip()
    cutter = str(node.get("trim_tool") or (bodies[1] if len(bodies) >= 2 else "")).strip()
    if not target or not cutter:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} requires target surface ('surface' or surface_bodies[0]) "
            "and cutter ('trim_tool' or surface_bodies[1]).",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    pick_mm = vec_m_to_mm(raw_pick)
    keep_side = bool(node.get("keep", True))
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_split",
            "args": {
                "element": target,
                "cutter": cutter,
                "keep_point": pick_mm,
                "keep_side": keep_side,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_thicken(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``thicken`` per D6 (``side='both'`` => ``T`` per side, ``2T`` total)."""
    nid = str(node["id"])
    surface = str(node.get("surface") or "").strip()
    if not surface:
        raise ArgumentRejected(
            f"thicken node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    try:
        t_m = float(node["thickness"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"thicken node {nid!r} requires positive numeric 'thickness' (meters).",
            code="BAD_ARGUMENT",
            stage="validate",
        ) from exc
    if t_m <= 0.0:
        raise ArgumentRejected(
            f"thicken node {nid!r} thickness must be > 0, got {t_m}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    raw_side = node.get("side")
    if raw_side is None or str(raw_side).strip() == "":
        warns = ctx.setdefault("warnings", [])
        if not any(
            isinstance(w, dict) and w.get("code") == "THICKEN_SIDE_OMITTED" and w.get("node_id") == nid
            for w in warns
        ):
            warns.append({
                "code": "THICKEN_SIDE_OMITTED",
                "node_id": nid,
                "message": (
                    f"thicken node {nid!r} omits explicit 'side'; defaulting to 'side1' (T). "
                    "Cross-CAD defaults diverge (Creo defaults to 'both'=2T)."
                ),
            })
        side = "side1"
    else:
        side = str(raw_side).strip().lower()
    if side not in ("side1", "side2", "both"):
        raise ArgumentRejected(
            f"thicken node {nid!r} side must be 'side1', 'side2', or 'both', got {side!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    t_mm = m_to_mm(t_m)
    if side == "side1":
        t1, t2 = t_mm, 0.0
    elif side == "side2":
        t1, t2 = 0.0, t_mm
    else:
        t1, t2 = t_mm, t_mm
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_thick_surface",
            "args": {
                "surface": surface,
                "thickness1": t1,
                "thickness2": t2,
            },
            "expect": {},
        }
    ]
