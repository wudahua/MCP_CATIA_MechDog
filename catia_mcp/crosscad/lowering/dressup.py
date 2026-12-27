# -*- coding: utf-8 -*-
"""Dress-up node lowering (fillet, chamfer, shell)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, vec_m_to_mm


def _convert_anchors(raw_anchors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for a in raw_anchors:
        if not isinstance(a, dict):
            continue
        item: dict[str, Any] = {}
        if "near" in a:
            item["near"] = vec_m_to_mm(a["near"])
        if "length" in a:
            item["length"] = m_to_mm(float(a["length"]))
        if "normal" in a:
            item["normal"] = [float(x) for x in a["normal"]]
        if "kind" in a:
            item["kind"] = str(a["kind"])
        out.append(item)
    return out


def lower_fillet(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {"radius": m_to_mm(float(node.get("radius", 0.001)))}
    if isinstance(node.get("edges"), list):
        args["edge_anchors"] = _convert_anchors(node["edges"])
    return [{"id": nid, "node_id": nid, "tool": "catia_fillet", "args": args, "expect": {}}]


def lower_chamfer(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    d1 = m_to_mm(float(node.get("distance", node.get("length1", 0.001))))
    args: dict[str, Any] = {"length1": d1}
    if node.get("distance2") is not None or node.get("length2") is not None:
        args["length2"] = m_to_mm(float(node.get("distance2", node.get("length2"))))
    if node.get("angle") is not None:
        args["angle"] = float(node["angle"])
    if isinstance(node.get("edges"), list):
        args["edge_anchors"] = _convert_anchors(node["edges"])
    return [{"id": nid, "node_id": nid, "tool": "catia_chamfer", "args": args, "expect": {}}]


def lower_shell(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {"thickness": m_to_mm(float(node.get("thickness", 0.002)))}
    if isinstance(node.get("faces_to_remove"), list):
        args["face_anchors"] = _convert_anchors(node["faces_to_remove"])
    return [{"id": nid, "node_id": nid, "tool": "catia_shell", "args": args, "expect": {}}]
