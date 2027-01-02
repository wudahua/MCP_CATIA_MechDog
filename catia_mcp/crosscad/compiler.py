# -*- coding: utf-8 -*-
"""Deterministic offline compiler: CrossCAD-IR Layer 1 -> ``catia_run_plan`` steps."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from catia_mcp.crosscad.guards import needs_body_reactivation
from catia_mcp.crosscad.lowering import (
    lower_base_brep,
    lower_box,
    lower_chamfer,
    lower_circular_pattern,
    lower_combine,
    lower_component,
    lower_cosmetic_thread,
    lower_draft,
    lower_extrude,
    lower_fillet,
    lower_hole,
    lower_knit_surface,
    lower_linear_pattern,
    lower_loft,
    lower_mate,
    lower_mirror,
    lower_mirror_body,
    lower_revolve,
    lower_rib,
    lower_shell,
    lower_sketch,
    lower_surface_cut,
    lower_surface_extrude,
    lower_surface_offset,
    lower_surface_planar,
    lower_surface_revolve,
    lower_surface_sweep,
    lower_sweep,
    lower_thicken,
    lower_trim_surface,
    lower_var_fillet,
)
from catia_mcp.crosscad.lowering.extrude import orient_sketch_for_single_side_normal_rib
from catia_mcp.crosscad.lowering.region_filter import filter_sketch_for_region_anchors
from catia_mcp.crosscad.profile_gate import check_catia_profile
from catia_mcp.crosscad.units import (
    CANONICAL_DATUM_NORMALS,
    _dot,
    frame_normal,
    m_to_mm,
    resolve_extrude_direction,
)

_BODY_PRODUCERS = frozenset({"extrude", "revolve", "box", "loft", "sweep", "thicken", "base_brep"})

_LOWERERS = {
    "base_brep": lower_base_brep,
    "box": lower_box,
    "sketch": lower_sketch,
    "extrude": lower_extrude,
    "revolve": lower_revolve,
    "hole": lower_hole,
    "fillet": lower_fillet,
    "var_fillet": lower_var_fillet,
    "chamfer": lower_chamfer,
    "shell": lower_shell,
    "loft": lower_loft,
    "rib": lower_rib,
    "draft": lower_draft,
    "cosmetic_thread": lower_cosmetic_thread,
    "linear_pattern": lower_linear_pattern,
    "circular_pattern": lower_circular_pattern,
    "mirror": lower_mirror,
    "mirror_body": lower_mirror_body,
    "combine": lower_combine,
    "surface_planar": lower_surface_planar,
    "surface_extrude": lower_surface_extrude,
    "surface_revolve": lower_surface_revolve,
    "surface_sweep": lower_surface_sweep,
    "surface_offset": lower_surface_offset,
    "knit_surface": lower_knit_surface,
    "trim_surface": lower_trim_surface,
    "thicken": lower_thicken,
    "surface_cut": lower_surface_cut,
    "sweep": lower_sweep,
    "component": lower_component,
    "mate": lower_mate,
}


@dataclass
class CompiledPlan:
    """Result of offline CrossCAD-IR -> CATIA plan compilation (zero COM)."""

    ok: bool
    accepted: bool
    schema_version: str | None
    profile_version: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    compatibility: list[dict[str, Any]] = field(default_factory=list)
    transfer_tier: str = "feature"


def _reflect_vec(v: list[float] | tuple[float, ...], n: tuple[float, float, float]) -> list[float]:
    d = _dot(v, n)
    return [float(v[i]) - 2.0 * d * n[i] for i in range(3)]


def _reflect_pt(
    p: list[float] | tuple[float, ...],
    p0: tuple[float, float, float],
    n: tuple[float, float, float],
) -> list[float]:
    rel = [float(p[i]) - p0[i] for i in range(3)]
    rrel = _reflect_vec(rel, n)
    return [p0[i] + rrel[i] for i in range(3)]


def _sketch_seed_center_world_mm(sk_node: dict[str, Any] | None) -> tuple[float, float, float] | None:
    if not isinstance(sk_node, dict):
        return None
    prof = sk_node.get("profile") or []
    ent = next((e for e in prof if isinstance(e, dict) and str(e.get("kind") or "").lower() == "circle"), None)
    if ent is None:
        return None
    cx = float(ent.get("cx", 0.0))
    cy = float(ent.get("cy", 0.0))
    frame = sk_node.get("frame") or {}
    org = frame.get("origin") or [0.0, 0.0, 0.0]
    u = frame.get("xdir") or [1.0, 0.0, 0.0]
    v = frame.get("ydir") or [0.0, 1.0, 0.0]
    return (
        m_to_mm(float(org[0]) + cx * float(u[0]) + cy * float(v[0])),
        m_to_mm(float(org[1]) + cx * float(u[1]) + cy * float(v[1])),
        m_to_mm(float(org[2]) + cx * float(u[2]) + cy * float(v[2])),
    )


def _arc_3point_gsd_spec(sk_node: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract canonical GSD 3D arc parameters if ``sk_node`` has one ``arc_3point`` or ``arc``."""
    import math as _math

    if not isinstance(sk_node, dict):
        return None
    prof = sk_node.get("profile") or []
    if len(prof) != 1 or not isinstance(prof[0], dict):
        return None
    ent = prof[0]
    ekind = str(ent.get("kind") or "").lower()
    if ekind not in ("arc_3point", "arc"):
        return None
    frame = sk_node.get("frame")
    if not isinstance(frame, dict):
        return None
    try:
        org = [m_to_mm(float(c)) for c in frame["origin"]]
        u = [float(c) for c in frame["xdir"]]
        v = [float(c) for c in frame["ydir"]]
    except (KeyError, TypeError, ValueError):
        return None
    nx = u[1] * v[2] - u[2] * v[1]
    ny = u[2] * v[0] - u[0] * v[2]
    nz = u[0] * v[1] - u[1] * v[0]
    plane = None
    if abs(nz) > 0.9999:
        plane = "xy"
    elif abs(nx) > 0.9999:
        plane = "yz"
    elif abs(ny) > 0.9999:
        plane = "zx"
    if plane is None:
        return None

    driving = bool(ent.get("driving_radius", False))
    if ekind == "arc":
        try:
            cx, cy = m_to_mm(float(ent["cx"])), m_to_mm(float(ent["cy"]))
            x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
            x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
        except (KeyError, TypeError, ValueError):
            return None
        dir_val = int(ent.get("dir", 1))
        r_mm = _math.hypot(x1 - cx, y1 - cy)
        a1 = _math.degrees(_math.atan2(y1 - cy, x1 - cx))
        a2 = _math.degrees(_math.atan2(y2 - cy, x2 - cx))
        if dir_val >= 0:
            span = (a2 - a1) % 360.0
            start_deg, end_deg = a1, a1 + span
            reversed_flag = False
        else:
            span = (a1 - a2) % 360.0
            start_deg, end_deg = a2, a2 + span
            reversed_flag = True
        center_world = [round(org[i] + cx * u[i] + cy * v[i], 6) for i in range(3)]
        return {
            "center": center_world,
            "support_plane": plane,
            "radius": round(r_mm, 6),
            "start_angle": round(start_deg, 6),
            "end_angle": round(end_deg, 6),
            "reversed": reversed_flag,
            "driving_radius": driving,
        }

    try:
        x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
        xm, ym = m_to_mm(float(ent["xm"])), m_to_mm(float(ent["ym"]))
        x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
    except (KeyError, TypeError, ValueError):
        return None
    d = 2.0 * (x1 * (ym - y2) + xm * (y2 - y1) + x2 * (y1 - ym))
    if abs(d) <= 1e-9:
        return None
    s1, sm, s2 = x1 * x1 + y1 * y1, xm * xm + ym * ym, x2 * x2 + y2 * y2
    cx = (s1 * (ym - y2) + sm * (y2 - y1) + s2 * (y1 - ym)) / d
    cy = (s1 * (x2 - xm) + sm * (x1 - x2) + s2 * (xm - x1)) / d
    r_mm = _math.hypot(x1 - cx, y1 - cy)
    center_world = [
        round(org[i] + cx * u[i] + cy * v[i], 6) for i in range(3)
    ]
    a1 = _math.degrees(_math.atan2(y1 - cy, x1 - cx))
    am = _math.degrees(_math.atan2(ym - cy, xm - cx))
    a2 = _math.degrees(_math.atan2(y2 - cy, x2 - cx))
    # Ensure arc passes through am going a1 -> a2 in positive direction
    span_ccw = (a2 - a1) % 360.0
    mid_ccw = (am - a1) % 360.0
    if 0.0 < mid_ccw < span_ccw:
        start_deg, end_deg = a1, a1 + span_ccw
        reversed_flag = False
    else:
        start_deg, end_deg = a2, a2 + ((a1 - a2) % 360.0)
        reversed_flag = True
    return {
        "center": center_world,
        "support_plane": plane,
        "radius": round(r_mm, 6),
        "start_angle": round(start_deg, 6),
        "end_angle": round(end_deg, 6),
        "reversed": reversed_flag,
        "driving_radius": driving,
    }


