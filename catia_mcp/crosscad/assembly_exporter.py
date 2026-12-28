# -*- coding: utf-8 -*-
"""Assembly-level CrossCAD-IR Layer 1 exporter for CATIA V5 ``.CATProduct`` documents.

Strictly emits frozen CrossCAD-IR Profile 1.2.0 ``component`` and ``mate`` nodes:
  * Converts CATIA column-major ``Position.GetComponents`` (mm) into canonical
    ``row_major`` meters 13-tuples (``rotation_order="row_major"``).
  * Deduplicates unique child ``.CATPart`` documents and exports each via
    :func:`catia_mcp.crosscad.exporter._export_part_doc_to_graph`.
  * Emits all ``component`` nodes before any ``mate`` node.
  * Resolves ``CATIAConstraints`` BRep element ``DisplayName`` strings against
    ``_enumerate_part_faces`` to emit geometric SI anchors (setting
    ``origin_anchor_verified=True`` whenever an anchor sits at exact ``[0,0,0]``).
  * Reports honest gaps for nested sub-assemblies, unsupported constraint codes,
    or unresolvable anchors.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from crosscad_ir import validate as cx_validate

from catia_mcp.assembly_refs import _enumerate_part_faces
from catia_mcp.crosscad.baseline import catia_inertia_to_baseline
from catia_mcp.crosscad.exporter import (
    _export_part_doc_to_graph,
    _invoke_tool,
    _round_m,
    _round_vec_m,
    _slug_id,
)
from catia_mcp.crosscad.units import deg_to_rad, mm_to_m
from catia_mcp.results import CodedError, success_result
from catia_mcp.tools.assembly.helpers import batch_positions, position_components

_GEOM_NAME_TO_KIND: dict[int, str] = {
    4: "cylinder",
    5: "cone",
    6: "sphere",
    7: "plane",
}

_CONSTRAINT_CODE_TO_MATE: dict[int, str] = {
    0: "lock",
    1: "distance",
    2: "coincident",  # upgraded to "concentric" when both elements carry Axis:(...)
    4: "tangent",
    6: "angle",
    8: "parallel",
    11: "perpendicular",
    20: "coincident",
}

_ORIENT_CODE_TO_ALIGNMENT: dict[int, str] = {
    0: "aligned",
    1: "anti_aligned",
}

_ALIGNED_MATE_TYPES = frozenset({"coincident", "distance", "angle"})
_BRP_RE = re.compile(r"Brp:\([^)]+\)")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _clean_num(val: float) -> float:
    return 0.0 if val == 0.0 else val


def _catia_pose_to_row_major_m(comps: list[float]) -> list[float]:
    """Convert CATIA column-major 12-tuple (mm) to canonical row-major 13-tuple (m)."""
    c = [float(x) for x in comps]
    return [
        _clean_num(round(c[0], 9)), _clean_num(round(c[3], 9)), _clean_num(round(c[6], 9)),
        _clean_num(round(c[1], 9)), _clean_num(round(c[4], 9)), _clean_num(round(c[7], 9)),
        _clean_num(round(c[2], 9)), _clean_num(round(c[5], 9)), _clean_num(round(c[8], 9)),
        _round_m(mm_to_m(c[9])), _round_m(mm_to_m(c[10])), _round_m(mm_to_m(c[11])),
        1.0,
    ]


def _match_face_by_display_name(
    faces: list[dict[str, Any]],
    brep: str,
) -> dict[str, Any] | None:
    """Find the face matching a constraint element's BRep string."""
    for f in faces:
        if f.get("nls") == brep:
            return f
    m = _BRP_RE.search(brep)
    if m:
        core = m.group(0)
        hits = [f for f in faces if core in str(f.get("nls") or "")]
        if len(hits) == 1:
            return hits[0]
    return None


def _parse_display_name(display_name: str) -> tuple[str | None, str, bool]:
    """Parse ``<root>/<inst>/!<tail>`` -> ``(inst_name, brep, is_axis)``."""
    if "/!" not in display_name:
        return None, "", False
    prefix, tail = display_name.split("/!", 1)
    inst_name = prefix.split("/")[-1].strip() or None
    is_axis = tail.startswith("Axis:(") and tail.endswith(")")
    brep = tail[6:-1] if is_axis else tail
    return inst_name, brep, is_axis


