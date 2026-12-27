# -*- coding: utf-8 -*-
"""Revolve node lowering (Shaft/Groove, rad -> deg)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import m_to_mm, rad_to_deg


def _resolve_revolve_axis(
    raw_axis: Any,
    sketch_id: str,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """Map CrossCAD-IR ``revolve.axis`` (string or 2D line dict) to ``catia_shaft`` args."""
    if isinstance(raw_axis, dict) and all(k in raw_axis for k in ("x1", "y1", "x2", "y2")):
        x1 = float(raw_axis["x1"])
        y1 = float(raw_axis["y1"])
        x2 = float(raw_axis["x2"])
        y2 = float(raw_axis["y2"])
        dx = x2 - x1
        dy = y2 - y1
        if abs(dx) <= 1e-9 and abs(x1) <= 1e-9 and abs(dy) > 1e-9:
            return {"axis": "vertical"}
        if abs(dy) <= 1e-9 and abs(y1) <= 1e-9 and abs(dx) > 1e-9:
            return {"axis": "horizontal"}
        frame = (ctx.get("sketch_frames") or {}).get(sketch_id)
        if isinstance(frame, dict):
            origin = [float(v) for v in frame["origin"]]
            xdir = [float(v) for v in frame["xdir"]]
            ydir = [float(v) for v in frame["ydir"]]
            x1_mm = m_to_mm(x1)
            y1_mm = m_to_mm(y1)
            pt_mm = [
                round(m_to_mm(origin[i]) + x1_mm * xdir[i] + y1_mm * ydir[i], 9)
                for i in range(3)
            ]
            vec = [dx * xdir[i] + dy * ydir[i] for i in range(3)]
            norm = math.sqrt(sum(c * c for c in vec))
            if norm > 1e-12:
                return {
                    "axis_point": pt_mm,
                    "axis_vector": [round(c / norm, 9) for c in vec],
                }
        return {"axis": "vertical" if abs(dy) >= abs(dx) else "horizontal"}
    return {"axis": raw_axis or "horizontal"}


def lower_revolve(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    op = str(node.get("operation", "boss")).lower()
    tool = "catia_shaft" if op == "boss" else "catia_groove"
    angle_rad = float(node.get("angle", 2.0 * math.pi))
    angle_deg = round(rad_to_deg(angle_rad), 6)
    args: dict[str, Any] = {"angle": angle_deg}
    args.update(_resolve_revolve_axis(node.get("axis"), str(node.get("sketch") or ""), ctx))
    if node.get("axis_ref"):
        args["axis_ref"] = node["axis_ref"]
    return [{
        "id": nid,
        "node_id": nid,
        "tool": tool,
        "args": args,
        "expect": {"delta_volume_sign": "+" if op == "boss" else "-"},
    }]
