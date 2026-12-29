# -*- coding: utf-8 -*-
"""Profile 1.2 primitive & surface node lowering (box, surface_planar, surface_cut)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, m_to_mm, rad_to_deg, vec_m_to_mm
from catia_mcp.results import ArgumentRejected

_CANONICAL_PLANES = (
    ("xy", (0.0, 0.0, 1.0), 2),
    ("yz", (1.0, 0.0, 0.0), 0),
    ("zx", (0.0, 1.0, 0.0), 1),
)


def _axis_letter(vec: list[float] | tuple[float, ...], default: str = "y") -> str:
    if len(vec) >= 3:
        ax = [(abs(float(vec[0])), "x"), (abs(float(vec[1])), "y"), (abs(float(vec[2])), "z")]
        mag, name = max(ax)
        if mag > 0.9:
            return name
    return default


def lower_box(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``box`` (meters -> mm) to sketch + rectangle + pad.

    Honors CrossCAD-IR ``spec/UNITS_AND_FRAMES.md`` §2.1:
      * Explicit ``frame`` takes precedence.
      * Otherwise ``ref: {datum, offset?}`` selects ``front`` (+Z, default),
        ``top`` (+Y), or ``right`` (+X).
      * Omitting ``ref`` / ``ref.datum`` defaults to ``front`` (XY plane,
        centered in XY, extruded ``+Z`` from ``0`` to ``height``).
    """
    nid = str(node["id"])
    w_mm = m_to_mm(float(node["width"]))
    d_mm = m_to_mm(float(node["depth"]))
    h_mm = m_to_mm(float(node["height"]))

    frame = node.get("frame")
    ref = node.get("ref") if isinstance(node.get("ref"), dict) else None
    if isinstance(frame, dict):
        origin_mm = vec_m_to_mm(frame["origin"])
        u_vec = [float(x) for x in frame["xdir"]]
        v_vec = [float(x) for x in frame["ydir"]]
    elif ref and ref.get("datum"):
        datum = str(ref["datum"]).strip().lower()
        off_mm = m_to_mm(float(ref.get("offset", 0.0) or 0.0))
        if datum == "top":
            origin_mm = [0.0, off_mm, 0.0]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 0.0, -1.0]
        elif datum == "right":
            origin_mm = [off_mm, 0.0, 0.0]
            u_vec = [0.0, 1.0, 0.0]
            v_vec = [0.0, 0.0, 1.0]
        else:  # "front" (default)
            origin_mm = [0.0, 0.0, off_mm]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 1.0, 0.0]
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