def _single_centered_circle_radius_mm(sk_node: dict[str, Any] | None) -> float | None:
    if not isinstance(sk_node, dict):
        return None
    prof = sk_node.get("profile") or []
    if len(prof) != 1 or not isinstance(prof[0], dict):
        return None
    ent = prof[0]
    if str(ent.get("kind") or "").lower() != "circle":
        return None
    if abs(float(ent.get("cx", 0.0))) > 1e-9 or abs(float(ent.get("cy", 0.0))) > 1e-9:
        return None
    if "diameter" in ent:
        return round(m_to_mm(float(ent["diameter"])) * 0.5, 6)
    if "radius" in ent:
        return round(m_to_mm(float(ent["radius"])), 6)
    return None


def compile_ir_to_plan(
    graph: dict[str, Any],
    *,
    profile: str | None = None,
    allow_partial: bool = False,
) -> CompiledPlan:
    """Validate and compile a CrossCAD-IR graph offline without touching CATIA."""
    gate = check_catia_profile(graph, profile=profile, check_compile_gaps=True)
    if not gate["accepted"]:
        return CompiledPlan(
            ok=False,
            accepted=False,
            schema_version=gate["schema_version"],
            profile_version=gate["profile_version"],
            errors=gate["errors"],
            gaps=gate["gaps"],
            warnings=gate["warnings"],
        )

    if gate["gaps"] and not allow_partial:
        return CompiledPlan(
            ok=False,
            accepted=True,
            schema_version=gate["schema_version"],
            profile_version=gate["profile_version"],
            errors=gate["errors"],
            gaps=gate["gaps"],
            warnings=gate["warnings"],
        )

    ctx: dict[str, Any] = {
        "sketch_frames": {},
        "sketch_datum_hints": {},
        "sketch_offsets": {},
        "sketch_nodes": {},
        "node_to_body": {},
        "bounded_planar_surfaces": set(),
        "bounded_surface_normals": {},
        "warnings": list(gate["warnings"]),
        "extrude_direction_basis": graph.get("extrude_direction_basis"),
        "source_cad": str(graph.get("source_cad") or "").strip().lower(),
        "schema_version": gate["schema_version"],
        "profile_version": gate["profile_version"],
    }
    tool_body_ids: set[str] = set()
    node_by_id: dict[str, dict[str, Any]] = {}
    sketch_z_binds: dict[str, str] = {}
    hole_z_binds: dict[str, str] = {}
    blind_boss_pads: list[tuple[str, float]] = []
    # Associative circular surface_sweep & Profile 1.4 driving_radius / ref.attach detection
    gsd_arc_paths: dict[str, dict[str, Any]] = {}
    driving_arc_sketches: dict[str, dict[str, Any]] = {}
    assoc_curve_meta: dict[str, dict[str, Any]] = {}
    assoc_wire_sketches: set[str] = set()
    fused_sec_sketches: set[str] = set()
    circ_sweep_radius_mm: dict[str, float] = {}
    sketch_ref_counts: dict[str, int] = {}

    nodes_list = list(graph.get("nodes") or [])
    infinite_planar_ids: set[str] = set()
    explicit_bounded_ids: set[str] = set()
    for n in nodes_list:
        if not isinstance(n, dict):
            continue
        nid = str(n.get("id") or "")
        ntype = str(n.get("type") or "")
        if nid:
            node_by_id[nid] = n
        if ntype == "sketch" and nid:
            ctx["sketch_nodes"][nid] = n
            arc_cand = _arc_3point_gsd_spec(n)
            if arc_cand is not None and arc_cand.get("driving_radius"):
                driving_arc_sketches[nid] = arc_cand
                assoc_curve_meta[nid] = {"reversed": bool(arc_cand.get("reversed", False))}
        elif ntype == "surface_offset" and n.get("surface"):
            explicit_bounded_ids.add(str(n["surface"]))
        elif ntype == "knit_surface":
            for sid in n.get("surfaces") or []:
                if isinstance(sid, str) and sid:
                    explicit_bounded_ids.add(sid)
        elif ntype == "thicken" and n.get("surface"):
            explicit_bounded_ids.add(str(n["surface"]))
        elif ntype == "surface_cut" and n.get("surface"):
            infinite_planar_ids.add(str(n["surface"]))
        elif ntype == "trim_surface" and not bool(n.get("mutual", False)) and n.get("trim_tool"):
            infinite_planar_ids.add(str(n["trim_tool"]))
        elif ntype == "combine":
            for tb in n.get("tool_bodies") or []:
                if isinstance(tb, str):
                    tool_body_ids.add(tb)
        elif (
            ntype == "extrude"
            and str(n.get("operation", "boss")).lower() == "boss"
            and str(n.get("end") or "blind").lower() == "blind"
            and n.get("depth") is not None
        ):
            blind_boss_pads.append((nid, float(n["depth"])))
        for rk in ("sketch", "path"):
            rv = n.get(rk)
            if isinstance(rv, str) and rv:
                sketch_ref_counts[rv] = sketch_ref_counts.get(rv, 0) + 1

    # Bounded planar sheets: anything explicitly consumed by offset/knit/thicken,
    # OR standalone/unconsumed surface_planar sheets (e.g. S01) that are NOT used
    # as infinite datum cutters by surface_cut / non-mutual trim_surface.
    for n in nodes_list:
        if (
            isinstance(n, dict)
            and str(n.get("type") or "") == "surface_planar"
            and n.get("id")
            and n.get("sketch")
        ):
            sf_id = str(n["id"])
            if sf_id in explicit_bounded_ids or sf_id not in infinite_planar_ids:
                ctx["bounded_planar_surfaces"].add(sf_id)

    for n in nodes_list:
        if not isinstance(n, dict) or str(n.get("type") or "") != "surface_sweep":
            continue
        nid = str(n.get("id") or "")
        p_id = str(n.get("path") or "")
        s_id = str(n.get("sketch") or "")
        if not (p_id and s_id):
            continue
        arc_spec = _arc_3point_gsd_spec(node_by_id.get(p_id))
        r_sec = _single_centered_circle_radius_mm(node_by_id.get(s_id))
        if (
            arc_spec is not None
            and r_sec is not None
            and sketch_ref_counts.get(p_id, 0) == 1
            and sketch_ref_counts.get(s_id, 0) == 1
        ):
            gsd_arc_paths[p_id] = arc_spec
            assoc_curve_meta[p_id] = {"reversed": bool(arc_spec.get("reversed", False))}
            fused_sec_sketches.add(s_id)
            circ_sweep_radius_mm[nid] = r_sec

    for n in nodes_list:
        if not isinstance(n, dict):
            continue
        if n.get("type") == "hole":
            on = n.get("on")
            if isinstance(on, dict) and str(on.get("datum") or "").strip().lower() == "front" and on.get("offset") is not None:
                oz = float(on["offset"])
                if oz > 1e-6:
                    matches = [pid for pid, dp in blind_boss_pads if abs(dp - oz) <= 1e-6]
                    if len(matches) == 1:
                        hole_z_binds[str(n["id"])] = matches[0]
            continue
        if n.get("type") != "sketch":
            continue
        ref = n.get("ref")
        frame = n.get("frame")
        if not (isinstance(ref, dict) and isinstance(ref.get("face"), dict) and isinstance(frame, dict)):
            continue
        fdir = ref["face"].get("dir")
        org = frame.get("origin")
        if isinstance(fdir, (list, tuple)) and len(fdir) == 3 and float(fdir[2]) > 0.999 and isinstance(org, (list, tuple)) and len(org) == 3:
            oz = float(org[2])
            matches = [pid for pid, dp in blind_boss_pads if abs(dp - oz) <= 1e-6]
            if len(matches) == 1:
                sketch_z_binds[str(n["id"])] = matches[0]

    steps: list[dict[str, Any]] = []
    mate_steps: list[dict[str, Any]] = []
    compat: list[dict[str, Any]] = []
    prev_type: str | None = None
    active_body = "PartBody"
    partial_used = False

    for idx, node in enumerate(nodes_list):
        ntype = str(node.get("type") or "")
        nid = str(node.get("id") or "")
        fn = _LOWERERS.get(ntype)
        if fn is None:
            partial_used = True
            compat.append({"node_id": nid, "type": ntype, "status": "skipped_partial"})
            continue

        if nid in tool_body_ids and ntype in _BODY_PRODUCERS:
            bname = f"Body_{nid}"
            steps.append({
                "id": f"{nid}_new_body",
                "node_id": nid,
                "tool": "catia_new_body",
                "args": {"name": bname},
                "expect": {},
            })
            steps.append({
                "id": f"{nid}_use_body",
                "node_id": nid,
                "tool": "catia_set_active_body",
                "args": {"name": bname},
                "expect": {},
            })
            active_body = bname
            ctx["node_to_body"][nid] = bname
        elif ntype == "combine" and active_body != "PartBody":
            steps.append({
                "id": f"{nid}_main_body",
                "node_id": nid,
                "tool": "catia_set_active_body",
                "args": {"name": "PartBody"},
                "expect": {},
            })
            active_body = "PartBody"
        elif ntype == "mirror_body":
            raw_bodies = node.get("bodies") or []
            target_body = "PartBody"
            if isinstance(raw_bodies, list) and raw_bodies:
                b0 = str(raw_bodies[0])
                target_body = ctx["node_to_body"].get(b0, "PartBody")
            if active_body != target_body:
                steps.append({
                    "id": f"{nid}_target_body",
                    "node_id": nid,
                    "tool": "catia_set_active_body",
                    "args": {"name": target_body},
                    "expect": {},
                })
                active_body = target_body
        elif needs_body_reactivation(prev_type, ntype):
            steps.append({
                "id": f"{nid}_body_guard",
                "node_id": nid,
                "tool": "catia_set_active_body",
                "args": {"name": "PartBody"},
                "expect": {},
            })
            active_body = "PartBody"

        target_node = node
        if ntype == "sketch" and idx + 1 < len(nodes_list):
            nxt = nodes_list[idx + 1]
            if (
                isinstance(nxt, dict)
                and str(nxt.get("type") or "") == "extrude"
                and str(nxt.get("sketch") or "") == nid
                and nxt.get("region_anchors")
            ):
                filtered_node, rf_meta = filter_sketch_for_region_anchors(
                    node, nxt["region_anchors"]
                )
                if rf_meta.get("applied"):
                    target_node = filtered_node
                    ctx.setdefault("warnings", []).append({
                        "code": "REGION_ANCHORS_SKETCH_FILTERED",
                        "node_id": nid,
                        "message": (
                            f"Filtered sketch '{nid}' to {len(rf_meta.get('kept_loops') or [])}/"
                            f"{rf_meta.get('loop_count', 0)} closed loop(s) for "
                            f"extrude '{nxt.get('id')}' region_anchors[]."
                        ),
                        "detail": rf_meta,
                    })
                elif rf_meta.get("reason") in ("no_loop_matched_anchors", "no_valid_anchors"):
                    gate["gaps"].append({
                        "code": "REGION_ANCHOR_NOT_FOUND",
                        "path": f"$.nodes[{idx + 1}].region_anchors",
                        "node_id": nxt.get("id"),
                        "message": (
                            f"region_anchors on extrude '{nxt.get('id')}' matched no closed loop "
                            f"in sketch '{nid}' (reason={rf_meta.get('reason')})."
                        ),
                        "hint": "Provide clean interior 2D point_2d coordinates inside a closed loop.",
                    })
            elif (
                isinstance(nxt, dict)
                and str(nxt.get("type") or "") == "rib"
                and str(nxt.get("sketch") or "") == nid
            ):
                target_node = orient_sketch_for_single_side_normal_rib(target_node, nxt)

        # Negative-feature mirror substitution: fuse into 2D RectPattern instead of whole-body mirror
        if ntype == "mirror" and isinstance(node.get("features"), list) and node["features"]:
            feat_ids = [str(f) for f in node["features"]]
            raw_plane = node.get("plane", "right")
            pkey = str(raw_plane.get("datum") if isinstance(raw_plane, dict) else raw_plane).strip().lower()
            cut_ids = [
                fid for fid in feat_ids
                if fid in node_by_id
                and (
                    str(node_by_id[fid].get("type")) == "hole"
                    or (
                        str(node_by_id[fid].get("type")) == "extrude"
                        and str(node_by_id[fid].get("operation", "boss")).lower() == "cut"
                    )
                )
            ]
            pat_ids = [
                fid for fid in feat_ids
                if fid in node_by_id and str(node_by_id[fid].get("type")) == "linear_pattern"
            ]
            if cut_ids and pkey in ("top", "right"):
                seed_node = node_by_id[cut_ids[0]]
                sk_id = str(seed_node.get("sketch") or "")
                ctr = _sketch_seed_center_world_mm(node_by_id.get(sk_id))
                if ctr is not None:
                    wx, wy, _wz = ctr
                    if pkey == "top" and abs(wy) > 1e-6:
                        m_axis, m_spacing, m_rev = "y", round(2.0 * abs(wy), 6), (wy > 0.0)
                    elif pkey == "right" and abs(wx) > 1e-6:
                        m_axis, m_spacing, m_rev = "x", round(2.0 * abs(wx), 6), (wx > 0.0)
                    else:
                        m_axis = ""
                    if m_axis:
                        fused = False
                        if pat_ids:
                            p_step = next(
                                (
                                    s for s in reversed(steps)
                                    if s.get("node_id") == pat_ids[0]
                                    and s.get("tool") == "catia_rect_pattern"
                                    and "dir2_count" not in (s.get("args") or {})
                                    and str((s.get("args") or {}).get("dir1_axis", "x")) != m_axis
                                ),
                                None,
                            )
                            if p_step is not None:
                                p_step["args"]["dir2_axis"] = m_axis
                                p_step["args"]["dir2_count"] = 2
                                p_step["args"]["dir2_spacing"] = m_spacing
                                if m_rev:
                                    p_step["args"]["reverse_dir2"] = True
                                fused = True
                                ctx["warnings"].append({
                                    "code": "FEATURE_SUBSTITUTION_MIRROR_TO_RECT_DIR2",
                                    "node_id": nid,
                                    "message": (
                                        f"Fused negative-feature mirror '{nid}' into 2D "
                                        f"catia_rect_pattern '{pat_ids[0]}' (dir2={m_axis}, "
                                        f"spacing={m_spacing} mm, count=2)."
                                    ),
                                })
                                compat.append({"node_id": nid, "type": ntype, "status": "fused_rect_pattern_dir2", "step_count": 0})
                        if not fused:
                            r_args: dict[str, Any] = {
                                "dir1_axis": m_axis,
                                "dir1_count": 2,
                                "dir1_spacing": m_spacing,
                                "feature_name": f"$node.{cut_ids[0]}",
                            }
                            if m_rev:
                                r_args["reverse_dir1"] = True
                            steps.append({
                                "id": nid,
                                "node_id": nid,
                                "tool": "catia_rect_pattern",
                                "args": r_args,
                                "expect": {"check_bbox_span": True},
                            })
                            ctx["warnings"].append({
                                "code": "FEATURE_SUBSTITUTION_MIRROR_TO_RECT_DIR1",
                                "node_id": nid,
                                "message": (
                                    f"Lowered negative-feature mirror '{nid}' to 1D "
                                    f"catia_rect_pattern (dir1={m_axis}, spacing={m_spacing} mm, count=2)."
                                ),
                            })
                            compat.append({"node_id": nid, "type": ntype, "status": "substituted_rect_pattern", "step_count": 1})
                        prev_type = ntype
                        continue

            n_plane = CANONICAL_DATUM_NORMALS.get(pkey)
            offset_m = float(raw_plane.get("offset", 0.0) or 0.0) if isinstance(raw_plane, dict) else 0.0
            ext_fids = [
                fid for fid in feat_ids
                if fid in node_by_id and str(node_by_id[fid].get("type") or "") == "extrude"
            ]
            if n_plane is not None and ext_fids and len(ext_fids) == len(feat_ids):
                valid_mirror = True
                pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
                for fid in ext_fids:
                    ext_node = node_by_id[fid]
                    sk_id = str(ext_node.get("sketch") or "")
                    sk_node = node_by_id.get(sk_id)
                    frame = sk_node.get("frame") if isinstance(sk_node, dict) else None
                    if (
                        not isinstance(sk_node, dict)
                        or not isinstance(frame, dict)
                        or not all(isinstance(frame.get(k), (list, tuple)) and len(frame[k]) == 3 for k in ("origin", "xdir", "ydir"))
                    ):
                        valid_mirror = False
                        break
                    pairs.append((fid, ext_node, sk_node))
                if valid_mirror and pairs:
                    p0 = (n_plane[0] * offset_m, n_plane[1] * offset_m, n_plane[2] * offset_m)
                    m_steps: list[dict[str, Any]] = []
                    for fid, ext_node, sk_node in pairs:
                        orig_frame = sk_node["frame"]
                        orig_ref = sk_node.get("ref") or {}
                        orig_basis = str(
                            ext_node.get("extrude_direction_basis")
                            or ctx.get("extrude_direction_basis")
                            or "sketch_frame"
                        )
                        orig_world_dir, _ed, _dw = resolve_extrude_direction(
                            orig_frame,
                            orig_basis,
                            bool(ext_node.get("reversed", False)),
                            datum_hint=orig_ref.get("datum"),
                            offset_m=orig_ref.get("offset"),
                        )
                        mirrored_frame = {
                            "origin": _reflect_pt(orig_frame["origin"], p0, n_plane),
                            "xdir": _reflect_vec(orig_frame["xdir"], n_plane),
                            "ydir": _reflect_vec(orig_frame["ydir"], n_plane),
                        }
                        mirrored_world_dir = _reflect_vec(list(orig_world_dir), n_plane)
                        mirrored_normal = frame_normal(mirrored_frame)
                        mirrored_reversed = _dot(mirrored_world_dir, mirrored_normal) < 0.0
                        # Do NOT copy constraints/dimensions/intent_summary so
                        # design_intent_metrics.sketches_total remains 1:1 with IR.
                        mirrored_sk: dict[str, Any] = {
                            "id": f"{nid}__{fid}_sk",
                            "type": "sketch",
                            "frame": mirrored_frame,
                            "profile": copy.deepcopy(sk_node.get("profile") or []),
                        }
                        mirrored_ext_id = nid if len(pairs) == 1 else f"{nid}__{fid}"
                        mirrored_ext = dict(ext_node)
                        mirrored_ext["id"] = mirrored_ext_id
                        mirrored_ext["sketch"] = mirrored_sk["id"]
                        mirrored_ext["reversed"] = mirrored_reversed
                        mirrored_ext["extrude_direction_basis"] = "sketch_frame"
                        m_steps.extend(lower_sketch(mirrored_sk, ctx))
                        m_steps.extend(lower_extrude(mirrored_ext, ctx))
                        ctx["node_to_body"][mirrored_ext_id] = active_body
                    ctx["node_to_body"][nid] = active_body
                    steps.extend(m_steps)
                    ctx["warnings"].append({
                        "code": "FEATURE_SUBSTITUTION_MIRROR_TO_MIRRORED_EXTRUDE",
                        "node_id": nid,
                        "message": (
                            f"Lowered feature mirror '{nid}' ({', '.join(ext_fids)}) across "
                            f"'{pkey}' (offset={offset_m} m) to mirrored sketch + extrude."
                        ),
                    })
                    compat.append({
                        "node_id": nid,
                        "type": ntype,
                        "status": "substituted_mirrored_extrude",
                        "step_count": len(m_steps),
                    })
                    prev_type = ntype
                    continue

        if ntype == "sketch" and (nid in gsd_arc_paths or nid in driving_arc_sketches):
            arc_spec = gsd_arc_paths.get(nid) or driving_arc_sketches[nid]
            gsd_args = {
                "center": arc_spec["center"],
                "support_plane": arc_spec["support_plane"],
                "radius": arc_spec["radius"],
                "start_angle": arc_spec["start_angle"],
                "end_angle": arc_spec["end_angle"],
                "name": nid,
            }
            steps.append({
                "id": nid,
                "node_id": nid,
                "tool": "catia_gsd_circle",
                "args": gsd_args,
                "expect": {},
            })
            ctx["sketch_frames"][nid] = node.get("frame")
            ctx["sketch_datum_hints"][nid] = (node.get("ref") or {}).get("datum")
            ctx.setdefault("sketch_offsets", {})[nid] = (node.get("ref") or {}).get("offset")
            ctx["warnings"].append({
                "code": (
                    "FEATURE_SUBSTITUTION_DRIVING_ARC_TO_GSD_CIRCLE"
                    if nid in driving_arc_sketches
                    else "FEATURE_SUBSTITUTION_ARC_SKETCH_TO_GSD_CIRCLE"
                ),
                "node_id": nid,
                "message": (
                    f"Lowered driving arc sketch '{nid}' to associative "
                    f"catia_gsd_circle (R={arc_spec['radius']} mm, "
                    f"{arc_spec['start_angle']}..{arc_spec['end_angle']} deg)."
                ),
            })
            compat.append({"node_id": nid, "type": ntype, "status": "substituted_gsd_circle", "step_count": 1})
            prev_type = ntype
            continue
        if ntype == "sketch" and nid in fused_sec_sketches:
            compat.append({"node_id": nid, "type": ntype, "status": "fused_circular_sweep", "step_count": 0})
            prev_type = ntype
            continue
        if ntype == "sketch" and isinstance((node.get("ref") or {}).get("attach"), dict):
            attach = dict(node["ref"]["attach"])
            curve_id = str(attach.get("curve") or "")
            frame = node.get("frame") or {}
            profile = node.get("profile") or []
            steps.append({
                "id": nid,
                "node_id": nid,
                "tool": "_catia_assoc_attached_profile",
                "args": {
                    "name": nid,
                    "attach": attach,
                    "frame": frame,
                    "profile": profile,
                    "curve_reversed": bool((assoc_curve_meta.get(curve_id) or {}).get("reversed", False)),
                },
                "expect": {},
            })
            assoc_wire_sketches.add(nid)
            ctx["sketch_frames"][nid] = frame
            ctx["sketch_datum_hints"][nid] = None
            ctx.setdefault("sketch_offsets", {})[nid] = None
            ctx["warnings"].append({
                "code": "FEATURE_SUBSTITUTION_ATTACHED_SKETCH_TO_GSD_WIRE",
                "node_id": nid,
                "message": (
                    f"Lowered attached sketch '{nid}' (kind={attach.get('kind')}, "
                    f"curve={curve_id}, at={attach.get('at')}) to associative GSD wireframe."
                ),
            })
            compat.append({"node_id": nid, "type": ntype, "status": "compiled_associative", "step_count": 1})
            prev_type = ntype
            continue
        if ntype == "surface_sweep" and nid in circ_sweep_radius_mm:
            r_mm = circ_sweep_radius_mm[nid]
            p_id = str(node.get("path") or "")
            steps.append({
                "id": nid,
                "node_id": nid,
                "tool": "catia_gsd_sweep",
                "args": {"guide": p_id, "radius": r_mm, "name": nid},
                "expect": {},
            })
            ctx["warnings"].append({
                "code": "FEATURE_SUBSTITUTION_SWEEP_TO_CIRCULAR_SWEEP",
                "node_id": nid,
                "message": (
                    f"Lowered circular surface_sweep '{nid}' to native associative "
                    f"catia_gsd_sweep (HybridShapeSweepCircle Mode=6, r={r_mm} mm)."
                ),
            })
            compat.append({"node_id": nid, "type": ntype, "status": "substituted_circular_sweep", "step_count": 1})
            prev_type = ntype
            continue

        lowered = fn(target_node, ctx)
        if ntype == "extrude" and str(node.get("sketch") or "") in assoc_wire_sketches:
            sk_id = str(node["sketch"])
            rewritten_ext: list[dict[str, Any]] = []
            for st in lowered:
                st_tool = st.get("tool")
                if st_tool in ("catia_pad", "catia_pocket"):
                    st_args = dict(st.get("args") or {})
                    st_expect = dict(st.get("expect") or {})
                    new_args: dict[str, Any] = {
                        "profile_name": sk_id,
                        "world_dir": st_expect.get("world_extrude_dir") or [0.0, 0.0, 1.0],
                    }
                    if st_tool == "catia_pad":
                        if st_args.get("height") is not None:
                            new_args["height"] = float(st_args["height"])
                        if st_args.get("symmetric"):
                            new_args["symmetric"] = True
                        new_tool = "_catia_pad_from_ref"
                    else:
                        if st_args.get("depth") is not None:
                            new_args["depth"] = float(st_args["depth"])
                        if st_args.get("through_all"):
                            new_args["through_all"] = True
                        new_tool = "_catia_pocket_from_ref"
                    rewritten_ext.append({**st, "tool": new_tool, "args": new_args})
                else:
                    rewritten_ext.append(st)
            lowered = rewritten_ext
        if ntype == "sketch" and lowered:
            if nid in sketch_z_binds:
                lowered[0].setdefault("expect", {})["bind_z_to_pad"] = sketch_z_binds[nid]
        elif ntype == "hole" and lowered:
            if nid in hole_z_binds and lowered[0].get("tool") == "catia_create_sketch":
                lowered[0].setdefault("expect", {})["bind_z_to_pad"] = hole_z_binds[nid]
        if ntype in _BODY_PRODUCERS and nid not in ctx["node_to_body"]:
            ctx["node_to_body"][nid] = active_body
        node_mate_steps = [s for s in lowered if s.get("tool") == "catia_add_assembly_constraint"]
        node_other_steps = [s for s in lowered if s.get("tool") != "catia_add_assembly_constraint"]
        if node_mate_steps:
            mate_steps.extend(node_mate_steps)
        if node_other_steps:
            steps.extend(node_other_steps)
        if ntype == "mate":
            stage_nums = sorted({int(s.get("mate_stage", 4)) for s in node_mate_steps})
            compat.append({
                "node_id": nid,
                "type": ntype,
                "status": "compiled",
                "step_count": len(lowered),
                "mate_stage": stage_nums[0] if stage_nums else 4,
            })
        else:
            compat.append({"node_id": nid, "type": ntype, "status": "compiled", "step_count": len(lowered)})
        prev_type = ntype

    # Sort lowered mate steps stably across the 4 deterministic solving stages (CA-06).
    if mate_steps:
        mate_steps.sort(key=lambda s: int(s.get("mate_stage", 4)))
        steps.extend(mate_steps)

    return CompiledPlan(
        ok=len(gate["errors"]) == 0 and (len(gate["gaps"]) == 0 or allow_partial),
        accepted=True,
        schema_version=gate["schema_version"],
        profile_version=gate["profile_version"],
        steps=steps,
        errors=gate["errors"],
        gaps=gate["gaps"],
        warnings=ctx["warnings"],
        compatibility=compat,
        transfer_tier=(
            "hybrid_brep"
            if str(graph.get("transfer_tier") or "").strip().lower() == "hybrid_brep"
            else ("hybrid" if partial_used else "feature")
        ),
    )
