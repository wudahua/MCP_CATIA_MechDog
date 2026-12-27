# -*- coding: utf-8 -*-
"""Extrude node lowering (Pad/Pocket with explicit direction basis & auto_flip=False)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.guards import build_volume_expect
from catia_mcp.crosscad.units import m_to_mm, resolve_extrude_direction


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

    return [{
        "id": nid,
        "node_id": nid,
        "tool": tool,
        "args": args,
        "expect": expect,
    }]
