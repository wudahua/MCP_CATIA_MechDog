# -*- coding: utf-8 -*-
"""Layer 1 CrossCAD-IR profile gate with CATIA-specific GAP & extension checks (zero COM)."""

from __future__ import annotations

from typing import Any

from crosscad_ir import validate as cx_validate

CATIA_EXTENSION_NAMESPACE = "catia"

CONTINUITY_KEYS: tuple[str, ...] = (
    "continuity",
    "start_continuity",
    "end_continuity",
    "boundary_continuity",
    "tangency",
    "start_tangency",
    "end_tangency",
)
_TRIVIAL_CONTINUITY_VALUES = frozenset({"", "none", "free", "g0", "position"})


def requests_uncalibrated_continuity(val: Any) -> bool:
    """Return True if a continuity/tangency attribute requests uncalibrated G1/G2 continuity."""
    if val is None or val is False:
        return False
    if val is True:
        return True
    if isinstance(val, str):
        return val.strip().lower() not in _TRIVIAL_CONTINUITY_VALUES
    if isinstance(val, list):
        return any(requests_uncalibrated_continuity(x) for x in val)
    if isinstance(val, dict):
        return any(requests_uncalibrated_continuity(v) for v in val.values())
    return True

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
    "surface_extrude",
    "surface_revolve",
    "surface_sweep",
    "surface_offset",
    "knit_surface",
    "trim_surface",
    "thicken",
    "surface_cut",
    "sweep",
    "base_brep",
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

    # Tier-1 surface hygiene guards (aligned with CrossCAD-IR PR #110, deduplicated
    # against crosscad_ir.validate so behavior is identical on 1.4.0/1.4.1 and >= 1.4.2).
    if isinstance(nodes, list):
        raw_prof = str(rep.profile_version or profile or "")
        raw_sv = str(rep.schema_version or "")
        if raw_prof.startswith("1.5") or raw_sv.endswith("/1.5"):
            prof_key = "1.5"
        elif raw_prof.startswith("1.4") or raw_sv.endswith("/1.4"):
            prof_key = "1.4"
        elif raw_prof.startswith("1.3") or raw_sv.endswith("/1.3"):
            prof_key = "1.3"
        elif raw_prof.startswith("1.2") or raw_sv.endswith("/1.2"):
            prof_key = "1.2"
        elif raw_prof.startswith("1.1") or raw_sv.endswith("/1.1"):
            prof_key = "1.1"
        else:
            prof_key = raw_prof or raw_sv

        seen_errors = {(e.get("code"), e.get("path")) for e in errors if isinstance(e, dict)}
        seen_gaps = {(g.get("code"), g.get("path")) for g in gaps if isinstance(g, dict)}
        seen_warnings = {(w.get("code"), w.get("path")) for w in warnings if isinstance(w, dict)}

        def _add_once(
            bucket: list[dict[str, Any]],
            seen: set[tuple[Any, Any]],
            code: str,
            path: str,
            message: str,
            node_id: str | None = None,
        ) -> None:
            key = (code, path)
            if key not in seen:
                seen.add(key)
                bucket.append(_issue(code, path, message, node_id=node_id))

        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("type") or "")
            nid = node.get("id")
            npath = f"$.nodes[{idx}]"

            if ntype == "surface_offset":
                if "reversed" in node and node.get("reversed") is not None and not isinstance(node["reversed"], bool):
                    _add_once(
                        errors, seen_errors, "CROSSCAD_PROFILE_INVALID", f"{npath}.reversed",
                        f"surface_offset.reversed must be a boolean (got {node['reversed']!r}).",
                        node_id=nid,
                    )
                if "reverse" in node:
                    rev_alias = node.get("reverse")
                    if not isinstance(rev_alias, bool):
                        _add_once(
                            errors, seen_errors, "CROSSCAD_PROFILE_INVALID", f"{npath}.reverse",
                            f"surface_offset.reverse must be a boolean (got {rev_alias!r}).",
                            node_id=nid,
                        )
                    elif (
                        "reversed" in node
                        and isinstance(node.get("reversed"), bool)
                        and node["reversed"] != rev_alias
                    ):
                        _add_once(
                            errors, seen_errors, "CROSSCAD_PROFILE_INVALID", f"{npath}.reverse",
                            f"Conflicting surface_offset direction keys: reversed={node['reversed']!r} disagrees with legacy reverse={rev_alias!r}.",
                            node_id=nid,
                        )
                    elif prof_key in ("1.3", "1.4", "1.5"):
                        _add_once(
                            errors, seen_errors, "CROSSCAD_PROFILE_INVALID", f"{npath}.reverse",
                            f"Profile {prof_key} surface_offset forbids legacy 'reverse'; use canonical 'reversed' (or run crosscad-ir normalize --target {prof_key}).",
                            node_id=nid,
                        )
                    else:
                        _add_once(
                            warnings, seen_warnings, "CROSSCAD_PROFILE_INVALID", f"{npath}.reverse",
                            "Legacy surface_offset.reverse alias detected; use canonical 'reversed' (run crosscad-ir normalize to migrate cleanly).",
                            node_id=nid,
                        )

            if ntype == "thicken" and ("side" not in node or node.get("side") is None):
                _add_once(
                    warnings, seen_warnings, "THICKEN_SIDE_OMITTED", f"{npath}.side",
                    "thicken omits explicit 'side'; adapter defaults diverge (Creo defaults to 'both'=2T while SW/CATIA/FreeCAD default to 'side1'=T). Always export explicit 'side'.",
                    node_id=nid,
                )

            if ntype in ("loft", "surface_loft", "surface_fill"):
                for ckey in CONTINUITY_KEYS:
                    if ckey in node and requests_uncalibrated_continuity(node[ckey]):
                        _add_once(
                            gaps, seen_gaps, "GAP_EXT_PRECONDITION_FAILED", f"{npath}.{ckey}",
                            f"Profile {prof_key} has not calibrated cross-CAD G1/G2 continuity on '{ntype}'; adapters must fail closed rather than silently downgrading G2 to G1.",
                            node_id=nid,
                        )

    # CATIA Batch-1 compile GAPs (only enforced when check_compile_gaps=True, i.e. L2).
    if check_compile_gaps and isinstance(nodes, list):
        # Phase 8.5 / CATIA-4 Fail-Closed: node-level UNDECLARED_VENDOR_FIELD
        # warnings from crosscad-ir >= 1.4.4 become hard errors at L2/execute.
        remaining_warnings: list[dict[str, Any]] = []
        for w in warnings:
            if isinstance(w, dict) and w.get("code") == "UNDECLARED_VENDOR_FIELD":
                _add_once(
                    errors,
                    seen_errors,
                    "UNDECLARED_VENDOR_FIELD",
                    str(w.get("path") or "$"),
                    str(w.get("message") or "Undeclared vendor field rejected at L2."),
                    node_id=w.get("node_id"),
                )
            else:
                remaining_warnings.append(w)
        warnings = remaining_warnings

        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            ntype = str(node.get("type") or "")
            nid = node.get("id")
            npath = f"$.nodes[{idx}]"
            if ntype == "curve_pattern" and prof_key == "1.5":
                _add_once(
                    gaps,
                    seen_gaps,
                    "GAP_UNSUPPORTED_SUBMODE",
                    npath,
                    "curve_pattern (Ext P1-2b) is not calibrated in CATIA lowering; failing closed.",
                    node_id=nid,
                )
            elif ntype == "sweep":
                raw_tw = node.get("twist_angle")
                if raw_tw is not None and not isinstance(raw_tw, bool):
                    try:
                        if abs(float(raw_tw)) > 1e-12:
                            _add_once(
                                gaps,
                                seen_gaps,
                                "GAP_UNSUPPORTED_SUBMODE",
                                f"{npath}.twist_angle",
                                f"sweep.twist_angle ({raw_tw}) (Ext P1-1) is not calibrated in CATIA lowering; failing closed.",
                                node_id=nid,
                            )
                    except (TypeError, ValueError):
                        pass
            elif ntype in SHEET_METAL_NODE_TYPES:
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
            if ntype == "extrude" and prof_key != "1.5":
                raw_draft = node.get("draft_angle")
                if raw_draft is not None and not isinstance(raw_draft, bool):
                    try:
                        if abs(float(raw_draft)) > 1e-12:
                            _add_once(
                                gaps,
                                seen_gaps,
                                "GAP_UNSUPPORTED_SUBMODE",
                                f"{npath}.draft_angle",
                                f"extrude.draft_angle ({raw_draft}) is not implemented in CATIA lowering; failing closed.",
                                node_id=nid,
                            )
                    except (TypeError, ValueError):
                        pass
                if bool(node.get("thin", False)):
                    _add_once(
                        gaps,
                        seen_gaps,
                        "GAP_UNSUPPORTED_SUBMODE",
                        f"{npath}.thin",
                        "extrude.thin=true is not calibrated in CATIA lowering; failing closed.",
                        node_id=nid,
                    )
                if "region_anchors" in node and node.get("region_anchors") is not None:
                    ra = node.get("region_anchors")
                    has_clean_2d = (
                        isinstance(ra, list)
                        and len(ra) > 0
                        and all(
                            isinstance(entry, dict)
                            and isinstance(
                                entry.get("point_2d")
                                if entry.get("point_2d") is not None
                                else entry.get("interior_point"),
                                (list, tuple),
                            )
                            and len(
                                entry.get("point_2d")
                                if entry.get("point_2d") is not None
                                else entry.get("interior_point")
                            ) == 2
                            for entry in ra
                        )
                    )
                    if not has_clean_2d:
                        _add_once(
                            gaps,
                            seen_gaps,
                            "GAP_UNSUPPORTED_SUBMODE",
                            f"{npath}.region_anchors",
                            "extrude.region_anchors requires non-empty clean 2D point_2d/interior_point entries; failing closed.",
                            node_id=nid,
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
