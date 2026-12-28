# -*- coding: utf-8 -*-
"""Standard MCP Prompts and Resources for MCP_CATIA_MechDog.

Pure-Python module (zero COM imports) exposing 6 workflow prompts and 6
read-only reference resources so AI clients (WorkBuddy, Cursor, Claude Desktop)
apply field-verified CATIA V5 modeling, assembly, CrossCAD-IR, and debugging
patterns on the first try.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.types import (
    GetPromptResult,
    Prompt,
    PromptArgument,
    PromptMessage,
    Resource,
    TextContent,
)

from catia_mcp.results import ArgumentRejected

_PROMPTS: tuple[dict[str, Any], ...] = (
    {
        "name": "part_from_spec",
        "description": "Step-by-step workflow to model and numerically verify a native CATIA V5 .CATPart from a written specification.",
        "arguments": [
            {"name": "part_name", "description": "Target part name or part number.", "required": True},
            {"name": "material", "description": "Optional material or density note.", "required": False},
            {"name": "target_volume_mm3", "description": "Optional expected volume (mm^3) for verification.", "required": False},
        ],
    },
    {
        "name": "assembly_build_and_audit",
        "description": "Build a CATIA V5 .CATProduct assembly using verified constraints/poses and run a two-stage BVH clearance & interference audit.",
        "arguments": [
            {"name": "assembly_name", "description": "Assembly name or .CATProduct title.", "required": True},
            {"name": "part_count", "description": "Optional expected leaf instance count.", "required": False},
        ],
    },
    {
        "name": "crosscad_roundtrip",
        "description": "Import, export, or roundtrip a CATIA V5 part/assembly using frozen CrossCAD-IR Profile 1.2.0.",
        "arguments": [
            {"name": "direction", "description": "One of: import, export, roundtrip.", "required": True},
            {"name": "document_type", "description": "Optional: part or assembly (default: part).", "required": False},
        ],
    },
    {
        "name": "audit_step_assembly",
        "description": "Audit an external .stp/.step assembly or part file for BOM, mass/COG, BVH interference, and optional red/blue closeup renders.",
        "arguments": [
            {"name": "step_path", "description": "Path to the .stp or .step file.", "required": True},
            {"name": "clearance_threshold_mm", "description": "Optional near-clearance threshold in mm (default: 1.0).", "required": False},
        ],
    },
    {
        "name": "involute_gear_pair",
        "description": "Generate and assemble a meshing involute spur gear pair using pure-math catia_sketch_gear and verified clearances.",
        "arguments": [
            {"name": "module_mm", "description": "Gear module m (mm).", "required": True},
            {"name": "teeth_pinion", "description": "Pinion tooth count z1.", "required": True},
            {"name": "teeth_gear", "description": "Gear tooth count z2.", "required": True},
            {"name": "face_width_mm", "description": "Optional face width in mm (default: 10).", "required": False},
        ],
    },
    {
        "name": "debug_catia_failure",
        "description": "Diagnose a structured CodedError returned by this server without blindly retrying COM calls.",
        "arguments": [
            {"name": "error_code", "description": "Structured error code from the failed tool reply.", "required": True},
            {"name": "tool_name", "description": "Optional tool name that reported the error.", "required": False},
        ],
    },
)

_RESOURCES: tuple[dict[str, str], ...] = (
    {
        "uri": "catia://server/capabilities",
        "name": "Server Capabilities",
        "description": "Live server version, active profile, tool count, and verified B30/B32 boundaries (JSON).",
        "mimeType": "application/json",
    },
    {
        "uri": "catia://guides/modeling-playbook",
        "name": "CATIA V5 Modeling Playbook",
        "description": "Field-verified golden rules for reliable, self-verifying CATIA V5 part modeling (Markdown).",
        "mimeType": "text/markdown",
    },
    {
        "uri": "catia://guides/assembly-constraints",
        "name": "Assembly Constraints Guide",
        "description": "Verified B30 SP0 / B32 SP6 CatConstraintType codes, CreateReferenceFromName rules, and nested sub-assembly handling.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "catia://guides/crosscad-ir",
        "name": "CrossCAD-IR Profile 1.2.0 Guide",
        "description": "Part and assembly bidirectional import/export rules, row_major poses, and crosscad-package/1 layout.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "catia://guides/error-codes",
        "name": "Structured Error Codes Reference",
        "description": "Recovery playbook for common CodedError codes returned by the server.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "catia://profiles/summary",
        "name": "Toolset Profiles Summary",
        "description": "Tool counts and included modules for every named --profile (JSON).",
        "mimeType": "application/json",
    },
)

_GUIDE_MODELING_PLAYBOOK = """# CATIA V5 Modeling Playbook (Field-Verified on B30 SP0 / B32 SP6)

