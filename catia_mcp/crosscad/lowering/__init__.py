# -*- coding: utf-8 -*-
"""Batch-1 node lowering helpers (IR -> ``catia_run_plan`` steps, zero COM)."""

from __future__ import annotations

from catia_mcp.crosscad.lowering.assembly import lower_component, lower_mate
from catia_mcp.crosscad.lowering.combine import lower_combine
from catia_mcp.crosscad.lowering.dressup import (
    lower_chamfer,
    lower_cosmetic_thread,
    lower_draft,
    lower_fillet,
    lower_shell,
    lower_var_fillet,
)
from catia_mcp.crosscad.lowering.extrude import lower_extrude, lower_rib
from catia_mcp.crosscad.lowering.hole import lower_hole
from catia_mcp.crosscad.lowering.pattern import (
    lower_circular_pattern,
    lower_linear_pattern,
    lower_mirror,
    lower_mirror_body,
)
from catia_mcp.crosscad.lowering.revolve import lower_revolve
from catia_mcp.crosscad.lowering.sketch import lower_sketch
from catia_mcp.crosscad.lowering.surface import (
    lower_base_brep,
    lower_box,
    lower_knit_surface,
    lower_loft,
    lower_surface_cut,
    lower_surface_extrude,
    lower_surface_offset,
    lower_surface_planar,
    lower_surface_revolve,
    lower_surface_sweep,
    lower_sweep,
    lower_thicken,
    lower_trim_surface,
)

__all__ = [
    "lower_base_brep",
    "lower_box",
    "lower_chamfer",
    "lower_circular_pattern",
    "lower_combine",
    "lower_component",
    "lower_cosmetic_thread",
    "lower_draft",
    "lower_extrude",
    "lower_fillet",
    "lower_hole",
    "lower_knit_surface",
    "lower_linear_pattern",
    "lower_loft",
    "lower_mate",
    "lower_mirror",
    "lower_mirror_body",
    "lower_revolve",
    "lower_rib",
    "lower_shell",
    "lower_sketch",
    "lower_surface_cut",
    "lower_surface_extrude",
    "lower_surface_offset",
    "lower_surface_planar",
    "lower_surface_revolve",
    "lower_surface_sweep",
    "lower_sweep",
    "lower_thicken",
    "lower_trim_surface",
    "lower_var_fillet",
]
