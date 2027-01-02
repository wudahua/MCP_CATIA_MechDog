# -*- coding: utf-8 -*-
"""Extrude node lowering (Pad/Pocket with explicit direction basis & auto_flip=False)."""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.guards import build_volume_expect
from catia_mcp.crosscad.units import m_to_mm, resolve_extrude_direction, vec_m_to_mm


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _normalize_region_anchors(raw_anchors: Any) -> list[dict[str, Any]]:
    """Normalize ``region_anchors[]`` per CrossCAD-IR PR #16 (§5.5).

    Supports both equivalent 2D alias pairs:
      - ``point_2d`` <-> ``interior_point`` (meters -> mm)
      - ``excluded_regions`` <-> ``exclude_points`` (meters -> mm)
    Prefers 2D sketch-frame selection over 3D centroid fallbacks (``center``/``near``).
    """
    if not isinstance(raw_anchors, list):
        return []
    out: list[dict[str, Any]] = []
    for entry in raw_anchors:
        if not isinstance(entry, dict):
            continue
        item: dict[str, Any] = {}
        pt2 = (
            entry.get("point_2d")
            if entry.get("point_2d") is not None
            else entry.get("interior_point")
        )
        if (
            isinstance(pt2, (list, tuple))
            and len(pt2) == 2
            and _is_num(pt2[0])
            and _is_num(pt2[1])
        ):
            item["point_2d_mm"] = [m_to_mm(float(pt2[0])), m_to_mm(float(pt2[1]))]
            item["selection_basis"] = "sketch_2d"

        raw_excl = (
            entry.get("excluded_points")
            if entry.get("excluded_points") is not None
            else (
                entry.get("excluded_regions")
                if entry.get("excluded_regions") is not None
                else entry.get("exclude_points")
            )
        )
        excl_mm: list[list[float]] = []
        if isinstance(raw_excl, list):
            for ex in raw_excl:
                if (
                    isinstance(ex, (list, tuple))
                    and len(ex) == 2
                    and _is_num(ex[0])
                    and _is_num(ex[1])
                ):
                    excl_mm.append([m_to_mm(float(ex[0])), m_to_mm(float(ex[1]))])
                elif isinstance(ex, dict):
                    ep = (
                        ex.get("point_2d")
                        if ex.get("point_2d") is not None
                        else ex.get("interior_point")
                    )
                    if (
                        isinstance(ep, (list, tuple))
                        and len(ep) == 2
                        and _is_num(ep[0])
                        and _is_num(ep[1])
                    ):
                        excl_mm.append([m_to_mm(float(ep[0])), m_to_mm(float(ep[1]))])
        if excl_mm:
            item["excluded_points_2d_mm"] = excl_mm

        if entry.get("expected_area_m2") is not None and _is_num(entry.get("expected_area_m2")):
            item["expected_area_mm2"] = float(entry["expected_area_m2"]) * 1e6

        fb = entry.get("center") if entry.get("center") is not None else entry.get("near")
        if (
            isinstance(fb, (list, tuple))
            and len(fb) == 3
            and all(_is_num(c) for c in fb)
        ):
            item["fallback_3d_mm"] = vec_m_to_mm(fb)
            if "point_2d_mm" not in item:
                item["selection_basis"] = "3d_fallback"

        if item:
            out.append(item)
    return out