1. **Create & verify incrementally**: call `catia_new_part` -> draw closed sketch (`catia_create_sketch`, primitives, `catia_close_sketch`) -> build feature (`catia_pad` / `catia_pocket` / `catia_shaft` / `catia_groove` / `catia_hole` / `catia_stiffener`). Always read `volume_before_mm3` / `volume_after_mm3` / `delta_volume_mm3`.
2. **Use geometric anchors, never raw indexes**: query `catia_list_edges` / `catia_list_faces` and pass canonical fingerprints or `edge_anchors` (`near` + tolerance) to `catia_fillet`, `catia_var_fillet`, `catia_chamfer`, and `catia_shell`.
3. **Never trust `UNVERIFIED:`**: if a measurement cannot be completed, treat it as unverified and inspect with `catia_get_inertia`, `catia_get_extreme_point`, `catia_get_bounding_box`, or `catia_measure_topology`.
4. **Edit sketches instead of rebuilding**: use `catia_sketch_edit` and `catia_sketch_delete_element` when fixing one bad contour entity.
5. **Known B30 / B32 differences**:
   - `catia_gsd_multi_section_surface` fails on B32 (use `catia_gsd_blend` on B32).
   - `catia_hole(threaded=true)` fails on B32 (`FEATURE_INCOMPLETE`, rolled back).
6. **Clean GSD visibility**: after `catia_gsd_close_surface` + boolean operations, hide helper GSD surfaces with `catia_set_visibility` so STL envelopes measure only the solid.
7. **Always inspect `catia_diagnose`** first if a session behaves unexpectedly.
"""

_GUIDE_ASSEMBLY_CONSTRAINTS = """# Assembly Constraints Guide (B30 SP0 & B32 SP6 Verified)

Use `catia_add_assembly_constraint` (works via `Product.CreateReferenceFromName` + corrected `CatConstraintType` codes; disable only if `CATIA_MCP_ASSEMBLY_CONSTRAINTS=off`).

| Constraint | Code | Notes |
| --- | --- | --- |
| `fix` | `0` | Unary (`AddMonoEltCst`), ground base component first (stage 0). |
| `concentric` | `2` | **Always** `kind="axis"` on both sides (`Axis:(<cyl_face_nls>)`; NEVER code 3!). |
| `coincidence` | `2` | Datum/same-direction plane coincidence. |
| `contact` | `20` | Opposite-normal planar face contact (`SurfContact`). |
| `offset` | `1` | Dimensional distance (`value` in mm). |
| `parallel` | `8` | Plane/plane parallelism. |
| `perpendicular` | `11` | Plane/plane perpendicularity. |
| `tangent` | `4` | Plane/cylinder tangency. |
| `angle` | `6` | Dimensional angle (`value` in deg); verify pose readback (B30/B32 opposite-sign convention). |

## Key Rules
- **Solve order**: stage 0 (`fix`) -> stage 1 (`concentric`) -> stage 2 (`contact` / `coincidence`) -> stage 3 (`offset` / `parallel` / `perpendicular`) -> stage 4 (`angle` / `tangent`).
- **Nested sub-assemblies**: sibling parts inside a sub-assembly are constrained on `sub.ReferenceProduct.Connections("CATIAConstraints")`.
- **Closing order**: always close the parent `.CATProduct` BEFORE closing child `.CATPart` documents to avoid B30 COM hangs.
- **One-step audit**: call `catia_assembly_audit` for BOM, volume-weighted COG, two-stage BVH clearance/interference, CSV export, and optional red/blue closeups.
"""

_GUIDE_CROSSCAD_IR = """# CrossCAD-IR Profile 1.2.0 Guide (Part + Assembly Bidirectional)

