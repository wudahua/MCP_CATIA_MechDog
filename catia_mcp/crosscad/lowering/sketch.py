# -*- coding: utf-8 -*-
"""Sketch node lowering (m -> mm, explicit frame plane, zero COM)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected


def _arc_3point_to_catia(
    p1_mm: list[float],
    pm_mm: list[float],
    p2_mm: list[float],
) -> dict[str, Any]:
    """Convert 3 non-collinear 2D points (mm) into ``catia_sketch_arc`` args."""
    x1, y1 = float(p1_mm[0]), float(p1_mm[1])
    xm, ym = float(pm_mm[0]), float(pm_mm[1])
    x2, y2 = float(p2_mm[0]), float(p2_mm[1])
    d = 2.0 * (x1 * (ym - y2) + xm * (y2 - y1) + x2 * (y1 - ym))
    if abs(d) <= 1e-9:
        raise ArgumentRejected(
            f"Collinear arc_3point coordinates: p1={p1_mm}, pm={pm_mm}, p2={p2_mm}."
        )
    s1 = x1 * x1 + y1 * y1
    sm = xm * xm + ym * ym
    s2 = x2 * x2 + y2 * y2
    cx = (s1 * (ym - y2) + sm * (y2 - y1) + s2 * (y1 - ym)) / d
    cy = (s1 * (x2 - xm) + sm * (x1 - x2) + s2 * (xm - x1)) / d
    radius = math.hypot(x1 - cx, y1 - cy)
    cross = (xm - x1) * (y2 - ym) - (ym - y1) * (x2 - xm)
    direction = "ccw" if cross > 0.0 else "cw"
    # Inscribed angle at pm is < 90° iff dot(p1-pm, p2-pm) > 0 -> central angle > 180°.
    dot_m = (x1 - xm) * (x2 - xm) + (y1 - ym) * (y2 - ym)
    major = dot_m > 1e-9
    return {
        "cx": round(cx, 6),
        "cy": round(cy, 6),
        "radius": round(radius, 6),
        "p1": [round(x1, 6), round(y1, 6)],
        "p2": [round(x2, 6), round(y2, 6)],
        "direction": direction,
        "major": major,
    }


def _ellipse_d3_to_catia(ent: dict[str, Any], construction: bool) -> dict[str, Any]:
    """Convert canonical D3 ``ellipse`` (cx, cy, x1, y1, x2, y2 in m) to ``catia_sketch_ellipse`` args."""
    cx = float(ent.get("cx", 0.0))
    cy = float(ent.get("cy", 0.0))
    x1 = float(ent["x1"])
    y1 = float(ent["y1"])
    x2 = float(ent["x2"])
    y2 = float(ent["y2"])
    major_mm = m_to_mm(math.hypot(x1 - cx, y1 - cy))
    minor_mm = m_to_mm(math.hypot(x2 - cx, y2 - cy))
    angle_deg = math.degrees(math.atan2(y1 - cy, x1 - cx))
    if minor_mm > major_mm:
        major_mm, minor_mm = minor_mm, major_mm
        angle_deg += 90.0
    return {
        "cx": round(m_to_mm(cx), 6),
        "cy": round(m_to_mm(cy), 6),
        "major": round(major_mm, 6),
        "minor": round(minor_mm, 6),
        "angle": round(angle_deg, 6),
        "construction": construction,
    }


def _slot_d2_steps(
    nid: str,
    sid: str,
    ent: dict[str, Any],
    construction: bool,
    *,
    base_idx: int = 2,
) -> list[dict[str, Any]]:
    """Expand canonical D2 ``slot`` (x1, y1, x2, y2, width in m) to 2 lines + 2 semicircles
    with parametric tangency & width distance constraints for L4 editing."""
    x1, y1 = m_to_mm(ent["x1"]), m_to_mm(ent["y1"])
    x2, y2 = m_to_mm(ent["x2"]), m_to_mm(ent["y2"])
    w_mm = round(m_to_mm(ent["width"]), 6)
    r = w_mm * 0.5
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    if length <= 1e-9 or r <= 0.0:
        raise ArgumentRejected(f"Invalid slot primitive in sketch {nid!r}: {ent!r}")
    nx, ny = -dy / length, dx / length
    p1l = [round(x1 + nx * r, 6), round(y1 + ny * r, 6)]
    p2l = [round(x2 + nx * r, 6), round(y2 + ny * r, 6)]
    p2r = [round(x2 - nx * r, 6), round(y2 - ny * r, 6)]
    p1r = [round(x1 - nx * r, 6), round(y1 - ny * r, 6)]
    i_l1, i_a1, i_l2, i_a2 = base_idx, base_idx + 1, base_idx + 2, base_idx + 3
    steps: list[dict[str, Any]] = [
        {
            "id": f"{sid}_l1",
            "node_id": nid,
            "tool": "catia_sketch_line",
            "args": {"x1": p1l[0], "y1": p1l[1], "x2": p2l[0], "y2": p2l[1], "construction": construction},
            "expect": {},
        },
        {
            "id": f"{sid}_a1",
            "node_id": nid,
            "tool": "catia_sketch_arc",
            "args": {
                "cx": round(x2, 6),
                "cy": round(y2, 6),
                "radius": round(r, 6),
                "p1": p2l,
                "p2": p2r,
                "direction": "cw",
                "major": False,
            },
            "expect": {},
        },
        {
            "id": f"{sid}_l2",
            "node_id": nid,
            "tool": "catia_sketch_line",
            "args": {"x1": p2r[0], "y1": p2r[1], "x2": p1r[0], "y2": p1r[1], "construction": construction},
            "expect": {},
        },
        {
            "id": f"{sid}_a2",
            "node_id": nid,
            "tool": "catia_sketch_arc",
            "args": {
                "cx": round(x1, 6),
                "cy": round(y1, 6),
                "radius": round(r, 6),
                "p1": p1r,
                "p2": p1l,
                "direction": "cw",
                "major": False,
            },
            "expect": {},
        },
    ]
    if not construction:
        if abs(dy) <= 1e-6:
            steps.append({"id": f"{sid}_h1", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "horizontal", "geometry_index_1": i_l1}, "expect": {}})
            steps.append({"id": f"{sid}_h2", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "horizontal", "geometry_index_1": i_l2}, "expect": {}})
        elif abs(dx) <= 1e-6:
            steps.append({"id": f"{sid}_v1", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "vertical", "geometry_index_1": i_l1}, "expect": {}})
            steps.append({"id": f"{sid}_v2", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "vertical", "geometry_index_1": i_l2}, "expect": {}})
        else:
            steps.append({"id": f"{sid}_par", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "parallel", "geometry_index_1": i_l1, "geometry_index_2": i_l2}, "expect": {}})
        for tname, g1, g2 in (("t1", i_l1, i_a1), ("t2", i_l2, i_a1), ("t3", i_l1, i_a2), ("t4", i_l2, i_a2)):
            steps.append({"id": f"{sid}_{tname}", "node_id": nid, "tool": "catia_sketch_constraint", "args": {"type": "tangent", "geometry_index_1": g1, "geometry_index_2": g2}, "expect": {}})
        steps.append({
            "id": f"{sid}_w_cst",
            "node_id": nid,
            "tool": "catia_sketch_constraint",
            "args": {"type": "distance", "geometry_index_1": i_l1, "geometry_index_2": i_l2, "value": w_mm},
            "expect": {},
        })
    return steps


def _normalize_spline_points_mm(raw_pts: Any) -> list[list[float]]:
    if not isinstance(raw_pts, list) or not raw_pts:
        return []
    if isinstance(raw_pts[0], (list, tuple)):
        return [[round(m_to_mm(p[0]), 6), round(m_to_mm(p[1]), 6)] for p in raw_pts]
    if len(raw_pts) >= 4 and len(raw_pts) % 2 == 0:
        return [
            [round(m_to_mm(raw_pts[k]), 6), round(m_to_mm(raw_pts[k + 1]), 6)]
            for k in range(0, len(raw_pts), 2)
        ]
    return []


def lower_sketch(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    frame = node.get("frame") or (node.get("ref") or {}).get("frame")
    if not isinstance(frame, dict):
        raise ArgumentRejected(f"Sketch node {nid!r} missing explicit frame")

    origin_mm = vec_m_to_mm(frame["origin"])
    u_vec = [float(x) for x in frame["xdir"]]
    v_vec = [float(x) for x in frame["ydir"]]

    steps: list[dict[str, Any]] = [
        {
            "id": f"{nid}_create",
            "node_id": nid,
            "tool": "catia_create_sketch",
            "args": {
                "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                "name": nid,
            },
            "expect": {},
        }
    ]

    profile = node.get("profile")
    if isinstance(profile, dict):
        entities = profile.get("entities") or []
    elif isinstance(profile, list):
        entities = profile
    else:
        entities = []

    solid_ent_count = sum(
        1 for e in entities if isinstance(e, dict) and not bool(e.get("construction", False))
    )

    for idx, ent in enumerate(entities):
        if not isinstance(ent, dict):
            continue
        etype = str(ent.get("kind") or ent.get("type") or "").lower()
        construction = bool(ent.get("construction", False))
        sid = f"{nid}_e{idx}"
        if etype == "line":
            if all(k in ent for k in ("x1", "y1", "x2", "y2")):
                p1 = [ent["x1"], ent["y1"]]
                p2 = [ent["x2"], ent["y2"]]
            else:
                p1 = ent.get("start") or ent.get("p1") or [0.0, 0.0]
                p2 = ent.get("end") or ent.get("p2") or [0.0, 0.0]
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_line",
                "args": {
                    "x1": m_to_mm(p1[0]),
                    "y1": m_to_mm(p1[1]),
                    "x2": m_to_mm(p2[0]),
                    "y2": m_to_mm(p2[1]),
                    "construction": construction,
                },
                "expect": {},
            })
        elif etype == "rectangle":
            p1 = ent.get("corner1") or ent.get("p1") or ent.get("start")
            p2 = ent.get("corner2") or ent.get("p2") or ent.get("end")
            if p1 is not None and p2 is not None:
                steps.append({
                    "id": sid,
                    "node_id": nid,
                    "tool": "catia_sketch_rectangle",
                    "args": {
                        "x1": m_to_mm(p1[0]),
                        "y1": m_to_mm(p1[1]),
                        "x2": m_to_mm(p2[0]),
                        "y2": m_to_mm(p2[1]),
                    },
                    "expect": {},
                })
            elif "width" in ent and "height" in ent:
                if "cx" in ent or "cy" in ent:
                    cx = m_to_mm(ent.get("cx", 0.0))
                    cy = m_to_mm(ent.get("cy", 0.0))
                else:
                    c = ent.get("center") or [0.0, 0.0]
                    cx, cy = m_to_mm(c[0]), m_to_mm(c[1])
                hw = m_to_mm(ent["width"]) * 0.5
                hh = m_to_mm(ent["height"]) * 0.5
                steps.append({
                    "id": sid,
                    "node_id": nid,
                    "tool": "catia_sketch_rectangle",
                    "args": {"x1": cx - hw, "y1": cy - hh, "x2": cx + hw, "y2": cy + hh},
                    "expect": {},
                })
        elif etype == "circle":
            if "cx" in ent or "cy" in ent:
                cx = m_to_mm(ent.get("cx", 0.0))
                cy = m_to_mm(ent.get("cy", 0.0))
            else:
                c = ent.get("center") or [0.0, 0.0]
                cx, cy = m_to_mm(c[0]), m_to_mm(c[1])
            if "diameter" in ent:
                r_mm = m_to_mm(ent["diameter"]) * 0.5
            else:
                r_mm = m_to_mm(ent.get("radius", 0.0))
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_circle",
                "args": {
                    "cx": cx,
                    "cy": cy,
                    "radius": r_mm,
                    "construction": construction,
                },
                "expect": {},
            })
        elif etype == "arc_3point":
            if all(k in ent for k in ("x1", "y1", "xm", "ym", "x2", "y2")):
                p1_mm = [m_to_mm(ent["x1"]), m_to_mm(ent["y1"])]
                pm_mm = [m_to_mm(ent["xm"]), m_to_mm(ent["ym"])]
                p2_mm = [m_to_mm(ent["x2"]), m_to_mm(ent["y2"])]
            else:
                p1, pm, p2 = ent["start"], ent["mid"], ent["end"]
                p1_mm = [m_to_mm(p1[0]), m_to_mm(p1[1])]
                pm_mm = [m_to_mm(pm[0]), m_to_mm(pm[1])]
                p2_mm = [m_to_mm(p2[0]), m_to_mm(p2[1])]
            arc_args = _arc_3point_to_catia(p1_mm, pm_mm, p2_mm)
            if not construction and solid_ent_count == 1:
                arc_args["constrain_radius"] = True
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_arc",
                "args": arc_args,
                "expect": {},
            })
        elif etype == "arc":
            if all(k in ent for k in ("cx", "cy", "x1", "y1", "x2", "y2")):
                cx_m, cy_m = float(ent["cx"]), float(ent["cy"])
                x1_m, y1_m = float(ent["x1"]), float(ent["y1"])
                x2_m, y2_m = float(ent["x2"]), float(ent["y2"])
                dir_val = int(ent.get("dir", 1))
                r_mm = m_to_mm(math.hypot(x1_m - cx_m, y1_m - cy_m))
                a1 = math.atan2(y1_m - cy_m, x1_m - cx_m)
                a2 = math.atan2(y2_m - cy_m, x2_m - cx_m)
                delta_ccw = (a2 - a1) % (2.0 * math.pi)
                sweep = delta_ccw if dir_val >= 0 else ((2.0 * math.pi - delta_ccw) % (2.0 * math.pi))
                steps.append({
                    "id": sid,
                    "node_id": nid,
                    "tool": "catia_sketch_arc",
                    "args": {
                        "cx": round(m_to_mm(cx_m), 6),
                        "cy": round(m_to_mm(cy_m), 6),
                        "radius": round(r_mm, 6),
                        "p1": [round(m_to_mm(x1_m), 6), round(m_to_mm(y1_m), 6)],
                        "p2": [round(m_to_mm(x2_m), 6), round(m_to_mm(y2_m), 6)],
                        "direction": "ccw" if dir_val >= 0 else "cw",
                        "major": sweep > math.pi + 1e-6,
                    },
                    "expect": {},
                })
            else:
                c = ent.get("center") or [0.0, 0.0]
                r_mm = m_to_mm(ent["radius"])
                a1 = math.degrees(float(ent.get("start_angle", 0.0)))
                a2 = math.degrees(float(ent.get("end_angle", math.pi)))
                steps.append({
                    "id": sid,
                    "node_id": nid,
                    "tool": "catia_sketch_arc",
                    "args": {
                        "cx": m_to_mm(c[0]),
                        "cy": m_to_mm(c[1]),
                        "radius": r_mm,
                        "start_angle": a1,
                        "end_angle": a2,
                    },
                    "expect": {},
                })
        elif etype == "ellipse":
            if all(k in ent for k in ("x1", "y1", "x2", "y2")):
                e_args = _ellipse_d3_to_catia(ent, construction)
            else:
                c = ent.get("center") or [0.0, 0.0]
                e_args = {
                    "cx": round(m_to_mm(ent.get("cx", c[0])), 6),
                    "cy": round(m_to_mm(ent.get("cy", c[1])), 6),
                    "major": round(m_to_mm(ent["major"]), 6),
                    "minor": round(m_to_mm(ent["minor"]), 6),
                    "angle": round(math.degrees(float(ent.get("angle", 0.0))), 6),
                    "construction": construction,
                }
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_ellipse",
                "args": e_args,
                "expect": {},
            })
        elif etype == "slot":
            steps.extend(_slot_d2_steps(nid, sid, ent, construction))
        elif etype == "point":
            pt = ent.get("point") or ent.get("position") or [0.0, 0.0]
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_point",
                "args": {"x": m_to_mm(pt[0]), "y": m_to_mm(pt[1]), "construction": construction},
                "expect": {},
            })
        elif etype == "spline":
            is_closed = bool(ent.get("closed", False))
            sp_args: dict[str, Any] = {
                "closed": is_closed,
            }
            if (
                isinstance(ent.get("control_points"), list)
                and ent.get("knots") is not None
                and ent.get("degree") is not None
            ):
                sp_args["control_points"] = _normalize_spline_points_mm(ent["control_points"])
                sp_args["knots"] = [float(k) for k in ent["knots"]]
                sp_args["degree"] = int(ent["degree"])
                if isinstance(ent.get("weights"), list):
                    sp_args["weights"] = [float(w) for w in ent["weights"]]
            else:
                pts_mm = _normalize_spline_points_mm(ent.get("points") or ent.get("through_points"))
                if (
                    is_closed
                    and len(pts_mm) >= 4
                    and math.hypot(pts_mm[0][0] - pts_mm[-1][0], pts_mm[0][1] - pts_mm[-1][1]) <= 1e-4
                ):
                    pts_mm = pts_mm[:-1]
                if pts_mm:
                    sp_args["points"] = pts_mm
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_spline",
                "args": sp_args,
                "expect": {},
            })
        else:
            ctx["warnings"].append({
                "code": "ENTITY_LOWERING_SKIPPED",
                "node_id": nid,
                "message": f"Sketch entity type {etype!r} not lowered in Batch 1.",
            })

    has_intent = any(
        k in node and node.get(k) is not None
        for k in ("constraints", "dimensions", "intent_summary")
    )
    if has_intent:
        steps.append({
            "id": f"{nid}_intent",
            "node_id": nid,
            "tool": "_catia_apply_sketch_intent",
            "args": {
                "sketch_id": nid,
                "profile": entities,
                "constraints": list(node.get("constraints") or []),
                "dimensions": list(node.get("dimensions") or []),
                "intent_summary": dict(node.get("intent_summary") or {}),
            },
            "expect": {},
        })

    steps.append({
        "id": f"{nid}_close",
        "node_id": nid,
        "tool": "catia_close_sketch",
        "args": {},
        "expect": {},
    })
    ctx["sketch_frames"][nid] = frame
    ctx["sketch_datum_hints"][nid] = (node.get("ref") or {}).get("datum")
    ctx.setdefault("sketch_offsets", {})[nid] = (node.get("ref") or {}).get("offset")
    return steps
