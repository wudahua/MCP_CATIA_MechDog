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
    lower_extrude,
    lower_fillet,
    lower_hole,
    lower_linear_pattern,
    lower_mate,
    lower_mirror,
    lower_revolve,
    lower_shell,
    lower_sketch,
    lower_surface_cut,
    lower_surface_planar,
    lower_surface_revolve,
    lower_sweep,
    lower_var_fillet,
)
from catia_mcp.crosscad.profile_gate import check_catia_profile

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
    "linear_pattern": lower_linear_pattern,
    "circular_pattern": lower_circular_pattern,
    "mirror": lower_mirror,
    "combine": lower_combine,
    "surface_planar": lower_surface_planar,
    "surface_revolve": lower_surface_revolve,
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
        "warnings": list(gate["warnings"]),
        "extrude_direction_basis": graph.get("extrude_direction_basis"),
    }
    steps: list[dict[str, Any]] = []
    mate_steps: list[dict[str, Any]] = []
    compat: list[dict[str, Any]] = []
    prev_type: str | None = None
    partial_used = False

    for node in graph.get("nodes") or []:
        ntype = str(node.get("type") or "")
        nid = str(node.get("id") or "")
        fn = _LOWERERS.get(ntype)
        if fn is None:
            partial_used = True
            compat.append({"node_id": nid, "type": ntype, "status": "skipped_partial"})
            continue
        if needs_body_reactivation(prev_type, ntype):
            steps.append({
                "id": f"{nid}_body_guard",
                "node_id": nid,
                "tool": "catia_set_active_body",
                "args": {"name": "PartBody"},
                "expect": {},
            })
        lowered = fn(node, ctx)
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