1. **Import / execute**: call `catia_execute_ir` with either `ir` or `ir_file` (never both), defaulting to `verify_mode="final_reload"`. Invalid or GAP graphs are rejected offline (`native_called=false`).
2. **Export `.CATPart` or `.CATProduct`**: call `catia_export_ir(format="package", schema_version="crosscad-ir/1.2", output_path=...)`.
   - For `.CATPart`: emits `manifest.json`, `model.ir.json`, and `baseline.json`.
   - For `.CATProduct`: emits `manifest.json` (`kind="assembly"`), `assemblies/<slug>.ir.json`, deduplicated `parts/<slug>.ir.json`, and `baseline.json` — directly validated by `crosscad-ir validate <pkg_dir>`.
3. **Transform convention**: CrossCAD-IR `component.transform` defaults to **`row_major`** 13-tuples in meters; CATIA `Position.GetComponents` and `catia_set_component_transform` use **column-major** 13-tuples (automatically transposed in both directions).
4. **Strict Profile 1.2.0 rules**:
   - No invented nodes/fields/dialects; standalone `Draft` is excluded until upstream standardizes it.
   - Boolean tool bodies emit `"merge_result": false`.
   - `rib` emits canonical fields (`id`, `type`, `sketch`, `thickness`, optional `symmetric`) without non-canonical `mode`.
   - Exact `[0,0,0]` mate anchors require `"origin_anchor_verified": true`.
   - Assemblies include top-level `"document_type": "assembly"`.
"""

_GUIDE_ERROR_CODES = """# Structured Error Codes Reference