def lower_extrude(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    sk_id = str(node["sketch"])
    op = str(node.get("operation", "boss")).lower()
    tool = "catia_pad" if op == "boss" else "catia_pocket"
    end_cond = str(node.get("end") or node.get("end_condition") or "blind").lower()
    depth_m = node.get("depth", 0.0)
    depth_mm = m_to_mm(float(depth_m)) if depth_m is not None else 0.0

    basis = str(
        node.get("extrude_direction_basis")
        or ctx.get("extrude_direction_basis")
        or "sketch_frame"
    )
    reversed_flag = bool(node.get("reversed", False))
    frame = ctx["sketch_frames"].get(sk_id)
    datum_hint = ctx["sketch_datum_hints"].get(sk_id)
    offset_m = (ctx.get("sketch_offsets") or {}).get(sk_id)
    dir_warnings: list[str] = []
    if frame is not None:
        world_dir, extrude_dir, dir_warnings = resolve_extrude_direction(
            frame, basis, reversed_flag, datum_hint=datum_hint, offset_m=offset_m
        )
    else:
        world_dir = (0.0, 0.0, -1.0 if reversed_flag else 1.0)
        extrude_dir = "reverse" if reversed_flag else "normal"

    for wcode in dir_warnings:
        ctx.setdefault("warnings", []).append({
            "code": wcode,
            "node_id": nid,
            "message": (
                "canonical_datum outward-offset backface kept sketch frame normal "
                "(spec/UNITS_AND_FRAMES.md §3)."
            ),
        })

    allow_zero_delta = (
        tool == "catia_pad" and "CROSSCAD_OFFSET_FACE_FLIPPED_FRAME_KEPT" in dir_warnings
    )

    end2_cond = str(node.get("end2") or "").strip().lower()
    depth2_m = node.get("depth2")
    depth2_mm = m_to_mm(float(depth2_m)) if depth2_m is not None else 0.0
    draft_m_rad = float(node.get("draft_angle") or 0.0) if _is_num(node.get("draft_angle")) else 0.0
    draft_deg = math.degrees(draft_m_rad) if abs(draft_m_rad) > 1e-12 else 0.0
    flip_outer = bool(node.get("flip_side_to_cut", False))
    is_thin = bool(node.get("thin", False))

    if is_thin or draft_deg > 1e-9 or flip_outer:
        sk_node = (ctx.get("sketch_nodes") or {}).get(sk_id)
        sk_prof = (sk_node.get("profile") if isinstance(sk_node, dict) else None) or []
        if isinstance(sk_prof, dict):
            sk_prof = list(sk_prof.get("entities") or [])
        frame_mm = None
        if isinstance(frame, dict):
            frame_mm = {
                "origin_mm": vec_m_to_mm(frame.get("origin") or [0.0, 0.0, 0.0]),
                "xdir": [float(c) for c in (frame.get("xdir") or [1.0, 0.0, 0.0])],
                "ydir": [float(c) for c in (frame.get("ydir") or [0.0, 1.0, 0.0])],
            }
        v15_args: dict[str, Any] = {
            "operation": op,
            "end": end_cond,
            "depth_mm": depth_mm,
            "end2": end2_cond or None,
            "depth2_mm": depth2_mm,
            "reversed": reversed_flag,
            "direction": extrude_dir,
            "world_dir": [round(float(x), 6) for x in world_dir],
            "sketch_frame": frame_mm,
            "sketch_profile": sk_prof,
            "draft_angle_deg": draft_deg,
            "draft_outward": bool(node.get("draft_outward", False)),
            "flip_side_to_cut": flip_outer,
            "thin": is_thin,
            "thin_type": str(node.get("thin_type") or "one_direction").strip().lower() if is_thin else None,
            "thin_thickness_mm": m_to_mm(float(node.get("thin_thickness") or 0.0)) if is_thin else 0.0,
            "thin_thickness2_mm": m_to_mm(float(node.get("thin_thickness2") or 0.0)) if is_thin else 0.0,
        }
        return [{
            "id": nid,
            "node_id": nid,
            "tool": "_catia_extrude_v15",
            "args": v15_args,
            "expect": {
                **build_volume_expect(operation=op),
                "world_extrude_dir": [round(float(x), 6) for x in world_dir],
                "extrude_direction_basis": basis,
            },
        }]

    args: dict[str, Any] = {
        "auto_flip": False,
        "direction": extrude_dir,
    }
    if allow_zero_delta:
        args["allow_zero_delta"] = True
    if end_cond == "through_all" and not end2_cond:
        args["through_all"] = True
    elif end2_cond and depth2_mm > 0.0:
        args["limit1"] = depth_mm
        args["limit2"] = depth2_mm
    else:
        if tool == "catia_pad":
            args["height"] = depth_mm
        else:
            args["depth"] = depth_mm
        if end_cond == "mid_plane":
            args["symmetric"] = True

    expect: dict[str, Any] = {
        **build_volume_expect(operation=op),
        "world_extrude_dir": [round(float(x), 6) for x in world_dir],
        "extrude_direction_basis": basis,
    }
    if allow_zero_delta:
        expect["allow_zero_delta"] = True

    if node.get("region_anchors"):
        norm_anchors = _normalize_region_anchors(node["region_anchors"])
        if norm_anchors:
            expect["region_anchors_mm"] = norm_anchors
            ctx.setdefault("warnings", []).append({
                "code": "REGION_ANCHORS_2D_NORMALIZED",
                "node_id": nid,
                "message": (
                    "Normalized region_anchors[] using authoritative 2D sketch-frame coordinates "
                    "(point_2d/interior_point, excluded_regions/exclude_points) in mm "
                    "(CrossCAD-IR spec/EXCHANGE_PROFILE.md §5.5)."
                ),
            })

    return [{
        "id": nid,
        "node_id": nid,
        "tool": tool,
        "args": args,
        "expect": expect,
    }]


def _sketch_midpoint_world_mm(sk_node: dict[str, Any] | None, frame: dict[str, Any] | None) -> list[float] | None:
    if not isinstance(sk_node, dict) or not isinstance(frame, dict):
        return None
    prof = sk_node.get("profile") or []
    pts_2d: list[tuple[float, float]] = []
    for ent in prof:
        if not isinstance(ent, dict):
            continue
        if ent.get("kind") == "line" and all(_is_num(ent.get(k)) for k in ("x1", "y1", "x2", "y2")):
            pts_2d.append((float(ent["x1"]), float(ent["y1"])))
            pts_2d.append((float(ent["x2"]), float(ent["y2"])))
    if not pts_2d:
        return None
    mx = sum(p[0] for p in pts_2d) / len(pts_2d)
    my = sum(p[1] for p in pts_2d) / len(pts_2d)
    org = frame.get("origin") or [0.0, 0.0, 0.0]
    u = frame.get("xdir") or [1.0, 0.0, 0.0]
    v = frame.get("ydir") or [0.0, 1.0, 0.0]
    return [
        m_to_mm(float(org[i]) + mx * float(u[i]) + my * float(v[i]))
        for i in range(3)
    ]


def _sketch_normal(frame: dict[str, Any] | None) -> list[float] | None:
    if not isinstance(frame, dict):
        return None
    u = frame.get("xdir")
    v = frame.get("ydir")
    if not (isinstance(u, (list, tuple)) and len(u) == 3 and isinstance(v, (list, tuple)) and len(v) == 3):
        return None
    ux, uy, uz = float(u[0]), float(u[1]), float(u[2])
    vx, vy, vz = float(v[0]), float(v[1]), float(v[2])
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = (nx * nx + ny * ny + nz * nz) ** 0.5
    if mag <= 1e-12:
        return None
    return [nx / mag, ny / mag, nz / mag]


def orient_sketch_for_single_side_normal_rib(
    sk_node: dict[str, Any],
    rib_node: dict[str, Any],
) -> dict[str, Any]:
    """Ensure a single-sided ``normal_to_sketch`` rib sketch line faces ``thickness_direction``.

    Measured on CATIA V5-6R2020 (B30 SP0): ``AddNewStiffener(IsFromTop=True,
    IsSymmetric=False)`` ignores ``ReverseThickness()`` and always thickens to
    the **left** of the open sketch line (``n_left = n_sketch x t_line``).
    Reversing the line direction ``(x1, y1) <-> (x2, y2)`` deterministically
    flips the single-sided thickness across the sketch centerline.
    """
    if str(rib_node.get("direction") or "").strip().lower() != "normal_to_sketch":
        return sk_node
    if str(rib_node.get("thickness_side") or "").strip().lower() not in ("side1", "side2"):
        return sk_node
    thk_dir = rib_node.get("thickness_direction")
    if not (isinstance(thk_dir, (list, tuple)) and len(thk_dir) == 3):
        return sk_node
    frame = sk_node.get("frame")
    sk_norm = _sketch_normal(frame)
    if sk_norm is None or not isinstance(frame, dict):
        return sk_node
    prof = sk_node.get("profile") or []
    first_line = next(
        (
            e for e in prof
            if isinstance(e, dict)
            and e.get("kind") == "line"
            and all(_is_num(e.get(k)) for k in ("x1", "y1", "x2", "y2"))
        ),
        None,
    )
    if first_line is None:
        return sk_node
    u = frame.get("xdir") or [1.0, 0.0, 0.0]
    v = frame.get("ydir") or [0.0, 1.0, 0.0]
    du = float(first_line["x2"]) - float(first_line["x1"])
    dv = float(first_line["y2"]) - float(first_line["y1"])
    tw = [du * float(u[i]) + dv * float(v[i]) for i in range(3)]
    tmag = (tw[0] * tw[0] + tw[1] * tw[1] + tw[2] * tw[2]) ** 0.5
    if tmag <= 1e-12:
        return sk_node
    tx, ty, tz = tw[0] / tmag, tw[1] / tmag, tw[2] / tmag
    # n_left = n_sketch x t_world
    lx = sk_norm[1] * tz - sk_norm[2] * ty
    ly = sk_norm[2] * tx - sk_norm[0] * tz
    lz = sk_norm[0] * ty - sk_norm[1] * tx
    dot_val = lx * float(thk_dir[0]) + ly * float(thk_dir[1]) + lz * float(thk_dir[2])
    if dot_val >= 0.0:
        return sk_node

    rev_prof: list[Any] = []
    for ent in reversed(prof):
        if isinstance(ent, dict) and ent.get("kind") == "line":
            cp = dict(ent)
            cp["x1"], cp["y1"], cp["x2"], cp["y2"] = ent["x2"], ent["y2"], ent["x1"], ent["y1"]
            rev_prof.append(cp)
        else:
            rev_prof.append(ent)
    updated = dict(sk_node)
    updated["profile"] = rev_prof
    return updated


def lower_rib(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower CrossCAD-IR ``rib`` (1.0–1.2 legacy & 1.3 explicit direction/thickness) to ``catia_stiffener``."""
    nid = str(node["id"])
    sk_id = str(node["sketch"])
    thk_mm = m_to_mm(float(node["thickness"]))

    direction = str(node.get("direction") or "").strip().lower()
    if direction == "parallel_to_sketch":
        mode = "from_side"
    elif direction == "normal_to_sketch":
        mode = "from_top"
    else:
        mode = str(node.get("mode") or "from_top").strip().lower()

    tside = str(node.get("thickness_side") or "").strip().lower()
    if tside == "both":
        symmetric = True
    elif tside in ("side1", "side2"):
        symmetric = False
    else:
        symmetric = True if node.get("symmetric") is None else bool(node.get("symmetric"))

    frame = (ctx.get("sketch_frames") or {}).get(sk_id)
    sk_node = (ctx.get("sketch_nodes") or {}).get(sk_id)
    sk_norm = _sketch_normal(frame)
    mid_mm = _sketch_midpoint_world_mm(sk_node, frame)

    args: dict[str, Any] = {
        "sketch_name": sk_id,
        "thickness": thk_mm,
        "symmetric": symmetric,
        "mode": mode,
        "name": nid,
    }
    if node.get("reversed") is not None:
        args["reverse_direction"] = bool(node["reversed"])

    # Profile 1.3 explicit world-space material & thickness vectors.
    mat_dir = node.get("material_direction")
    if isinstance(mat_dir, (list, tuple)) and len(mat_dir) == 3:
        args["material_direction"] = [float(c) for c in mat_dir]
    elif direction == "normal_to_sketch" and sk_norm is not None:
        args["material_direction"] = [-c for c in sk_norm]

    thk_dir = node.get("thickness_direction")
    if not symmetric:
        if isinstance(thk_dir, (list, tuple)) and len(thk_dir) == 3:
            # RFC-001 disambiguation: thickness_direction ALWAYS points directly
            # to the actual thickened side — NEVER re-negate for side1 vs side2.
            args["thickness_direction"] = [float(c) for c in thk_dir]
        elif direction == "parallel_to_sketch" and sk_norm is not None:
            args["thickness_direction"] = (
                list(sk_norm) if tside == "side1" else [-c for c in sk_norm]
            )

    if mid_mm is not None and ("material_direction" in args or "thickness_direction" in args):
        args["sketch_midpoint_mm"] = mid_mm

    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_stiffener",
        "args": args,
        "expect": {"delta_volume_sign": "+"},
    }]
