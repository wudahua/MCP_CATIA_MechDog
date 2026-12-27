# -*- coding: utf-8 -*-
"""Pattern and mirror node lowering (rect_pattern, circ_pattern, mirror)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm


def lower_linear_pattern(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {
        "count1": int(node.get("count1", node.get("count", 2))),
        "spacing1": m_to_mm(float(node.get("spacing1", node.get("spacing", 0.01)))),
    }
    if node.get("count2") is not None:
        args["count2"] = int(node["count2"])
    if node.get("spacing2") is not None:
        args["spacing2"] = m_to_mm(float(node["spacing2"]))
    if node.get("feature") is not None:
        args["feature_name"] = f"${node['feature']}.data.feature_name"
    return [{"id": nid, "node_id": nid, "tool": "catia_rect_pattern", "args": args, "expect": {"check_bbox_span": True}}]


def lower_circular_pattern(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {
        "count": int(node.get("count", 2)),
        "angle": float(node.get("angle_deg", 360.0)),
    }
    if node.get("feature") is not None:
        args["feature_name"] = f"${node['feature']}.data.feature_name"
    return [{"id": nid, "node_id": nid, "tool": "catia_circ_pattern", "args": args, "expect": {}}]


def lower_mirror(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    plane = str(node.get("plane", "yz"))
    args: dict[str, Any] = {"plane": plane}
    if node.get("feature") is not None:
        args["feature_name"] = f"${node['feature']}.data.feature_name"
    return [{"id": nid, "node_id": nid, "tool": "catia_mirror", "args": args, "expect": {}}]