| Code | Meaning | Recommended Next Action |
| --- | --- | --- |
| `BAD_ARGUMENT` / `UNKNOWN_ARGUMENT` | Input violated schema or passed an undeclared key. | Inspect tool schema and retry; nothing touched CATIA. |
| `PRECONDITION_FAILED` | Missing active document, wrong doc type, or closed/open sketch mismatch. | Call `catia_diagnose` or open/activate the right document first. |
| `PARTIAL_EDGES_FAILED` | Fillet/chamfer missed one or more named edges. | Check rejected list from reply; re-query `catia_list_edges` or adjust radius/order. |
| `FILLET_OVERCUT` | Fillet/chamfer removed >3x analytic edge budget and rolled back. | Reduce radius or explicitly pass `allow_overcut=true` only if chain cut is intended. |
| `SWEEP_GUIDE_NOT_SINGLE_CURVE` | GSD `AddNewSweepExplicit` rejected a multi-curve guide even after 3D wire join fallback. | Split/join guide curves explicitly with `catia_gsd_extract` + `catia_gsd_join` or `catia_gsd_spline`. |
| `CROSSCAD_REJECTED` | CrossCAD-IR graph failed offline validation/profile gate (`native_called=false`). | Inspect `data.errors` and `data.gaps` before retrying. |
| `ANCHOR_UNRESOLVED` | Geometric face/axis anchor matched 0 or >1 faces. | Tighten `tol_mm` or provide `area_mm2` / `geometry_name` from `catia_list_faces`. |
| `UNSUPPORTED_CAPABILITY` | Feature intentionally disabled or unsupported in this build (e.g. `CATIA_MCP_ASSEMBLY_CONSTRAINTS=off`). | Follow `next_actions` in the reply. |
| `COM_ERROR` | Raw COM automation failure. | Call `catia_diagnose` to inspect active document, in-work object, and COM state. |
"""


def list_prompts_spec() -> list[Prompt]:
    """Return MCP ``Prompt`` objects for ``list_prompts``."""
    return [
        Prompt(
            name=p["name"],
            description=p["description"],
            arguments=[PromptArgument(**a) for a in p["arguments"]],
        )
        for p in _PROMPTS
    ]


def render_prompt(name: str, arguments: dict[str, str] | None = None) -> GetPromptResult:
    """Render one named prompt into a ``GetPromptResult``."""
    args = arguments or {}
    match name:
        case "part_from_spec":
            part_name = str(args.get("part_name") or "NewPart")
            mat = f" Material note: {args['material']}." if args.get("material") else ""
            vol = f" Target volume: {args['target_volume_mm3']} mm^3." if args.get("target_volume_mm3") else ""
            text = (
                f"Build native CATIA V5 part '{part_name}'.{mat}{vol}\n"
                "1. Call `catia_new_part` with `defer_save=true` and set part number via `catia_set_part_number`.\n"
                "2. Draw each closed profile with `catia_create_sketch` -> sketch primitives -> `catia_close_sketch`.\n"
                "3. Build features (`catia_pad`, `catia_pocket`, `catia_shaft`, `catia_groove`, `catia_hole`, `catia_stiffener`, `catia_shell`).\n"
                "4. Before `catia_fillet`, `catia_var_fillet`, or `catia_chamfer`, read `catia_list_edges` and pass geometric anchors or fingerprints.\n"
                "5. Verify with `catia_get_inertia`, `catia_get_extreme_point` (or `catia_get_bounding_box`), and `catia_measure_topology` before saving."
            )
            return GetPromptResult(
                description=f"Build and verify CATIA V5 part '{part_name}'",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case "assembly_build_and_audit":
            asm = str(args.get("assembly_name") or "Assembly")
            cnt = f" (expected {args['part_count']} leaf instance(s))" if args.get("part_count") else ""
            text = (
                f"Build and audit CATIA V5 assembly '{asm}'{cnt}.\n"
                "1. Call `catia_new_product`, add components via `catia_add_component` (or `catia_copy_component` for repeats).\n"
                "2. Apply constraints in stage order with `catia_add_assembly_constraint`: fix (0) -> concentric (1) -> contact/coincidence (2) -> offset/parallel/perpendicular (3) -> angle/tangent (4).\n"
                "3. Use `catia_solve_alignment` when solving rigid poses directly.\n"
                "4. Run `catia_assembly_audit(verify_overlaps=true)` and inspect `true_interferences`, `nominal_fits`, `aabb_false_positives_eliminated`, and COG.\n"
                "5. Close the parent `.CATProduct` BEFORE closing child `.CATPart` documents."
            )
            return GetPromptResult(
                description=f"Build and audit assembly '{asm}'",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case "crosscad_roundtrip":
            direction = str(args.get("direction") or "roundtrip").strip().lower()
            dtype = str(args.get("document_type") or "part").strip().lower()
            text = (
                f"Perform CrossCAD-IR Profile 1.2.0 {direction} for a {dtype}.\n"
                "- Import/replay: call `catia_execute_ir(ir_file=..., verify_mode='final_reload')` and check `baseline_verdict`.\n"
                "- Export: call `catia_export_ir(format='package', schema_version='crosscad-ir/1.2', output_path=...)`.\n"
                "- Verify `crosscad-ir validate <pkg_dir>` passes with 0 errors and 0 gaps.\n"
                "- Never emit non-standard fields; boolean tool bodies must carry `merge_result: false`, `rib` omits `mode`, and assemblies declare `document_type: 'assembly'` with `row_major` transforms."
            )
            return GetPromptResult(
                description=f"CrossCAD-IR {direction} ({dtype})",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case "audit_step_assembly":
            step_path = str(args.get("step_path") or "<path.stp>")
            thr = str(args.get("clearance_threshold_mm") or "1.0")
            text = (
                f"Audit external STEP file '{step_path}' (clearance threshold {thr} mm).\n"
                "Preferred one-command CLI: `catia-mcp audit-step \"" + step_path + "\" --output-dir audit_out --clearance-threshold " + thr + "`.\n"
                "Or via MCP: open the `.stp` file with `catia_open_document`, then call `catia_assembly_audit(verify_overlaps=true, clearance_threshold_mm=" + thr + ", report_path='audit_out/report.md', bom_csv_path='audit_out/bom.csv', interference_closeup_dir='audit_out/closeups')`.\n"
                "For single-part STEP files, call `catia_get_inertia`, `catia_get_bounding_box`, and `catia_measure_topology`."
            )
            return GetPromptResult(
                description=f"Audit external STEP file '{step_path}'",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case "involute_gear_pair":
            m = str(args.get("module_mm") or "2.5")
            z1 = str(args.get("teeth_pinion") or "14")
            z2 = str(args.get("teeth_gear") or "28")
            fw = str(args.get("face_width_mm") or "10")
            text = (
                f"Design and mesh an involute spur gear pair: m={m} mm, z1={z1}, z2={z2}, face width={fw} mm.\n"
                "1. Center distance a = m * (z1 + z2) / 2.\n"
                "2. For each gear, call `catia_new_part` -> `catia_create_sketch` -> `catia_sketch_gear(module_mm=..., teeth=..., backlash_mm=0.08)` -> `catia_close_sketch` -> `catia_pad(height=" + fw + ")`.\n"
                "3. Assemble both gears at distance `a` with `rotation_deg = 180 / z2` offset on the mating gear when needed.\n"
                "4. Run `catia_assembly_audit(verify_overlaps=true)` to confirm zero gear-to-gear interference."
            )
            return GetPromptResult(
                description=f"Involute spur gear pair m={m} z={z1}/{z2}",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case "debug_catia_failure":
            code = str(args.get("error_code") or "COM_ERROR")
            tn = f" from `{args['tool_name']}`" if args.get("tool_name") else ""
            text = (
                f"Diagnose error code `{code}`{tn}.\n"
                "1. Read resource `catia://guides/error-codes` for recovery actions.\n"
                "2. Call `catia_diagnose` (read-only) to check active document, in-work object, and COM health.\n"
                "3. Do NOT blindly repeat a failed write; confirm rollback state (`modified`, `rolled_back`) first."
            )
            return GetPromptResult(
                description=f"Debug CATIA error '{code}'",
                messages=[PromptMessage(role="user", content=TextContent(type="text", text=text))],
            )
        case _:
            raise ArgumentRejected(
                f"Unknown prompt: {name!r}. Available: {', '.join(p['name'] for p in _PROMPTS)}",
                code="UNKNOWN_PROMPT",
                stage="validate",
                modified=False,
            )


def list_resources_spec() -> list[Resource]:
    """Return MCP ``Resource`` objects for ``list_resources``."""
    return [
        Resource(
            uri=r["uri"],
            name=r["name"],
            description=r["description"],
            mimeType=r["mimeType"],
        )
        for r in _RESOURCES
    ]


def read_resource_content(
    uri: str,
    *,
    version: str,
    profile: str,
    tool_count: int,
    profiles_summary: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Return ``(content_text, mime_type)`` for a ``catia://`` resource URI."""
    key = str(uri).strip()
    if key == "catia://server/capabilities":
        payload = {
            "server": "catia-v5-mcp",
            "version": version,
            "profile": profile,
            "tool_count": tool_count,
            "crosscad_ir_profile": "1.2.0",
            "bidirectional_crosscad_ir": {"part": True, "assembly": True},
            "verified_baselines": ["CATIA V5-6R2020 (B30 SP0)", "CATIA V5-6R2022 (B32 SP6)"],
            "assembly_constraints_verified": 9,
            "known_build_differences": {
                "B32_multi_section_surface": "fails; use catia_gsd_blend",
                "B32_threaded_hole": "fails with FEATURE_INCOMPLETE and rolls back",
            },
            "prompts_count": len(_PROMPTS),
            "resources_count": len(_RESOURCES),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json"
    if key == "catia://guides/modeling-playbook":
        return _GUIDE_MODELING_PLAYBOOK, "text/markdown"
    if key == "catia://guides/assembly-constraints":
        return _GUIDE_ASSEMBLY_CONSTRAINTS, "text/markdown"
    if key == "catia://guides/crosscad-ir":
        return _GUIDE_CROSSCAD_IR, "text/markdown"
    if key == "catia://guides/error-codes":
        return _GUIDE_ERROR_CODES, "text/markdown"
    if key == "catia://profiles/summary":
        return json.dumps(profiles_summary or {}, ensure_ascii=False, indent=2), "application/json"
    raise ArgumentRejected(
        f"Unknown resource URI: {key!r}. Available: {', '.join(r['uri'] for r in _RESOURCES)}",
        code="UNKNOWN_RESOURCE",
        stage="validate",
        modified=False,
    )
