# -*- coding: utf-8 -*-
"""Deterministic offline compiler: CrossCAD-IR Layer 1 -> ``catia_run_plan`` steps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from catia_mcp.crosscad.guards import needs_body_reactivation
from catia_mcp.crosscad.lowering import (
    lower_box,
    lower_chamfer,
    lower_circular_pattern,
    lower_combine,
    lower_component,
    lower_draft,
    lower_extrude,
    lower_fillet,
    lower_hole,
    lower_linear_pattern,
    lower_loft,
    lower_mate,
    lower_mirror,
    lower_revolve,
    lower_rib,
    lower_shell,
    lower_sketch,
    lower_surface_cut,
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

_BODY_PRODUCERS = frozenset({"extrude", "revolve", "box", "loft", "sweep", "thicken"})

_LOWERERS = {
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
    "linear_pattern": lower_linear_pattern,
    "circular_pattern": lower_circular_pattern,
    "mirror": lower_mirror,
    "combine": lower_combine,
    "surface_planar": lower_surface_planar,
    "surface_revolve": lower_surface_revolve,
    "surface_sweep": lower_surface_sweep,
    "surface_offset": lower_surface_offset,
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
    }
    tool_body_ids: set[str] = set()
    for n in graph.get("nodes") or []:
        if not isinstance(n, dict):
            continue
        if n.get("type") == "sketch" and n.get("id"):
            ctx["sketch_nodes"][str(n["id"])] = n
        elif n.get("type") == "surface_offset" and n.get("surface"):
            ctx["bounded_planar_surfaces"].add(str(n["surface"]))
        elif n.get("type") == "combine":
            for tb in n.get("tool_bodies") or []:
                if isinstance(tb, str):
                    tool_body_ids.add(tb)

    steps: list[dict[str, Any]] = []
    mate_steps: list[dict[str, Any]] = []
    compat: list[dict[str, Any]] = []
    prev_type: str | None = None
    active_body = "PartBody"
    partial_used = False

    nodes_list = list(graph.get("nodes") or [])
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
            elif (
                isinstance(nxt, dict)
                and str(nxt.get("type") or "") == "rib"
                and str(nxt.get("sketch") or "") == nid
            ):
                target_node = orient_sketch_for_single_side_normal_rib(target_node, nxt)

        lowered = fn(target_node, ctx)
        if ntype in _BODY_PRODUCERS and nid not in ctx["node_to_body"]:
            ctx["node_to_body"][nid] = active_body
        if ntype == "mate":
            mate_steps.extend(lowered)
            stage_nums = sorted({int(s.get("mate_stage", 4)) for s in lowered})
            compat.append({
                "node_id": nid,
                "type": ntype,
                "status": "compiled",
                "step_count": len(lowered),
                "mate_stage": stage_nums[0] if stage_nums else 4,
            })
        else:
            steps.extend(lowered)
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
        transfer_tier="hybrid" if partial_used else "feature",
    )
