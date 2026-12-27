# -*- coding: utf-8 -*-
"""Layer 1 CrossCAD-IR profile gate with CATIA-specific GAP & extension checks (zero COM)."""

from __future__ import annotations

from typing import Any

from crosscad_ir import validate as cx_validate

CATIA_EXTENSION_NAMESPACE = "catia"

#: Batch-1 solid & assembly nodes supported by the offline CATIA compiler (report §5.3 & §12.6).
BATCH1_NODE_TYPES = frozenset({
    "sketch",
    "extrude",
    "revolve",
    "hole",
    "fillet",
    "chamfer",
    "shell",
    "linear_pattern",
    "circular_pattern",
    "mirror",
    "combine",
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

#: Forward-compatible topology selector ban (includes singular ``edge_index`` from CrossCAD-IR PR #7).
CATIA_FORBIDDEN_TOPOLOGY_KEYS = (
    "face_index",
    "edge_index",
    "edge_indices",
    "edge_conditions",
    "select_all_edges",
)

#: Known v1.2 Draft nodes (PR #7) explicitly reported as GAPs in Batch 1.
DEFERRED_V12_NODES = frozenset({"surface_cut", "var_fillet"})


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


def _scan_edge_index(obj: Any, path: str, node_id: str | None, errors: list[dict[str, Any]]) -> None:
    """Forward-compat check matching CrossCAD-IR PR #7 banning singular ``edge_index``."""
    if isinstance(obj, dict):
        if "edge_index" in obj:
            errors.append(
                _issue(
                    "TOPOLOGY_INDEX_IN_EXCHANGE",
                    f"{path}.edge_index",
                    "Layer 1 exchange graph forbids topology selector 'edge_index'.",
                    node_id=node_id,
                )
            )
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                _scan_edge_index(v, f"{path}.{k}", node_id, errors)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            if isinstance(item, (dict, list)):
                _scan_edge_index(item, f"{path}[{i}]", node_id, errors)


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

    # Forward-compat with CrossCAD-IR PR #7 (singular edge_index ban).
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if isinstance(nodes, list):
        already = {(e.get("code"), e.get("path")) for e in errors}
        extra_errs: list[dict[str, Any]] = []
        for idx, node in enumerate(nodes):
            if isinstance(node, dict):
                _scan_edge_index(node, f"$.nodes[{idx}]", node.get("id"), extra_errs)
        for e in extra_errs:
            if (e.get("code"), e.get("path")) not in already:
                errors.append(e)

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
                        "UNSUPPORTED_NODE_TYPE",
                        npath,
                        f"Profile 1.2 Draft node {ntype!r} is not yet implemented in CATIA Batch 1.",
                        node_id=nid,
                    )
                )
            elif ntype and ntype not in BATCH1_NODE_TYPES:
                gaps.append(
                    _issue(
                        "UNSUPPORTED_NODE_TYPE",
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
