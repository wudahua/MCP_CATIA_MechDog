# -*- coding: utf-8 -*-
"""Layer 1 CrossCAD-IR profile gate with CATIA-specific GAP & extension checks (zero COM)."""

from __future__ import annotations

from typing import Any

from crosscad_ir import validate as cx_validate

CATIA_EXTENSION_NAMESPACE = "catia"

#: Solid, Profile 1.2/1.3 surface/var_fillet/draft, and assembly nodes supported by the offline CATIA compiler.
BATCH1_NODE_TYPES = frozenset({
    "box",
    "sketch",
    "extrude",
    "revolve",
    "hole",
    "fillet",
    "var_fillet",
    "chamfer",
    "shell",
    "loft",
    "rib",
    "draft",
    "cosmetic_thread",
    "linear_pattern",
    "circular_pattern",
    "mirror",
    "mirror_body",
    "combine",
    "surface_planar",
    "surface_revolve",
    "surface_sweep",
    "surface_offset",
    "trim_surface",
    "thicken",
    "surface_cut",
    "sweep",
    "component",
    "mate",
})

#: Sheet-metal nodes permanently lacking CATIA Automation geometry APIs.
SHEET_METAL_NODE_TYPES = frozenset({
    "sheet_metal",
    "sketched_bend",
    "edge_flange",
    "hem",
})

#: Kept exported for backward import compatibility; v1.2 nodes are now implemented.
DEFERRED_V12_NODES: frozenset[str] = frozenset()


def _issue(
    code: str,
    path: str,
    message: str,
    *,
    node_id: str | None = None,
    hint: str | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "path": path,
        "node_id": node_id,
        "message": message,
        "hint": hint,
    }


def check_catia_profile(
    graph: dict[str, Any],
    *,
    profile: str | None = None,
    check_compile_gaps: bool = True,
) -> dict[str, Any]:
    """Validate ``graph`` with ``crosscad_ir.validate`` plus CATIA-specific rules.

    Never mutates ``graph`` and never implicitly normalizes.
    """
    rep = cx_validate(graph, profile=profile)
    errors = list(rep.errors)
    gaps = list(rep.gaps)
    warnings = list(rep.warnings)

    nodes = graph.get("nodes") if isinstance(graph, dict) else None

    # Extension declaration checks (ADR-004).
    if isinstance(graph, dict):
        req_ext = graph.get("extensions_required") or []
        used_ext = graph.get("extensions_used") or []
        if isinstance(req_ext, list):
            for ns in req_ext:
                if ns != CATIA_EXTENSION_NAMESPACE:
                    gaps.append(
                        _issue(
                            "EXTENSION_REQUIRED_UNSUPPORTED",
                            "$.extensions_required",
                            f"Required extension namespace {ns!r} is not supported by CATIA.",
                            hint="Remove from extensions_required or execute on the owning CAD.",
                        )
                    )
        if isinstance(used_ext, list):
            for ns in used_ext:
                if ns != CATIA_EXTENSION_NAMESPACE:
                    warnings.append(
                        _issue(
                            f"EXTENSION_IGNORED:{ns}",
                            "$.extensions_used",
                            f"Non-required extension namespace {ns!r} ignored by CATIA.",
                        )
                    )

    # CATIA Batch-1 compile GAPs (only enforced when check_compile_gaps=True, i.e. L2).
    if check_compile_gaps and isinstance(nodes, list):
        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("type") or "")
            nid = node.get("id")
            npath = f"$.nodes[{idx}]"
            if ntype in SHEET_METAL_NODE_TYPES:
                gaps.append(
                    _issue(
                        "GAP_NO_SHEET_METAL_GEOMETRY",
                        npath,
                        f"Node type {ntype!r} cannot be built: CATIA Automation exposes no sheet-metal geometry API.",
                        node_id=nid,
                    )
                )
            elif ntype in DEFERRED_V12_NODES:
                gaps.append(
                    _issue(
                        "GAP_UNSUPPORTED_NODE_V1",
                        npath,
                        f"Profile 1.2 node {ntype!r} is not yet implemented in CATIA Batch 1.",
                        node_id=nid,
                        hint=(
                            "For surface_cut use side in {'positive', 'negative'}; "
                            "for var_fillet use required edges + control_points XOR start_radius/end_radius."
                        ),
                    )
                )
            elif ntype and ntype not in BATCH1_NODE_TYPES:
                gaps.append(
                    _issue(
                        "GAP_UNSUPPORTED_NODE_V1",
                        npath,
                        f"Node type {ntype!r} is outside CATIA Batch-1 lowering scope.",
                        node_id=nid,
                    )
                )

    accepted = len(errors) == 0 and (
        not any(g.get("code") == "EXTENSION_REQUIRED_UNSUPPORTED" for g in gaps)
    )
    ok = accepted and (len(gaps) == 0 if check_compile_gaps else True)
    return {
        "ok": ok,
        "accepted": accepted,
        "schema_version": rep.schema_version,
        "profile_version": rep.profile_version,
        "errors": errors,
        "gaps": gaps,
        "warnings": warnings,
    }