def _resolve_surface_revolve_axis(
    raw_axis: Any,
    sketch_id: str,
    nid: str,
    angle1_deg: float,
    angle2_deg: float,
    ctx: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    """Resolve ``surface_revolve.axis`` (PR #49 2D segment dict or legacy string/omitted)."""
    if raw_axis is None or (isinstance(raw_axis, str) and not raw_axis.strip()):
        frame = (ctx.get("sketch_frames") or {}).get(sketch_id) or {}
        return [], _axis_letter(frame.get("ydir") or [0.0, 1.0, 0.0], default="y")

    if isinstance(raw_axis, dict):
        if not all(k in raw_axis for k in ("x1", "y1", "x2", "y2")):
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis object must specify x1, y1, x2, y2.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        try:
            x1 = float(raw_axis["x1"])
            y1 = float(raw_axis["y1"])
            x2 = float(raw_axis["x2"])
            y2 = float(raw_axis["y2"])
        except (TypeError, ValueError) as exc:
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis endpoints must be numeric.",
                code="BAD_ARGUMENT",
                stage="validate",
            ) from exc
        if math.hypot(x2 - x1, y2 - y1) <= 1e-12:
            raise ArgumentRejected(
                f"surface_revolve node {nid!r} axis segment endpoints must not coincide.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        frame = (ctx.get("sketch_frames") or {}).get(sketch_id)
        if isinstance(frame, dict) and all(k in frame for k in ("origin", "xdir", "ydir")):
            origin_mm = vec_m_to_mm(frame["origin"])
            u_vec = [float(c) for c in frame["xdir"]]
            v_vec = [float(c) for c in frame["ydir"]]
        else:
            origin_mm = [0.0, 0.0, 0.0]
            u_vec = [1.0, 0.0, 0.0]
            v_vec = [0.0, 1.0, 0.0]

        x1_mm, y1_mm = m_to_mm(x1), m_to_mm(y1)
        x2_mm, y2_mm = m_to_mm(x2), m_to_mm(y2)
        p1_mm = [round(origin_mm[i] + x1_mm * u_vec[i] + y1_mm * v_vec[i], 9) for i in range(3)]
        p2_mm = [round(origin_mm[i] + x2_mm * u_vec[i] + y2_mm * v_vec[i], 9) for i in range(3)]

        d_vec = _norm([p2_mm[i] - p1_mm[i] for i in range(3)])
        cross_od = _cross(p1_mm, d_vec)
        dist_origin = math.sqrt(sum(c * c for c in cross_od))
        is_full_turn = abs(angle1_deg + angle2_deg - 360.0) <= 1e-4
        if dist_origin <= 1e-6:
            for idx, letter in ((0, "x"), (1, "y"), (2, "z")):
                if d_vec[idx] > 0.999999 or (is_full_turn and abs(d_vec[idx]) > 0.999999):
                    return [], letter

        line_name = f"{nid}_axis"
        line_step = {
            "id": line_name,
            "node_id": nid,
            "tool": "catia_gsd_line",
            "args": {"point1": p1_mm, "point2": p2_mm, "name": line_name},
            "expect": {},
        }
        return [line_step], line_name

    if isinstance(raw_axis, str):
        return [], raw_axis.strip()

    raise ArgumentRejected(
        f"surface_revolve node {nid!r} axis must be an {{x1, y1, x2, y2}} object or string.",
        code="BAD_ARGUMENT",
        stage="validate",
    )


def lower_surface_revolve(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.1/1.3 ``surface_revolve`` to ``catia_gsd_revolve``."""
    nid = str(node["id"])
    sketch = str(node.get("sketch") or "")
    if not sketch:
        raise ArgumentRejected(
            f"surface_revolve node {nid!r} missing required 'sketch' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    angle1_deg = round(rad_to_deg(float(node.get("angle", 2.0 * math.pi))), 6)
    angle2_deg = round(rad_to_deg(float(node.get("angle2", 0.0))), 6)
    pre_steps, axis_ref = _resolve_surface_revolve_axis(
        node.get("axis"), sketch, nid, angle1_deg, angle2_deg, ctx
    )
    return pre_steps + [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_revolve",
            "args": {
                "profile": sketch,
                "axis": axis_ref,
                "angle1": angle1_deg,
                "angle2": angle2_deg,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_sweep(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``sweep`` (boss via GSD sweep + CloseSurface or solid tube; cut via sweep_cut)."""
    nid = str(node["id"])
    path = str(node.get("path") or "")
    if not path:
        raise ArgumentRejected(
            f"sweep node {nid!r} missing required 'path' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    op = str(node.get("operation", "boss")).strip().lower()
    sketch = node.get("sketch")
    circ_d = node.get("circular_diameter")

    if op == "cut":
        if not sketch:
            raise ArgumentRejected(
                f"sweep cut node {nid!r} requires a 'sketch' profile reference.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_sweep_cut",
                "args": {"profile": str(sketch), "guide": path},
                "expect": {},
            }
        ]

    if circ_d is not None:
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_solid_tube",
                "args": {"curve": path, "radius": m_to_mm(float(circ_d)) * 0.5, "name": nid},
                "expect": {},
            }
        ]

    if not sketch:
        raise ArgumentRejected(
            f"sweep boss node {nid!r} requires either 'sketch' or 'circular_diameter'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    surf_name = f"{nid}_surf"
    return [
        {
            "id": surf_name,
            "node_id": nid,
            "tool": "catia_gsd_sweep",
            "args": {"profile": str(sketch), "guide": path, "name": surf_name},
            "expect": {},
        },
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_close_surface",
            "args": {"surface": surf_name},
            "expect": {},
        },
    ]