def _build_assembly_baseline(tool_router: dict[str, Any] | None) -> dict[str, Any] | None:
    in_res = _invoke_tool(tool_router, "catia_get_inertia", {})
    if not in_res or not in_res.get("ok", True):
        return None
    inertia = in_res.get("data") or {}
    if inertia.get("volume_mm3") is None or inertia.get("area_mm2") is None:
        return None
    tight_bbox: dict[str, Any] | None = None
    bb_res = _invoke_tool(tool_router, "catia_get_bounding_box", {})
    if bb_res and bb_res.get("ok", True):
        bb_data = bb_res.get("data") or {}
        mn = bb_data.get("min")
        mx = bb_data.get("max")
        if isinstance(mn, dict) and isinstance(mx, dict) and all(ax in mn and ax in mx for ax in "xyz"):
            tight_bbox = {
                "min": {ax: float(mn[ax]) for ax in "xyz"},
                "max": {ax: float(mx[ax]) for ax in "xyz"},
            }
    return catia_inertia_to_baseline(inertia, tight_bbox_mm=tight_bbox, source_cad="catia")


def export_assembly_to_ir(
    conn: Any,
    tool_router: dict[str, Any] | None,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Export active ``.CATProduct`` to validated CrossCAD-IR Layer 1 assembly graph."""
    raw_sv = args.get("schema_version")
    schema_version = str(raw_sv or "crosscad-ir/1.2").strip()
    if schema_version not in ("crosscad-ir/1.0", "crosscad-ir/1.1", "crosscad-ir/1.2"):
        raise CodedError(
            f"Unsupported export schema_version {schema_version!r}.",
            code="EXPORT_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    out_format = str(args.get("format") or "ir").strip().lower()
    if out_format not in ("ir", "package"):
        raise CodedError(
            f"Unsupported export format {out_format!r}; expected 'ir' or 'package'.",
            code="EXPORT_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    include_baseline = bool(args.get("include_baseline", True))
    output_path_arg = args.get("output_path")

    conn.ensure_connected()
    app = conn.app
    doc = conn.active_document
    root = doc.Product
    prods = root.Products
    count = int(prods.Count)
    if count <= 0:
        raise CodedError(
            "Active CATProduct contains no child components to export.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )

    warnings: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    used_comp_ids: set[str] = set()
    used_part_slugs: set[str] = set()
    used_mate_ids: set[str] = set()

    poses = batch_positions(app, prods, count)
    comp_nodes: list[dict[str, Any]] = []
    parts_by_key: dict[str, str] = {}
    parts_map: dict[str, dict[str, Any]] = {}
    inst_to_comp_id: dict[str, str] = {}
    inst_to_part_doc: dict[str, Any] = {}
    face_cache: dict[str, list[dict[str, Any]]] = {}

    for i in range(1, count + 1):
        child = prods.Item(i)
        inst_name = str(getattr(child, "Name", f"comp_{i}"))
        try:
            ref_prod = child.ReferenceProduct
            child_doc = ref_prod.Parent
        except Exception as exc:  # noqa: BLE001
            gaps.append({
                "code": "COMPONENT_DOC_UNREADABLE",
                "feature": inst_name,
                "message": f"Cannot access child document for {inst_name!r}: {exc}",
            })
            continue

        child_doc_name = str(getattr(child_doc, "Name", f"part_{i}"))
        if child_doc_name.lower().endswith(".catproduct") or not hasattr(child_doc, "Part"):
            gaps.append({
                "code": "SUBASSEMBLY_EXPORT_NOT_SUPPORTED",
                "feature": inst_name,
                "message": (
                    f"Nested sub-assembly {child_doc_name!r} is not flattened in assembly export yet."
                ),
            })
            continue

        doc_full = str(getattr(child_doc, "FullName", "") or "")
        part_key = (doc_full or child_doc_name).lower()
        if part_key not in parts_by_key:
            stem = Path(doc_full or child_doc_name).stem
            part_slug = _slug_id(stem, "part", len(parts_by_key) + 1, used_part_slugs)
            try:
                p_exp = _export_part_doc_to_graph(app, child_doc, schema_version=schema_version)
            except CodedError as exc:
                gaps.append({
                    "code": str(exc.code),
                    "feature": child_doc_name,
                    "message": str(exc),
                })
                continue
            parts_by_key[part_key] = part_slug
            parts_map[f"parts/{part_slug}.ir.json"] = p_exp["graph"]
            warnings.extend(p_exp["warnings"])
            gaps.extend(p_exp["gaps"])

        part_slug = parts_by_key[part_key]
        raw_pose = poses[i - 1] if (poses is not None and i - 1 < len(poses)) else None
        if raw_pose is None:
            raw_pose = position_components(app, child.Position)
        tf13 = _catia_pose_to_row_major_m(raw_pose)

        comp_id = _slug_id(inst_name, "comp", i, used_comp_ids)
        comp_nodes.append({
            "id": comp_id,
            "type": "component",
            "source": {"path": f"parts/{part_slug}.ir.json"},
            "transform": tf13,
            "rotation_order": "row_major",
        })
        inst_to_comp_id[inst_name] = comp_id
        inst_to_part_doc[inst_name] = (part_key, child_doc)

    if not comp_nodes:
        raise CodedError(
            "No exportable child CATPart components found in active CATProduct.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )

    mate_nodes: list[dict[str, Any]] = []
    try:
        csts = root.Connections("CATIAConstraints")
        cst_count = int(csts.Count)
    except Exception:  # noqa: BLE001
        csts = None
        cst_count = 0

    for k in range(1, cst_count + 1):
        cst = csts.Item(k)
        cst_name = str(getattr(cst, "Name", f"cst_{k}"))
        try:
            ctype = int(cst.Type)
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "CONSTRAINT_TYPE_UNREADABLE", "feature": cst_name, "message": str(exc)})
            continue
        if ctype not in _CONSTRAINT_CODE_TO_MATE:
            gaps.append({
                "code": "UNSUPPORTED_CONSTRAINT_TYPE",
                "feature": cst_name,
                "message": f"CATIA constraint type code {ctype} is not mapped to CrossCAD-IR Layer 1.",
            })
            continue

        base_mate = _CONSTRAINT_CODE_TO_MATE[ctype]
        if base_mate == "lock":
            try:
                disp = str(cst.GetConstraintElement(1).DisplayName)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CONSTRAINT_ANCHOR_UNRESOLVED", "feature": cst_name, "message": str(exc)})
                continue
            inst_name, _, _ = _parse_display_name(disp)
            comp_id = inst_to_comp_id.get(inst_name or "")
            if not comp_id:
                gaps.append({
                    "code": "CONSTRAINT_ANCHOR_UNRESOLVED",
                    "feature": cst_name,
                    "message": f"Lock target instance {inst_name!r} was not exported.",
                })
                continue
            mid = _slug_id(cst_name, "mate_lock", k, used_mate_ids)
            mate_nodes.append({
                "id": mid,
                "type": "mate",
                "mate_type": "lock",
                "sides": [{"component": comp_id, "kind": "component"}],
            })
            continue

        # Binary constraint
        parsed_sides: list[tuple[str, str, bool]] = []
        side_err: str | None = None
        for idx in (1, 2):
            try:
                disp = str(cst.GetConstraintElement(idx).DisplayName)
            except Exception as exc:  # noqa: BLE001
                side_err = f"Element {idx} DisplayName unreadable: {exc}"
                break
            inst_name, brep, is_axis = _parse_display_name(disp)
            if not inst_name or inst_name not in inst_to_comp_id:
                side_err = f"Element {idx} instance {inst_name!r} not found in exported components."
                break
            parsed_sides.append((inst_name, brep, is_axis))
        if side_err is not None or len(parsed_sides) != 2:
            gaps.append({
                "code": "CONSTRAINT_ANCHOR_UNRESOLVED",
                "feature": cst_name,
                "message": side_err or "Could not parse both constraint elements.",
            })
            continue

        mate_type = "concentric" if (ctype == 2 and all(s[2] for s in parsed_sides)) else base_mate
        sides: list[dict[str, Any]] = []
        anchor_err: str | None = None
        for inst_name, brep, is_axis in parsed_sides:
            part_key, pdoc = inst_to_part_doc[inst_name]
            if part_key not in face_cache:
                try:
                    face_cache[part_key] = _enumerate_part_faces(app, pdoc)
                except Exception as exc:  # noqa: BLE001
                    anchor_err = f"Face enumeration failed for {inst_name!r}: {exc}"
                    break
            face = _match_face_by_display_name(face_cache[part_key], brep)
            if face is None:
                anchor_err = f"Could not resolve BRep anchor on {inst_name!r}: {brep[:80]!r}"
                break
            near_m = _round_vec_m(face["cog_mm"])
            anchor: dict[str, Any] = {"near": near_m}
            kind_str = _GEOM_NAME_TO_KIND.get(int(face.get("geometry_name", -1)))
            if kind_str:
                anchor["kind"] = kind_str
            if all(abs(v) <= 1e-12 for v in near_m):
                anchor["origin_anchor_verified"] = True
            sides.append({
                "component": inst_to_comp_id[inst_name],
                "kind": "axis" if (is_axis or mate_type == "concentric") else "face",
                "anchor": anchor,
            })
        if anchor_err is not None or len(sides) != 2:
            gaps.append({
                "code": "CONSTRAINT_ANCHOR_UNRESOLVED",
                "feature": cst_name,
                "message": anchor_err or "Unresolved anchor on binary constraint.",
            })
            continue

        mid = _slug_id(cst_name, f"mate_{mate_type}", k, used_mate_ids)
        mnode: dict[str, Any] = {
            "id": mid,
            "type": "mate",
            "mate_type": mate_type,
            "sides": sides,
        }
        if mate_type in _ALIGNED_MATE_TYPES:
            try:
                orient = int(cst.Orientation)
                if orient in _ORIENT_CODE_TO_ALIGNMENT:
                    mnode["alignment"] = _ORIENT_CODE_TO_ALIGNMENT[orient]
            except Exception:  # noqa: BLE001
                pass
        if mate_type == "distance":
            try:
                mnode["distance"] = _round_m(mm_to_m(float(cst.Dimension.Value)))
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CONSTRAINT_DIM_UNREADABLE", "feature": cst_name, "message": str(exc)})
                continue
        elif mate_type == "angle":
            try:
                mnode["angle"] = round(deg_to_rad(float(cst.Dimension.Value)), 9)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CONSTRAINT_DIM_UNREADABLE", "feature": cst_name, "message": str(exc)})
                continue
        mate_nodes.append(mnode)

    nodes = comp_nodes + mate_nodes
    graph: dict[str, Any] = {
        "schema_version": schema_version,
        "document_type": "assembly",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": nodes,
    }
    rep = cx_validate(graph)
    if rep.errors:
        raise CodedError(
            f"Exported assembly CrossCAD-IR failed validation ({len(rep.errors)} error(s)): "
            f"{rep.errors[0].get('message')}",
            code="EXPORT_INVALID_IR",
            stage="validate",
            modified=False,
        )

    baseline = _build_assembly_baseline(tool_router) if include_baseline else None
    written_files: list[str] = []
    if output_path_arg:
        out_path = Path(str(output_path_arg)).expanduser().resolve()
        if out_format == "package":
            out_path.mkdir(parents=True, exist_ok=True)
            raw_root_name = str(getattr(root, "Name", "") or "").strip()
            if not raw_root_name or re.fullmatch(r"product\d*", raw_root_name, re.I):
                raw_root_name = out_path.name
            asm_slug = _slug_id(raw_root_name, "assembly", 1, set())
            entry_rel = f"assemblies/{asm_slug}.ir.json"
            entry_file = out_path / entry_rel
            entry_file.parent.mkdir(parents=True, exist_ok=True)
            entry_bytes = (json.dumps(graph, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            entry_file.write_bytes(entry_bytes)
            written_files.append(str(entry_file))
            asm_entries = [{"path": entry_rel, "sha256": _sha256_bytes(entry_bytes)}]
            part_entries: list[dict[str, str]] = []
            for rel_path, p_graph in sorted(parts_map.items()):
                pf = out_path / rel_path
                pf.parent.mkdir(parents=True, exist_ok=True)
                pb = (json.dumps(p_graph, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                pf.write_bytes(pb)
                written_files.append(str(pf))
                part_entries.append({"path": rel_path, "sha256": _sha256_bytes(pb)})
            b_sha: str | None = None
            if baseline is not None:
                bf = out_path / "baseline.json"
                bb = (json.dumps(baseline, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                bf.write_bytes(bb)
                written_files.append(str(bf))
                b_sha = _sha256_bytes(bb)
            manifest = {
                "package_version": "crosscad-package/1",
                "package_schema": "crosscad-package/1",
                "kind": "assembly",
                "schema_version": schema_version,
                "source_cad": "catia",
                "entry": entry_rel,
                "entry_sha256": _sha256_bytes(entry_bytes),
                "assemblies": asm_entries,
                "parts": part_entries,
                "baseline_file": "baseline.json" if baseline is not None else None,
                "baseline_sha256": b_sha,
                "component_count": len(comp_nodes),
                "mate_count": len(mate_nodes),
                "gaps": gaps,
            }
            mf = out_path / "manifest.json"
            mf.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            written_files.append(str(mf))
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(out_path))
            for rel_path, p_graph in sorted(parts_map.items()):
                pf = out_path.parent / rel_path
                pf.parent.mkdir(parents=True, exist_ok=True)
                pf.write_text(json.dumps(p_graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_files.append(str(pf))
            if baseline is not None:
                name = out_path.name
                bf = out_path.with_name(
                    name[: -len(".ir.json")] + ".baseline.json"
                    if name.endswith(".ir.json")
                    else out_path.stem + ".baseline.json"
                )
                bf.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_files.append(str(bf))

    return success_result(
        "catia_export_ir",
        (
            f"Exported assembly CrossCAD-IR ({len(comp_nodes)} component(s), "
            f"{len(mate_nodes)} mate(s), {len(parts_map)} unique part(s), "
            f"schema={schema_version}, gaps={len(gaps)})."
        ),
        data={
            "document_type": "assembly",
            "ir": graph,
            "parts": parts_map,
            "baseline": baseline,
            "validation": {
                "ok": len(rep.errors) == 0,
                "schema_version": rep.schema_version,
                "profile_version": rep.profile_version,
                "errors": list(rep.errors),
                "gaps": list(rep.gaps),
                "warnings": list(rep.warnings),
            },
            "gaps": gaps,
            "warnings": warnings,
            "written_files": written_files,
            "format": out_format,
        },
        modified=False,
    )
