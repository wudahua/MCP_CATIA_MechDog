# -*- coding: utf-8 -*-
"""Revolve node lowering (Shaft/Groove, rad -> deg)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import rad_to_deg


def lower_revolve(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    op = str(node.get("operation", "boss")).lower()
    tool = "catia_shaft" if op == "boss" else "catia_groove"
    angle_rad = float(node.get("angle", 2.0 * math.pi))
    angle_deg = round(rad_to_deg(angle_rad), 6)
    axis = node.get("axis") or "horizontal"
    args: dict[str, Any] = {"angle": angle_deg, "axis": axis}
    if node.get("axis_ref"):
        args["axis_ref"] = node["axis_ref"]
    return [{
        "id": nid,
        "node_id": nid,
        "tool": tool,
        "args": args,
        "expect": {"delta_volume_sign": "+" if op == "boss" else "-"},
    }]
