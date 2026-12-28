# -*- coding: utf-8 -*-
"""Extrude node lowering (Pad/Pocket with explicit direction basis & auto_flip=False)."""

from __future__ import annotations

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
            entry.get("excluded_regions")
            if entry.get("excluded_regions") is not None
            else entry.get("exclude_points")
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

    args: dict[str, Any] = {
        "auto_flip": False,
        "direction": extrude_dir,
    }
    if allow_zero_delta:
        args["allow_zero_delta"] = True
    if end_cond == "through_all":
        args["through_all"] = True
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


def lower_rib(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower CrossCAD-IR ``rib`` (``sketch`` + ``thickness``) to ``catia_stiffener``."""
    nid = str(node["id"])
    sk_id = str(node["sketch"])
    thk_mm = m_to_mm(float(node["thickness"]))
    args: dict[str, Any] = {
        "sketch_name": sk_id,
        "thickness": thk_mm,
        "symmetric": True if node.get("symmetric") is None else bool(node.get("symmetric")),
        "mode": str(node.get("mode") or "from_side").strip().lower(),
        "name": nid,
    }
    if node.get("reversed") is not None:
        args["reverse_direction"] = bool(node["reversed"])
    return [{
        "id": nid,
        "node_id": nid,
        "tool": "catia_stiffener",
        "args": args,
        "expect": {"delta_volume_sign": "+"},
    }]
