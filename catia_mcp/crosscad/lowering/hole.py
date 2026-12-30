# -*- coding: utf-8 -*-
"""Hole node lowering (3D point+axis self-contained frame cut or sketch-based fallback)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, m_to_mm, vec_m_to_mm

_CANONICAL_DATUM_FRAMES: dict[str, tuple[list[float], list[float], list[float]]] = {
    "front": ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
    "top": ([1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]),
    "right": ([0.0, 0.0, -1.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0]),
}


def _orthonormal_uv_for_normal(axis: list[float] | tuple[float, ...]) -> tuple[list[float], list[float]]:
    """Build right-handed ``(u, v)`` with ``u × v == normalize(axis)``."""
    n = _norm(axis)
    ref = (1.0, 0.0, 0.0) if abs(_dot(n, (1.0, 0.0, 0.0))) < 0.9 else (0.0, 1.0, 0.0)
    u = _norm(_cross(ref, n))
    v = _norm(_cross(n, u))
    return [round(x, 9) for x in u], [round(x, 9) for x in v]


def _resolve_hole_on_frame(node: dict[str, Any]) -> tuple[list[float], list[float], list[float], float] | None:
    """Resolve ``hole.on`` (``datum``/``offset`` or ``frame``) + ``center`` (m) to mm frame."""
    on = node.get("on")
    if not isinstance(on, dict):
        return None
    offset_m = 0.0
    if isinstance(on.get("frame"), dict):
        fr = on["frame"]
        origin_m = [float(x) for x in fr["origin"]]
        xdir = [float(x) for x in fr["xdir"]]
        ydir = [float(x) for x in fr["ydir"]]
        offset_m = float(on.get("offset", 0.0))
    else:
        datum = str(on.get("datum") or "").strip().lower()
        spec = _CANONICAL_DATUM_FRAMES.get(datum)
        if spec is None:
            return None
        xdir, ydir, normal = spec
        offset_m = float(on.get("offset", 0.0))
        origin_m = [offset_m * c for c in normal]

    center = node.get("center")
    if isinstance(center, (list, tuple)) and len(center) == 2:
        u_m, v_m = float(center[0]), float(center[1])
        origin_m = [origin_m[i] + u_m * xdir[i] + v_m * ydir[i] for i in range(3)]
    return vec_m_to_mm(origin_m), list(xdir), list(ydir), offset_m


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

    raw_points = node.get("points")
    pts: list[list[float]] | None = None
    if isinstance(raw_points, list) and raw_points:
        pts = [list(p) for p in raw_points if isinstance(p, (list, tuple)) and len(p) == 3]
    elif isinstance(node.get("point"), (list, tuple)) and len(node["point"]) == 3:
        pts = [list(node["point"])]

    thread_spec = node.get("thread") if isinstance(node.get("thread"), dict) else None

    if pts and isinstance(node.get("axis"), (list, tuple)):
        p0 = pts[0]
        origin_mm = vec_m_to_mm(p0)
        u_vec, v_vec = _orthonormal_uv_for_normal(node["axis"])
        is_multi = len(pts) >= 2
        seed_id = f"{nid}_seed" if is_multi else nid

        steps: list[dict[str, Any]] = [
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
        ]
        if thread_spec is not None:
            steps.append({
                "id": f"{nid}_pt",
                "node_id": nid,
                "tool": "catia_sketch_point",
                "args": {"x": 0.0, "y": 0.0},
                "expect": {},
            })
        steps.append({
            "id": f"{nid}_close",
            "node_id": nid,
            "tool": "catia_close_sketch",
            "args": {},
            "expect": {},
        })

        if thread_spec is not None:
            hole_args: dict[str, Any] = {
                "sketch_name": f"{nid}_sk",
                "diameter": diameter_mm,
                "reverse": True,
                "threaded": True,
                "thread_diameter": m_to_mm(float(thread_spec["major_diameter"])),
                "thread_pitch": m_to_mm(float(thread_spec["pitch"])),
                "thread_side": str(thread_spec.get("handedness") or "right").strip().lower(),
            }
            if is_through:
                hole_args["through_all"] = True
            else:
                hole_args["depth"] = m_to_mm(float(node.get("depth", 0.01)))
            if thread_spec.get("depth") is not None:
                hole_args["thread_depth"] = m_to_mm(float(thread_spec["depth"]))
            steps.append({
                "id": seed_id,
                "node_id": seed_id,
                "tool": "catia_hole",
                "args": hole_args,
                "expect": {"delta_volume_sign": "-"},
            })
        else:
            pocket_args: dict[str, Any] = {
                "direction": "normal",
                "auto_flip": False,
            }
            if is_through:
                pocket_args["through_all"] = True
            else:
                pocket_args["depth"] = m_to_mm(float(node.get("depth", 0.01)))
            steps.append({
                "id": seed_id,
                "node_id": seed_id,
                "tool": "catia_pocket",
                "args": pocket_args,
                "expect": {"delta_volume_sign": "-"},
            })

        if is_multi:
            pts_sk_name = f"{nid}_pts_sk"
            steps.append({
                "id": f"{pts_sk_name}_create",
                "node_id": nid,
                "tool": "catia_create_sketch",
                "args": {
                    "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                    "name": pts_sk_name,
                },
                "expect": {},
            })
            # NEVER include (0, 0) in AddNewUserPattern locating sketch (B30 fails 0x80020009).
            for idx, pk in enumerate(pts[1:], start=1):
                diff_m = [float(pk[i]) - float(p0[i]) for i in range(3)]
                du_mm = round(m_to_mm(_dot(diff_m, u_vec)), 6)
                dv_mm = round(m_to_mm(_dot(diff_m, v_vec)), 6)
                steps.append({
                    "id": f"{pts_sk_name}_p{idx}",
                    "node_id": nid,
                    "tool": "catia_sketch_point",
                    "args": {"x": du_mm, "y": dv_mm},
                    "expect": {},
                })
            steps.append({
                "id": f"{pts_sk_name}_close",
                "node_id": nid,
                "tool": "catia_close_sketch",
                "args": {},
                "expect": {},
            })
            steps.append({
                "id": nid,
                "node_id": nid,
                "tool": "catia_user_pattern",
                "args": {
                    "feature_name": f"$node.{seed_id}",
                    "sketch_name": pts_sk_name,
                    "count": len(pts) - 1,
                },
                "expect": {"delta_volume_sign": "-"},
            })
            ctx.setdefault("warnings", []).append({
                "code": "FEATURE_SUBSTITUTION_MULTIPOINT_HOLE_TO_USER_PATTERN",
                "node_id": nid,
                "message": (
                    f"Lowered multi-point hole '{nid}' ({len(pts)} points) to seed "
                    f"feature '{seed_id}' + catia_user_pattern ({len(pts) - 1} copies)."
                ),
            })
        return steps

    on_frame = _resolve_hole_on_frame(node)
    if on_frame is not None:
        origin_mm, u_vec, v_vec, offset_m = on_frame
        pocket_args = {
            "direction": "reverse" if offset_m > 0.0 else "normal",
            "auto_flip": True,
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
