# -*- coding: utf-8 -*-
"""Offline guards and S0/S1 rollback snapshot diff helpers (zero COM)."""

from __future__ import annotations

from typing import Any

GSD_NODE_TYPES = frozenset({
    "surface_extrude",
    "surface_revolve",
    "surface_planar",
    "surface_loft",
    "surface_sweep",
    "surface_offset",
    "surface_fill",
    "knit_surface",
    "trim_surface",
    "surface_cut",
    "thicken",
    "helix",
})


def needs_body_reactivation(prev_node_type: str | None, cur_node_type: str) -> bool:
    """True when transitioning from a GSD node back to a Part Design solid node."""
    if not prev_node_type:
        return False
    return prev_node_type in GSD_NODE_TYPES and cur_node_type not in GSD_NODE_TYPES


def build_volume_expect(
    *,
    operation: str,
    tol_rel: float = 1e-3,
) -> dict[str, Any]:
    """Build a minimal deterministic assertion dict for a solid material change."""
    if operation == "boss":
        return {"delta_volume_sign": "+", "tol_rel": tol_rel}
    if operation == "cut":
        return {"delta_volume_sign": "-", "tol_rel": tol_rel}
    return {"tol_rel": tol_rel}


def diff_model_snapshots(s0: dict[str, Any], s1: dict[str, Any]) -> list[str]:
    """Compare S0 (pre-plan) and S1 (post-rollback) structural snapshots (P1-4).

    Never compares unstable COM sketch-absorption IDs; checks only body names,
    ordered ``Shapes`` count/types, ``HybridBodies`` counts, and ``InWorkObject``.
    """
    mismatches: list[str] = []
    if s0.get("bodies") != s1.get("bodies"):
        mismatches.append(f"bodies: {s0.get('bodies')} != {s1.get('bodies')}")
    if s0.get("shapes_count") != s1.get("shapes_count"):
        mismatches.append(f"shapes_count: {s0.get('shapes_count')} != {s1.get('shapes_count')}")
    if s0.get("shape_types") != s1.get("shape_types"):
        mismatches.append(f"shape_types: {s0.get('shape_types')} != {s1.get('shape_types')}")
    if s0.get("hybrid_bodies") != s1.get("hybrid_bodies"):
        mismatches.append(f"hybrid_bodies: {s0.get('hybrid_bodies')} != {s1.get('hybrid_bodies')}")
    if s0.get("in_work_object") != s1.get("in_work_object"):
        mismatches.append(
            f"in_work_object: {s0.get('in_work_object')!r} != {s1.get('in_work_object')!r}"
        )
    return mismatches
