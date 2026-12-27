# -*- coding: utf-8 -*-
"""Assembly component (fixed pose) and mate node lowering (zero COM)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, rad_to_deg


def lower_component(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    src = node.get("source") or {}
    path = src.get("path") or node.get("path") or ""
    steps: list[dict[str, Any]] = [
        {
            "id": f"{nid}_add",
            "node_id": nid,
            "tool": "catia_add_component",
            "args": {"file_path": str(path), "count": 1},
            "expect": {},
        }
    ]
    tf = node.get("transform")
    if isinstance(tf, list) and len(tf) == 13:
        steps.append({
            "id": f"{nid}_pose",
            "node_id": nid,
            "tool": "catia_set_component_transform",
            "args": {
                "component_name": f"${nid}_add.data.component",
                "transform_13": [float(x) for x in tf],
                "translation_unit": "m",
                "rotation_convention": "matrix",
                "verify": True,
            },
            "expect": {},
        })
    return steps


def lower_mate(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    mtype = str(node.get("mate_type", node.get("kind", "coincidence"))).lower()
    args: dict[str, Any] = {"type": mtype}
    if node.get("element1"):
        args["element1"] = node["element1"]
    if node.get("element2"):
        args["element2"] = node["element2"]
    if node.get("distance") is not None:
        args["value"] = m_to_mm(float(node["distance"]))
    elif node.get("angle") is not None:
        args["value"] = rad_to_deg(float(node["angle"]))
    if node.get("alignment"):
        args["orientation"] = str(node["alignment"]).lower()
    return [{"id": nid, "node_id": nid, "tool": "catia_add_assembly_constraint", "args": args, "expect": {}}]
