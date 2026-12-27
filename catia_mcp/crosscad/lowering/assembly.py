# -*- coding: utf-8 -*-
"""Assembly component (fixed pose) and 4-stage mate node lowering (zero COM)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, rad_to_deg

#: Deterministic mate solving order (CA-06):
#:   0 = grounding (fix / lock)
#:   1 = coaxial / concentric
#:   2 = contact / coincident / coincidence
#:   3 = offset / distance / parallel / perpendicular
#:   4 = angle / tangent / other
MATE_STAGE_ORDER: dict[str, int] = {
    "fix": 0,
    "lock": 0,
    "concentric": 1,
    "coaxial": 1,
    "contact": 2,
    "coincident": 2,
    "coincidence": 2,
    "offset": 3,
    "distance": 3,
    "parallel": 3,
    "perpendicular": 3,
    "angle": 4,
    "tangent": 4,
}

_MATE_TYPE_ALIASES: dict[str, str] = {
    "coaxial": "concentric",
    "coincident": "coincidence",
    "distance": "offset",
    "lock": "fix",
}


def mate_stage_for_type(mate_type: str) -> int:
    """Return deterministic solve stage (1..4) for a mate type."""
    key = str(mate_type or "").strip().lower()
    return MATE_STAGE_ORDER.get(key, 4)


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
                "verify": True,
            },
            "expect": {},
        })
    return steps


def _normalize_mate_element(elem: dict[str, Any], mtype: str) -> dict[str, Any]:
    out = dict(elem)
    if mtype == "concentric" and str(out.get("kind") or "").lower() == "face":
        geom = str(out.get("geometry") or "").lower()
        if not geom or geom == "cylinder":
            out["kind"] = "axis"
    return out


def lower_mate(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    raw_type = str(node.get("mate_type", node.get("kind", "coincidence"))).strip().lower()
    stage = mate_stage_for_type(raw_type)
    mtype = _MATE_TYPE_ALIASES.get(raw_type, raw_type)
    args: dict[str, Any] = {"type": mtype}
    if isinstance(node.get("element1"), dict):
        args["element1"] = _normalize_mate_element(node["element1"], mtype)
    elif node.get("element1"):
        args["element1"] = node["element1"]
    if isinstance(node.get("element2"), dict):
        args["element2"] = _normalize_mate_element(node["element2"], mtype)
    elif node.get("element2"):
        args["element2"] = node["element2"]
    if node.get("distance") is not None:
        args["value"] = m_to_mm(float(node["distance"]))
    elif node.get("angle") is not None:
        args["value"] = rad_to_deg(float(node["angle"]))
    if node.get("alignment"):
        args["orientation"] = str(node["alignment"]).lower()
    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_add_assembly_constraint",
        "args": args,
        "mate_stage": stage,
        "expect": {},
    }]
