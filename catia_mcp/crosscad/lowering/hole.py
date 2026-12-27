# -*- coding: utf-8 -*-
"""Hole node lowering (m -> mm)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm


def lower_hole(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    diameter_m = node.get("diameter")
    if diameter_m is None and node.get("radius") is not None:
        diameter_m = float(node["radius"]) * 2.0
    diameter_mm = m_to_mm(float(diameter_m or 0.01))
    args: dict[str, Any] = {"diameter": diameter_mm}
    if node.get("depth") is not None:
        args["depth"] = m_to_mm(float(node["depth"]))
    if str(node.get("end_condition", "")).lower() == "through_all" or node.get("through_all"):
        args["through_all"] = True
    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_hole",
        "args": args,
        "expect": {"delta_volume_sign": "-"},
    }]
