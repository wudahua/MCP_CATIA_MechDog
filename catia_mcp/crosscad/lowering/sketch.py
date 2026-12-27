# -*- coding: utf-8 -*-
"""Sketch node lowering (m -> mm, explicit frame plane, zero COM)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected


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
        elif etype in ("arc", "arc_3point"):
            if etype == "arc_3point":
                p1, pm, p2 = ent["start"], ent["mid"], ent["end"]
                steps.append({
                    "id": sid,
                    "node_id": nid,
                    "tool": "catia_sketch_arc",
                    "args": {
                        "x1": m_to_mm(p1[0]),
                        "y1": m_to_mm(p1[1]),
                        "xm": m_to_mm(pm[0]),
                        "ym": m_to_mm(pm[1]),
                        "x2": m_to_mm(p2[0]),
                        "y2": m_to_mm(p2[1]),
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
            pts = ent.get("points") or ent.get("through_points") or []
            steps.append({
                "id": sid,
                "node_id": nid,
                "tool": "catia_sketch_spline",
                "args": {
                    "points": [[m_to_mm(p[0]), m_to_mm(p[1])] for p in pts],
                    "closed": bool(ent.get("closed", False)),
                },
                "expect": {},
            })
        else:
            ctx["warnings"].append({
                "code": "ENTITY_LOWERING_SKIPPED",
                "node_id": nid,
                "message": f"Sketch entity type {etype!r} not lowered in Batch 1.",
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
