# -*- coding: utf-8 -*-
"""Assembly-level CrossCAD-IR Layer 1 exporter for CATIA V5 ``.CATProduct`` documents.

Strictly emits frozen CrossCAD-IR Profile 1.2.0 ``component`` and ``mate`` nodes:
  * Converts CATIA column-major ``Position.GetComponents`` (mm) into canonical
    ``row_major`` meters 13-tuples (``rotation_order="row_major"``).
  * Recursively exports nested ``.CATProduct`` sub-assemblies into deduplicated
    ``assemblies/<slug>.ir.json`` files with cycle protection.
  * Deduplicates unique child ``.CATPart`` documents and exports each via
    :func:`catia_mcp.crosscad.exporter._export_part_doc_to_graph`.
  * Emits all ``component`` nodes before any ``mate`` node.
  * Resolves ``CATIAConstraints`` datum planes (origin + GSD offset planes) and
    BRep face/axis ``DisplayName`` strings to emit geometric SI anchors (setting
    ``origin_anchor_verified=True`` whenever an anchor sits at exact ``[0,0,0]``).
  * Reports honest gaps for cycles, empty sub-assemblies, unsupported constraint
    codes, or unresolvable anchors.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from crosscad_ir import (
    validate as cx_validate,
    verify_export as cx_verify_export,
    verify_package as cx_verify_package,
)

from catia_mcp.assembly_refs import _enumerate_part_datum_planes, _enumerate_part_faces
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

_ALIGNED_MATE_TYPES = frozenset({"coincident", "distance", "angle", "tangent"})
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


def _match_datum_plane_by_display_name(
    planes: list[dict[str, Any]],
    brep: str,
) -> dict[str, Any] | None:
    """Find the origin or GSD datum plane matching a constraint element's DisplayName tail.

    Verified live B30 SP0 readbacks:
      * Origin plane: ``Part1/xy 平面`` (or ``xy 平面`` / ``xy plane``)
      * GSD offset plane: ``DatumPlanes/OffsetPlane15`` (or ``OffsetPlane15``)
    """
    if not brep or not planes:
        return None
    if "Brp:(" in brep:
        hits = [p for p in planes if p.get("name") and f"Brp:({p['name']})" in brep]
        return hits[0] if len(hits) == 1 else None
    norm = brep.strip()
    for p in planes:
        hb_path = str(p.get("hb_path") or "").strip()
        if hb_path and hb_path == norm:
            return p
    for p in planes:
        pname = str(p.get("name") or "").strip()
        if pname and pname == norm:
            return p
    tail = norm.split("/")[-1].strip()
    if tail:
        hits = [p for p in planes if str(p.get("name") or "").strip() == tail]
        if len(hits) == 1:
            return hits[0]
    return None


def _parse_display_name_path(display_name: str) -> tuple[list[str], str, bool]:
    """Parse ``<root>/<seg1>/.../<leaf>/!<tail>`` -> ``(rel_path_segs, brep, is_axis)``."""
    if "/!" not in display_name:
        return [], "", False
    prefix, tail = display_name.split("/!", 1)
    segs = [s.strip() for s in prefix.split("/") if s.strip()]
    rel_segs = segs[1:] if len(segs) >= 2 else segs
    is_axis = tail.startswith("Axis:(") and tail.endswith(")")
    brep = tail[6:-1] if is_axis else tail
    return rel_segs, brep, is_axis


def _parse_display_name(display_name: str) -> tuple[str | None, str, bool]:
    """Backward-compatible single-instance parser -> ``(leaf_inst_name, brep, is_axis)``."""
    rel_segs, brep, is_axis = _parse_display_name_path(display_name)
    return (rel_segs[-1] if rel_segs else None), brep, is_axis


def _resolve_ir_comp_path(
    owner_key: str,
    rel_segs: list[str],
    asm_children_meta: dict[str, dict[str, dict[str, Any]]],
) -> tuple[str | None, dict[str, Any] | None]:
    """Walk CATIA relative instance segments to ``(ir_comp_path, leaf_meta)``."""
    if not rel_segs:
        return None, None
    cur_key = owner_key
    ir_segs: list[str] = []
    leaf_entry: dict[str, Any] | None = None
    for idx, seg in enumerate(rel_segs):
        children = asm_children_meta.get(cur_key) or {}
        entry = children.get(seg)
        if entry is None:
            return None, None
        ir_segs.append(str(entry["comp_id"]))
        leaf_entry = entry
        if idx < len(rel_segs) - 1:
            if entry.get("kind") != "assembly":
                return None, None
            cur_key = str(entry["key"])
    return "/".join(ir_segs), leaf_entry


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


def _export_product_to_graph(
    app: Any,
    owner_prod: Any,
    *,
    owner_key: str,
    schema_version: str,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Recursively export a CATIA ``Product`` (root or sub-assembly) to a Layer 1 graph."""
    warnings: list[dict[str, Any]] = state["warnings"]
    gaps: list[dict[str, Any]] = state["gaps"]
    active_stack: set[str] = state["active_stack"]
    parts_by_key: dict[str, str] = state["parts_by_key"]
    parts_map: dict[str, dict[str, Any]] = state["parts_map"]
    used_part_slugs: set[str] = state["used_part_slugs"]
    assemblies_by_key: dict[str, str] = state["assemblies_by_key"]
    assemblies_map: dict[str, dict[str, Any]] = state["assemblies_map"]
    used_asm_slugs: set[str] = state["used_asm_slugs"]
    asm_children_meta: dict[str, dict[str, dict[str, Any]]] = state["asm_children_meta"]
    face_cache: dict[str, list[dict[str, Any]]] = state["face_cache"]
    plane_cache: dict[str, list[dict[str, Any]]] = state["plane_cache"]

    prods = owner_prod.Products
    count = int(prods.Count)
    if count <= 0:
        return {
            "graph": None,
            "comp_count": 0,
            "mate_count": 0,
        }

    used_comp_ids: set[str] = set()
    used_mate_ids: set[str] = set()
    comp_nodes: list[dict[str, Any]] = []
    children_meta: dict[str, dict[str, Any]] = {}
    asm_children_meta[owner_key] = children_meta

    poses = batch_positions(app, prods, count)
    active_stack.add(owner_key)
    try:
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
            doc_full = str(getattr(child_doc, "FullName", "") or "")
            is_subasm = child_doc_name.lower().endswith(".catproduct") or not hasattr(child_doc, "Part")

            if is_subasm:
                ref_name = str(getattr(ref_prod, "Name", "") or "")
                asm_key = (doc_full or child_doc_name or ref_name).lower()
                if asm_key in active_stack:
                    gaps.append({
                        "code": "SUBASSEMBLY_CYCLE_DETECTED",
                        "feature": inst_name,
                        "message": f"Cyclic sub-assembly reference detected for {child_doc_name!r}.",
                    })
                    continue
                if asm_key not in assemblies_by_key:
                    try:
                        sub_count = int(ref_prod.Products.Count)
                    except Exception:  # noqa: BLE001
                        sub_count = 0
                    if sub_count <= 0:
                        gaps.append({
                            "code": "EMPTY_SUBASSEMBLY",
                            "feature": inst_name,
                            "message": f"Nested sub-assembly {child_doc_name!r} contains no child components.",
                        })
                        continue
                    stem = Path(doc_full or child_doc_name).stem or ref_name
                    sub_slug = _slug_id(stem, "subasm", len(assemblies_by_key) + 1, used_asm_slugs)
                    sub_res = _export_product_to_graph(
                        app,
                        ref_prod,
                        owner_key=asm_key,
                        schema_version=schema_version,
                        state=state,
                    )
                    sub_graph = sub_res["graph"]
                    if sub_graph is None:
                        gaps.append({
                            "code": "EMPTY_SUBASSEMBLY",
                            "feature": inst_name,
                            "message": f"Nested sub-assembly {child_doc_name!r} yielded no exportable components.",
                        })
                        continue
                    sub_rep = cx_validate(sub_graph)
                    if sub_rep.errors:
                        gaps.append({
                            "code": "EXPORT_INVALID_IR",
                            "feature": child_doc_name,
                            "message": (
                                f"Sub-assembly {child_doc_name!r} failed validation: "
                                f"{sub_rep.errors[0].get('message')}"
                            ),
                        })
                        continue
                    assemblies_by_key[asm_key] = sub_slug
                    assemblies_map[f"assemblies/{sub_slug}.ir.json"] = sub_graph

                sub_slug = assemblies_by_key[asm_key]
                raw_pose = poses[i - 1] if (poses is not None and i - 1 < len(poses)) else None
                if raw_pose is None:
                    raw_pose = position_components(app, child.Position)
                tf13 = _catia_pose_to_row_major_m(raw_pose)
                comp_id = _slug_id(inst_name, "comp", i, used_comp_ids)
                comp_nodes.append({
                    "id": comp_id,
                    "type": "component",
                    "source": {"path": f"assemblies/{sub_slug}.ir.json"},
                    "transform": tf13,
                    "rotation_order": "row_major",
                })
                children_meta[inst_name] = {
                    "comp_id": comp_id,
                    "kind": "assembly",
                    "key": asm_key,
                    "doc": child_doc,
                }
                continue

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
            children_meta[inst_name] = {
                "comp_id": comp_id,
                "kind": "part",
                "key": part_key,
                "doc": child_doc,
            }
    finally:
        active_stack.discard(owner_key)

    if not comp_nodes:
        return {"graph": None, "comp_count": 0, "mate_count": 0}

    mate_nodes: list[dict[str, Any]] = []
    try:
        csts = owner_prod.Connections("CATIAConstraints")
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
            rel_segs, _, _ = _parse_display_name_path(disp)
            ir_comp_path, leaf_meta = _resolve_ir_comp_path(owner_key, rel_segs, asm_children_meta)
            if not ir_comp_path or leaf_meta is None:
                gaps.append({
                    "code": "CONSTRAINT_ANCHOR_UNRESOLVED",
                    "feature": cst_name,
                    "message": f"Lock target instance {rel_segs!r} was not exported.",
                })
                continue
            mid = _slug_id(cst_name, "mate_lock", k, used_mate_ids)
            mate_nodes.append({
                "id": mid,
                "type": "mate",
                "mate_type": "lock",
                "sides": [{"component": ir_comp_path, "kind": "component"}],
            })
            continue

        # Binary constraint
        parsed_sides: list[tuple[str, dict[str, Any], str, bool]] = []
        side_err: str | None = None
        for idx in (1, 2):
            try:
                disp = str(cst.GetConstraintElement(idx).DisplayName)
            except Exception as exc:  # noqa: BLE001
                side_err = f"Element {idx} DisplayName unreadable: {exc}"
                break
            rel_segs, brep, is_axis = _parse_display_name_path(disp)
            ir_comp_path, leaf_meta = _resolve_ir_comp_path(owner_key, rel_segs, asm_children_meta)
            if not ir_comp_path or leaf_meta is None:
                side_err = f"Element {idx} instance {rel_segs!r} not found in exported components."
                break
            if leaf_meta.get("kind") != "part":
                side_err = f"Element {idx} target {ir_comp_path!r} is a sub-assembly, not a leaf part."
                break
            parsed_sides.append((ir_comp_path, leaf_meta, brep, is_axis))
        if side_err is not None or len(parsed_sides) != 2:
            gaps.append({
                "code": "CONSTRAINT_ANCHOR_UNRESOLVED",
                "feature": cst_name,
                "message": side_err or "Could not parse both constraint elements.",
            })
            continue

        mate_type = "concentric" if (ctype == 2 and all(s[3] for s in parsed_sides)) else base_mate
        sides: list[dict[str, Any]] = []
        anchor_err: str | None = None
        for ir_comp_path, leaf_meta, brep, is_axis in parsed_sides:
            part_key = str(leaf_meta["key"])
            pdoc = leaf_meta["doc"]

            # 1) Try origin / GSD datum plane match first (when not an axis reference).
            matched_plane: dict[str, Any] | None = None
            if not is_axis and mate_type != "concentric":
                if part_key not in plane_cache:
                    try:
                        plane_cache[part_key] = _enumerate_part_datum_planes(app, pdoc)
                    except Exception:  # noqa: BLE001
                        plane_cache[part_key] = []
                matched_plane = _match_datum_plane_by_display_name(plane_cache[part_key], brep)

            if matched_plane is not None:
                near_m = _round_vec_m(matched_plane["origin_mm"])
                dir_v = [_clean_num(round(float(x), 9)) for x in matched_plane["normal"]]
                anchor: dict[str, Any] = {
                    "near": near_m,
                    "kind": "datum_plane",
                    "dir": dir_v,
                }
                if all(abs(v) <= 1e-12 for v in near_m):
                    anchor["origin_anchor_verified"] = True
                sides.append({
                    "component": ir_comp_path,
                    "kind": "datum_plane",
                    "anchor": anchor,
                })
                continue

            # 2) Fall back to BRep face / axis matching.
            if part_key not in face_cache:
                try:
                    face_cache[part_key] = _enumerate_part_faces(app, pdoc)
                except Exception as exc:  # noqa: BLE001
                    anchor_err = f"Face enumeration failed for {ir_comp_path!r}: {exc}"
                    break
            face = _match_face_by_display_name(face_cache[part_key], brep)
            if face is None:
                anchor_err = f"Could not resolve anchor on {ir_comp_path!r}: {brep[:80]!r}"
                break
            near_m = _round_vec_m(face["cog_mm"])
            anchor = {"near": near_m}
            kind_str = _GEOM_NAME_TO_KIND.get(int(face.get("geometry_name", -1)))
            if kind_str:
                anchor["kind"] = kind_str
            if kind_str == "cylinder" and face.get("radius_mm") is not None and float(face["radius_mm"]) > 0.0:
                anchor["radius"] = _round_m(mm_to_m(float(face["radius_mm"])))
            if all(abs(v) <= 1e-12 for v in near_m):
                anchor["origin_anchor_verified"] = True
            sides.append({
                "component": ir_comp_path,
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
                mnode["value"] = _round_m(mm_to_m(float(cst.Dimension.Value)))
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CONSTRAINT_DIM_UNREADABLE", "feature": cst_name, "message": str(exc)})
                continue
        elif mate_type == "angle":
            try:
                mnode["value"] = round(deg_to_rad(float(cst.Dimension.Value)), 9)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CONSTRAINT_DIM_UNREADABLE", "feature": cst_name, "message": str(exc)})
                continue
        mate_nodes.append(mnode)

    graph: dict[str, Any] = {
        "schema_version": schema_version,
        "document_type": "assembly",
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": comp_nodes + mate_nodes,
    }
    if schema_version == "crosscad-ir/1.4":
        graph["profile_version"] = "1.4.0"
    return {
        "graph": graph,
        "comp_count": len(comp_nodes),
        "mate_count": len(mate_nodes),
    }


def export_assembly_to_ir(
    conn: Any,
    tool_router: dict[str, Any] | None,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Export active ``.CATProduct`` (including nested sub-assemblies) to Layer 1 IR."""
    from catia_mcp.crosscad.exporter import (
        SUPPORTED_EXPORT_SCHEMA_VERSIONS,
        _SCHEMA_VERSION_RANK,
    )

    raw_sv = args.get("schema_version")
    schema_version = str(raw_sv or "crosscad-ir/1.2").strip()
    if schema_version not in SUPPORTED_EXPORT_SCHEMA_VERSIONS:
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
    if int(root.Products.Count) <= 0:
        raise CodedError(
            "Active CATProduct contains no child components to export.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )

    out_path = Path(str(output_path_arg)).expanduser().resolve() if output_path_arg else None
    raw_root_name = str(getattr(root, "Name", "") or "").strip()
    if not raw_root_name or re.fullmatch(r"product\d*", raw_root_name, re.I):
        raw_root_name = out_path.name if out_path is not None else "assembly"
    used_asm_slugs: set[str] = set()
    root_slug = _slug_id(raw_root_name, "assembly", 1, used_asm_slugs)

    root_full = str(getattr(doc, "FullName", "") or "")
    root_name = str(getattr(doc, "Name", "") or raw_root_name)
    root_key = (root_full or root_name).lower()

    state: dict[str, Any] = {
        "warnings": [],
        "gaps": [],
        "active_stack": set(),
        "parts_by_key": {},
        "parts_map": {},
        "used_part_slugs": set(),
        "assemblies_by_key": {root_key: root_slug},
        "assemblies_map": {},
        "used_asm_slugs": used_asm_slugs,
        "asm_children_meta": {},
        "face_cache": {},
        "plane_cache": {},
    }

    root_res = _export_product_to_graph(
        app,
        root,
        owner_key=root_key,
        schema_version=schema_version,
        state=state,
    )
    graph = root_res["graph"]
    if graph is None:
        raise CodedError(
            "No exportable child CATPart or CATProduct components found in active CATProduct.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )

    prof_arg = schema_version.split("/", 1)[-1] if schema_version.startswith("crosscad-ir/") else None
    export_verify = cx_verify_export(
        graph,
        profile=prof_arg,
        strict_intent=True,
        strict_fields=True,
    )
    if not export_verify["ok"]:
        raise CodedError(
            f"Exported assembly CrossCAD-IR failed verify_export ({export_verify['code']}): "
            f"{'; '.join(export_verify['errors'])}",
            code=str(export_verify["code"]),
            stage="validate",
            modified=False,
        )
    rep = cx_validate(graph)

    parts_map: dict[str, dict[str, Any]] = state["parts_map"]
    subasm_map: dict[str, dict[str, Any]] = state["assemblies_map"]
    warnings: list[dict[str, Any]] = state["warnings"]
    gaps: list[dict[str, Any]] = state["gaps"]

    # Promote assembly & manifest schema_version if any child part auto-bumped (e.g. 1.4 features)
    effective_schema_version = schema_version
    for p_graph in parts_map.values():
        pv = str(p_graph.get("schema_version") or "")
        if _SCHEMA_VERSION_RANK.get(pv, -1) > _SCHEMA_VERSION_RANK.get(effective_schema_version, -1):
            effective_schema_version = pv
    for a_graph in subasm_map.values():
        av = str(a_graph.get("schema_version") or "")
        if _SCHEMA_VERSION_RANK.get(av, -1) > _SCHEMA_VERSION_RANK.get(effective_schema_version, -1):
            effective_schema_version = av
    if effective_schema_version != schema_version:
        graph["schema_version"] = effective_schema_version
        if effective_schema_version == "crosscad-ir/1.4":
            graph["profile_version"] = "1.4.0"
        for a_graph in subasm_map.values():
            a_graph["schema_version"] = effective_schema_version
            if effective_schema_version == "crosscad-ir/1.4":
                a_graph["profile_version"] = "1.4.0"
        schema_version = effective_schema_version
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
    package_verify: dict[str, Any] | None = None
    dof_audit: dict[str, Any] | None = None

    if out_path is not None:
        if out_format == "package":
            out_path.mkdir(parents=True, exist_ok=True)
            entry_rel = f"assemblies/{root_slug}.ir.json"
            all_asm_graphs = {entry_rel: graph, **subasm_map}
            entry_sha = ""
            asm_entries: list[dict[str, str]] = []
            for rel_path, a_graph in sorted(all_asm_graphs.items()):
                af = out_path / rel_path
                af.parent.mkdir(parents=True, exist_ok=True)
                ab = (json.dumps(a_graph, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                af.write_bytes(ab)
                written_files.append(str(af))
                sha = _sha256_bytes(ab)
                if rel_path == entry_rel:
                    entry_sha = sha
                asm_entries.append({"path": rel_path, "sha256": sha})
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
            manifest: dict[str, Any] = {
                "package_version": "crosscad-package/1",
                "package_schema": "crosscad-package/1",
                "kind": "assembly",
                "schema_version": schema_version,
                "source_cad": "catia",
                "entry": entry_rel,
                "entry_sha256": entry_sha,
                "assemblies": asm_entries,
                "parts": part_entries,
                "subassembly_count": len(subasm_map),
                "component_count": root_res["comp_count"],
                "mate_count": root_res["mate_count"],
                "gaps": gaps,
            }
            if baseline is not None and b_sha is not None:
                manifest["baseline_file"] = "baseline.json"
                manifest["baseline_sha256"] = b_sha
            mf = out_path / "manifest.json"
            mf.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            written_files.append(str(mf))
            pkg_rep = cx_verify_package(
                out_path,
                strict_export=True,
                strict_intent=True,
                strict_fields=True,
                check_dof=True,
            )
            package_verify = pkg_rep.to_dict()
            dof_audit = pkg_rep.dof_audit
            if not pkg_rep.ok:
                first_err = pkg_rep.errors[0]["message"] if pkg_rep.errors else "unknown error"
                raise CodedError(
                    f"Exported assembly CrossCAD-IR package failed verify_package: {first_err}",
                    code="CROSSCAD_PACKAGE_INVALID",
                    stage="verify",
                    modified=False,
                    data={"package_verify": package_verify},
                )
        else:
            if out_path.exists() and out_path.is_dir():
                from catia_mcp.results import ArgumentRejected

                raise ArgumentRejected(
                    f"output_path {str(out_path)!r} is a directory; pass format='package' "
                    "to write a crosscad-package/1 bundle, or specify a .ir.json file path.",
                    code="BAD_ARGUMENT",
                    stage="validate",
                    modified=False,
                )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(out_path))
            pkg_root = out_path.parent.parent if out_path.parent.name.lower() == "assemblies" else out_path.parent
            for rel_path, a_graph in sorted(subasm_map.items()):
                af = pkg_root / rel_path
                af.parent.mkdir(parents=True, exist_ok=True)
                af.write_text(json.dumps(a_graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_files.append(str(af))
            for rel_path, p_graph in sorted(parts_map.items()):
                pf = pkg_root / rel_path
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
            f"Exported assembly CrossCAD-IR ({root_res['comp_count']} component(s), "
            f"{root_res['mate_count']} mate(s), {len(subasm_map)} sub-assembly(ies), "
            f"{len(parts_map)} unique part(s), schema={schema_version}, gaps={len(gaps)})."
        ),
        data={
            "document_type": "assembly",
            "ir": graph,
            "assemblies": subasm_map,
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
            "package_verify": package_verify,
            "dof_audit": dof_audit,
            "written_files": written_files,
            "format": out_format,
        },
        modified=False,
    )
