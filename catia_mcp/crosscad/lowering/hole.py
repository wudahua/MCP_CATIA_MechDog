# -*- coding: utf-8 -*-
"""Hole node lowering (3D point+axis self-contained frame cut or sketch-based fallback)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, m_to_mm, vec_m_to_mm


def _orthonormal_uv_for_normal(axis: list[float] | tuple[float, ...]) -> tuple[list[float], list[float]]:
    """Build right-handed ``(u, v)`` with ``u × v == normalize(axis)``."""
    n = _norm(axis)
    ref = (1.0, 0.0, 0.0) if abs(_dot(n, (1.0, 0.0, 0.0))) < 0.9 else (0.0, 1.0, 0.0)
    u = _norm(_cross(ref, n))
    v = _norm(_cross(n, u))
    return [round(x, 9) for x in u], [round(x, 9) for x in v]


def lower_hole(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    diameter_m = node.get("diameter")
    if diameter_m is None and node.get("radius") is not None:
        diameter_m = float(node["radius"]) * 2.0
    diameter_mm = m_to_mm(float(diameter_m or 0.01))
    is_through = (
        bool(node.get("through", False))
        or bool(node.get("through_all", False))
        or str(node.get("end") or node.get("end_condition") or "").lower() == "through_all"
    )

    if isinstance(node.get("point"), (list, tuple)) and isinstance(node.get("axis"), (list, tuple)):
        origin_mm = vec_m_to_mm(node["point"])
        u_vec, v_vec = _orthonormal_uv_for_normal(node["axis"])
        pocket_args: dict[str, Any] = {
            "direction": "normal",
            "auto_flip": False,
        }
        if is_through:
            pocket_args["through_all"] = True
        else:
            pocket_args["depth"] = m_to_mm(float(node.get("depth", 0.01)))
        return [
            {
                "id": f"{nid}_sk",
                "node_id": nid,
                "tool": "catia_create_sketch",
                "args": {
                    "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                    "name": f"{nid}_sk",
                },
                "expect": {},
            },
            {
                "id": f"{nid}_circ",
                "node_id": nid,
                "tool": "catia_sketch_circle",
                "args": {"cx": 0.0, "cy": 0.0, "radius": diameter_mm * 0.5},
                "expect": {},
            },
            {
                "id": f"{nid}_close",
                "node_id": nid,
                "tool": "catia_close_sketch",
                "args": {},
                "expect": {},
            },
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_pocket",
                "args": pocket_args,
                "expect": {"delta_volume_sign": "-"},
            },
        ]

    args: dict[str, Any] = {"diameter": diameter_mm}
    if node.get("depth") is not None:
        args["depth"] = m_to_mm(float(node["depth"]))
    if is_through:
        args["through_all"] = True
    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_hole",
        "args": args,
        "expect": {"delta_volume_sign": "-"},
    }]