def lower_surface_planar(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2/1.3 ``surface_planar``.

    When referenced by ``surface_offset`` (Profile 1.3 open offset sheet) and
    backed by a rectangular sketch, emits a bounded planar sheet via
    ``catia_gsd_line`` + ``catia_gsd_extrude`` so its measured surface area is
    exact. Otherwise keeps the infinite datum plane path used by ``surface_cut``.
    """
    nid = str(node["id"])
    sk_id = str(node["sketch"]) if node.get("sketch") else ""
    frame = node.get("frame")
    if frame is None and sk_id:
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

    # Bounded open sheet path for surface_offset consumers.
    if nid in (ctx.get("bounded_planar_surfaces") or set()) and sk_id:
        sk_node = (ctx.get("sketch_nodes") or {}).get(sk_id) or {}
        prof = sk_node.get("profile") or []
        if len(prof) == 1 and isinstance(prof[0], dict) and prof[0].get("kind") == "rectangle":
            rect = prof[0]
            cx = m_to_mm(float(rect.get("cx", 0.0)))
            cy = m_to_mm(float(rect.get("cy", 0.0)))
            w_mm = m_to_mm(float(rect["width"]))
            h_mm = m_to_mm(float(rect["height"]))
            u_min = cx - w_mm * 0.5
            u_max = cx + w_mm * 0.5
            v_min = cy - h_mm * 0.5
            p1 = [origin_mm[i] + u_min * u_vec[i] + v_min * v_vec[i] for i in range(3)]
            p2 = [origin_mm[i] + u_max * u_vec[i] + v_min * v_vec[i] for i in range(3)]
            edge_sk_name = f"{nid}_edge_sk"
            ctx.setdefault("bounded_surface_normals", {})[nid] = normal
            return [
                {
                    "id": f"{edge_sk_name}_create",
                    "node_id": nid,
                    "tool": "catia_create_sketch",
                    "args": {
                        "plane": {"type": "frame", "origin": origin_mm, "u": u_vec, "v": v_vec},
                        "name": edge_sk_name,
                    },
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_line",
                    "node_id": nid,
                    "tool": "catia_sketch_line",
                    "args": {"x1": u_min, "y1": v_min, "x2": u_max, "y2": v_min},
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_w_cst",
                    "node_id": nid,
                    "tool": "catia_sketch_constraint",
                    "args": {"type": "distance", "geometry_index_1": 2, "value": w_mm},
                    "expect": {},
                },
                {
                    "id": f"{edge_sk_name}_close",
                    "node_id": nid,
                    "tool": "catia_close_sketch",
                    "args": {},
                    "expect": {},
                },
                {
                    "id": nid,
                    "node_id": nid,
                    "tool": "catia_gsd_extrude",
                    "args": {
                        "profile": edge_sk_name,
                        "direction": v_vec,
                        "limit1": h_mm,
                        "limit2": 0.0,
                        "name": nid,
                    },
                    "expect": {},
                },
            ]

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


def lower_surface_offset(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.3 open ``surface_offset`` (``closed=false``) to ``catia_gsd_offset_surface``."""
    nid = str(node["id"])
    surface = str(node.get("surface") or "")
    if not surface:
        raise ArgumentRejected(
            f"surface_offset node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if node.get("closed") is True:
        raise ArgumentRejected(
            f"surface_offset node {nid!r} forbids closed=true (Profile 1.3 requires open offset sheet).",
            code="CROSSCAD_PROFILE_INVALID",
            stage="validate",
        )
    dist_mm = m_to_mm(float(node["distance"]))
    reverse = bool(node.get("reverse", False))
    if surface in (ctx.get("bounded_surface_normals") or {}):
        # B30 SP0 measured: HybridShapeExtrude sheet from edge+v has -sketch_normal
        # orientation, so AddNewOffset(reverse=True) moves along +sketch_normal.
        reverse = not reverse
    if dist_mm < 0.0:
        dist_mm = abs(dist_mm)
        reverse = not reverse
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_offset_surface",
            "args": {
                "surface": surface,
                "offset": dist_mm,
                "reverse": reverse,
                "name": nid,
            },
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


def lower_loft(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower CrossCAD-IR ``loft`` (``profiles[]``) to ``catia_solid_loft``."""
    nid = str(node["id"])
    profiles = node.get("profiles") or node.get("sections") or []
    if not isinstance(profiles, list) or len(profiles) < 2:
        raise ArgumentRejected(
            f"loft node {nid!r} requires at least 2 profile sketch references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_solid_loft",
            "args": {"sections": [str(p) for p in profiles], "name": nid},
            "expect": {"delta_volume_sign": "+"},
        }
    ]


def lower_surface_sweep(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``surface_sweep`` to an open ``catia_gsd_sweep`` surface."""
    nid = str(node["id"])
    sketch = str(node.get("sketch") or "").strip()
    path = str(node.get("path") or "").strip()
    if not sketch or not path:
        raise ArgumentRejected(
            f"surface_sweep node {nid!r} requires both 'sketch' and 'path' references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    if sketch == path:
        raise ArgumentRejected(
            f"surface_sweep node {nid!r} requires distinct 'sketch' and 'path' references.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_sweep",
            "args": {"profile": sketch, "guide": path, "name": nid},
            "expect": {},
        }
    ]


def lower_trim_surface(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``trim_surface`` to ``catia_gsd_split`` (with ``keep_point``) or mutual ``catia_gsd_trim``."""
    nid = str(node["id"])
    pick_points = node.get("pick_points")
    if not isinstance(pick_points, list) or not pick_points:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} requires non-empty 'pick_points' (3D coordinates in meters).",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    raw_pick = pick_points[0]
    if not isinstance(raw_pick, (list, tuple)) or len(raw_pick) != 3:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} pick_points[0] must be a 3-element coordinate array.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    bodies = [str(b) for b in (node.get("surface_bodies") or []) if str(b).strip()]
    if bool(node.get("mutual", False)):
        if len(bodies) < 2:
            raise ArgumentRejected(
                f"trim_surface node {nid!r} with mutual=true requires at least 2 surface_bodies.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        return [
            {
                "id": nid,
                "node_id": nid,
                "tool": "catia_gsd_trim",
                "args": {"element1": bodies[0], "element2": bodies[1], "name": nid},
                "expect": {},
            }
        ]

    target = str(node.get("surface") or (bodies[0] if bodies else "")).strip()
    cutter = str(node.get("trim_tool") or (bodies[1] if len(bodies) >= 2 else "")).strip()
    if not target or not cutter:
        raise ArgumentRejected(
            f"trim_surface node {nid!r} requires target surface ('surface' or surface_bodies[0]) "
            "and cutter ('trim_tool' or surface_bodies[1]).",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    pick_mm = vec_m_to_mm(raw_pick)
    keep_side = bool(node.get("keep", True))
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_split",
            "args": {
                "element": target,
                "cutter": cutter,
                "keep_point": pick_mm,
                "keep_side": keep_side,
                "name": nid,
            },
            "expect": {},
        }
    ]


def lower_thicken(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower ``thicken`` per D6 (``side='both'`` => ``T`` per side, ``2T`` total)."""
    nid = str(node["id"])
    surface = str(node.get("surface") or "").strip()
    if not surface:
        raise ArgumentRejected(
            f"thicken node {nid!r} missing required 'surface' reference.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    try:
        t_m = float(node["thickness"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ArgumentRejected(
            f"thicken node {nid!r} requires positive numeric 'thickness' (meters).",
            code="BAD_ARGUMENT",
            stage="validate",
        ) from exc
    if t_m <= 0.0:
        raise ArgumentRejected(
            f"thicken node {nid!r} thickness must be > 0, got {t_m}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    side = str(node.get("side") or "side1").strip().lower()
    if side not in ("side1", "side2", "both"):
        raise ArgumentRejected(
            f"thicken node {nid!r} side must be 'side1', 'side2', or 'both', got {side!r}.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    t_mm = m_to_mm(t_m)
    if side == "side1":
        t1, t2 = t_mm, 0.0
    elif side == "side2":
        t1, t2 = 0.0, t_mm
    else:
        t1, t2 = t_mm, t_mm
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_gsd_thick_surface",
            "args": {
                "surface": surface,
                "thickness1": t1,
                "thickness2": t2,
            },
            "expect": {},
        }
    ]
