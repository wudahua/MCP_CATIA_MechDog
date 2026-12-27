# -*- coding: utf-8 -*-
"""Profile 1.2 primitive & surface node lowering (box, surface_planar, surface_cut)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected

_CANONICAL_PLANES = (
    ("xy", (0.0, 0.0, 1.0), 2),
    ("yz", (1.0, 0.0, 0.0), 0),
    ("zx", (0.0, 1.0, 0.0), 1),
)


def lower_box(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``box`` (meters -> mm) to sketch + rectangle + pad.

    Matches CrossCAD-IR ``surface_cut_var_fillet.json`` convention:
    centered in XY (``[-w/2, w/2] x [-d/2, d/2]``) and extruded along ``+Z``
    from ``z = 0`` to ``z = height`` (unless an explicit ``frame`` or ``origin``
    overrides it).
    """
    nid = str(node["id"])
    w_mm = m_to_mm(float(node["width"]))
    d_mm = m_to_mm(float(node["depth"]))
    h_mm = m_to_mm(float(node["height"]))

    frame = node.get("frame")
    if isinstance(frame, dict):
        origin_mm = vec_m_to_mm(frame["origin"])
        u_vec = [float(x) for x in frame["xdir"]]
        v_vec = [float(x) for x in frame["ydir"]]
    else:
        raw_origin = node.get("origin") or node.get("center") or [0.0, 0.0, 0.0]
        origin_mm = vec_m_to_mm(raw_origin)
        u_vec = [1.0, 0.0, 0.0]
        v_vec = [0.0, 1.0, 0.0]

    hw = w_mm * 0.5
    hd = d_mm * 0.5
    sk_name = f"{nid}_sketch"
    return [
        {
            "id": f"{nid}_sk_create",
            "node_id": nid,
            "tool": "catia_create_sketch",
            "args": {
                "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                "name": sk_name,
            },
            "expect": {},
        },
        {
            "id": f"{nid}_rect",
            "node_id": nid,
            "tool": "catia_sketch_rectangle",
            "args": {"x1": -hw, "y1": -hd, "x2": hw, "y2": hd},
            "expect": {},
        },
        {
            "id": f"{nid}_sk_close",
            "node_id": nid,
            "tool": "catia_close_sketch",
            "args": {},
            "expect": {},
        },
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_pad",
            "args": {
                "sketch_name": sk_name,
                "height": h_mm,
                "direction": "normal",
                "auto_flip": False,
            },
            "expect": {},
        },
    ]


def lower_surface_planar(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``surface_planar`` to a GSD datum plane.

    ``catia_gsd_fill`` rejects raw 4-line rectangle sketches on B30 SP0; an
    infinite datum plane splits any solid cleanly with ``catia_split_solid``.
    """
    nid = str(node["id"])
    frame = node.get("frame")
    if frame is None and node.get("sketch"):
        sk_id = str(node["sketch"])
        frame = (ctx.get("sketch_frames") or {}).get(sk_id)
    if not isinstance(frame, dict):
        raise ArgumentRejected(
            f"surface_planar node {nid!r} requires a resolved sketch frame or explicit 'frame'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    origin_mm = vec_m_to_mm(frame["origin"])
    u_vec = [float(x) for x in frame["xdir"]]
    v_vec = [float(x) for x in frame["ydir"]]
    normal = _norm(_cross(u_vec, v_vec))
    ctx.setdefault("surface_normals", {})[nid] = normal

    for plane_name, canonical_n, axis_idx in _CANONICAL_PLANES:
        dot_val = _dot(normal, canonical_n)
        if abs(dot_val) > 0.999:
            offset_mm = float(origin_mm[axis_idx])
            ctx.setdefault("surface_flip", {})[nid] = dot_val < 0.0
            return [
                {
                    "id": nid,
                    "node_id": nid,
                    "tool": "catia_gsd_plane_offset",
                    "args": {
                        "base_plane": plane_name,
                        "offset": offset_mm,
                        "name": nid,
                    },
                    "expect": {},
                }
            ]

    # Oblique plane: 3 points (origin, origin + u, origin + v)
    p1 = origin_mm
    p2 = [origin_mm[i] + u_vec[i] * 100.0 for i in range(3)]
    p3 = [origin_mm[i] + v_vec[i] * 100.0 for i in range(3)]
    ctx.setdefault("surface_flip", {})[nid] = False
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_plane_3points",
            "args": {"point1": p1, "point2": p2, "point3": p3, "name": nid},
            "expect": {},
        }
    ]


def lower_surface_cut(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``surface_cut`` to ``catia_split_solid``.

    Empirically calibrated on CATIA V5-6R2020 (B30 SP0) against
    ``conformance/valid/core/surface_cut_var_fillet.json`` (edge anchor
    ``[0.04, 0.03, 0.007]``):
      * ``side == 'positive'`` cuts away ``+normal`` and keeps ``-normal`` -> ``keep='back'``
      * ``side == 'negative'`` cuts away ``-normal`` and keeps ``+normal`` -> ``keep='front'``
    If the backing datum plane normal was inverted relative to the sketch frame
    normal (``surface_flip[surface] == True``), ``keep`` flips accordingly.
    """
    nid = str(node["id"])
    surface = str(node.get("surface") or "")
    if not surface:
        raise ArgumentRejected(
            f"surface_cut node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    side = str(node.get("side") or "positive").strip().lower()
    if side not in ("positive", "negative"):
        raise ArgumentRejected(
            f"surface_cut node {nid!r} side must be 'positive' or 'negative', got {side!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    keep = "back" if side == "positive" else "front"
    if (ctx.get("surface_flip") or {}).get(surface, False):
        keep = "front" if keep == "back" else "back"
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_split_solid",
            "args": {"cutter": surface, "keep": keep},
            "expect": {},
        }
    ]
