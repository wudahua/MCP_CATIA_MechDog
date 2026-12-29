# -*- coding: utf-8 -*-
"""Read-only L4 editable parameter & constraint inspector (``catia_inspect_editable_parameters``).

Enables cold-start AI agents (e.g., CrossCAD-IR Phase 3 ``P3-D`` second-edit
tasks after clearing session memory) to discover editable Part parameters,
formula relations, unbound offset-plane associativity risks, and nested
assembly constraints/poses without mutating the active document.
"""

from __future__ import annotations

import math
import re
from typing import Any

from catia_mcp.results import ArgumentRejected, PreconditionRejected, success_result
from catia_mcp.tools.assembly.helpers import position_components

_LENGTH_TOKENS = (
    "length",
    "radius",
    "diameter",
    "thickness",
    "offset",
    "spacing",
    "pitch",
    "depth",
    "height",
    "width",
    "distance",
    "长度",
    "半径",
    "直径",
    "厚度",
    "偏移",
    "间距",
    "深度",
    "高度",
    "宽度",
    "距离",
)
_ANGLE_TOKENS = ("angle", "角度", "斜角")
_COUNT_TOKENS = ("instancescount", "nb", "count", "数量", "个数", "实例", "目录数字")
_SYSTEM_SUFFIXES = (
    "activity",
    "激活",
    "hidden",
    "隐藏",
    "show",
    "material",
    "材料",
    "density",
    "密度",
)
_PAD_TOKENS = ("pad.", "pad\\", "凸台.", "凸台\\")
_PLANE_TOKENS = ("plane.", "plane\\", "平面.", "平面\\")
_FRAME_Z_TOKENS = ("frame.o\\", "frame.o/")
_OFFSET_TOKENS = ("offset", "偏移")


def _extract_feature_hint(name: str) -> str:
    """Extract the leading feature segment from a CATIA parameter path."""
    parts = [seg for seg in re.split(r"[\\/]", str(name or "")) if seg]
    if len(parts) >= 2:
        return parts[1]
    return parts[0] if parts else ""


def _last_segment(name: str) -> str:
    parts = [seg for seg in re.split(r"[\\/]", str(name or "")) if seg]
    return parts[-1] if parts else str(name or "")


def _is_system_param(name: str, value_kind: str, driven_by: list[str]) -> bool:
    if driven_by:
        return False
    if value_kind in {"length", "angle", "count", "real"}:
        return False
    tail = _last_segment(name).casefold()
    return value_kind in {"boolean", "string", "unknown"} or any(
        tok in tail for tok in _SYSTEM_SUFFIXES
    )


def classify_parameter_entry(
    name: str,
    value: Any,
    *,
    driven_by: list[str],
    raw_type_name: str = "",
) -> dict[str, Any]:
    """Classify one CATIA parameter entry into typed metadata (offline testable)."""
    type_cf = str(raw_type_name or "").casefold()
    tail_cf = _last_segment(name).casefold()
    is_bool = isinstance(value, bool) or "bool" in type_cf
    is_str = isinstance(value, str) or "strparam" in type_cf or type_cf == "string"
    is_int_val = isinstance(value, int) and not isinstance(value, bool)
    is_num = (isinstance(value, (int, float)) and not isinstance(value, bool))

    value_kind = "unknown"
    unit: str | None = None
    if is_bool:
        value_kind = "boolean"
    elif is_str:
        value_kind = "string"
    elif "intparam" in type_cf or any(tok in tail_cf for tok in _COUNT_TOKENS) and is_num:
        if "length" in type_cf:
            value_kind, unit = "length", "mm"
        elif "angle" in type_cf:
            value_kind, unit = "angle", "deg"
        else:
            value_kind, unit = "count", "count"
    elif "angle" in type_cf or (is_num and any(tok in tail_cf for tok in _ANGLE_TOKENS)):
        value_kind, unit = "angle", "deg"
    elif "length" in type_cf or (is_num and any(tok in tail_cf for tok in _LENGTH_TOKENS)):
        value_kind, unit = "length", "mm"
    elif "realparam" in type_cf or is_num:
        if is_int_val and any(tok in tail_cf for tok in _COUNT_TOKENS):
            value_kind, unit = "count", "count"
        else:
            value_kind, unit = "real", None

    coerced_value: Any = value
    if value_kind == "count" and isinstance(value, (int, float)) and not isinstance(value, bool):
        if abs(float(value) - round(float(value))) <= 1e-6:
            coerced_value = int(round(float(value)))
    elif isinstance(value, float):
        coerced_value = round(value, 9)

    editable = (len(driven_by) == 0) and (value_kind in {"length", "angle", "count", "real"})
    return {
        "name": str(name),
        "feature_hint": _extract_feature_hint(name),
        "value": coerced_value,
        "value_kind": value_kind,
        "unit": unit,
        "raw_type": str(raw_type_name or ""),
        "driven_by": list(driven_by),
        "editable": editable,
        "is_system": _is_system_param(name, value_kind, driven_by),
    }


def detect_associativity_risks(
    parameters: list[dict[str, Any]],
    relations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Flag unbound offset planes in parts that also carry Pad thickness lengths."""
    del relations  # driven_by on each parameter already captures relation outputs.
    has_pad_length = any(
        any(tok in str(p.get("name", "")).casefold() for tok in _PAD_TOKENS)
        and p.get("value_kind") == "length"
        for p in parameters
    )
    if not has_pad_length:
        return []

    risks: list[dict[str, Any]] = []
    for p in parameters:
        nm = str(p.get("name", ""))
        nm_cf = nm.casefold()
        tail_cf = _last_segment(nm).casefold()
        if p.get("driven_by"):
            continue
        pval = p.get("value")
        if isinstance(pval, (int, float)) and not isinstance(pval, bool) and abs(float(pval)) <= 1e-6:
            continue
        is_unbound_plane = any(tok in nm_cf for tok in _PLANE_TOKENS) and any(
            tok in tail_cf for tok in _OFFSET_TOKENS
        )
        is_unbound_frame_z = any(tok in nm_cf for tok in _FRAME_Z_TOKENS) and tail_cf == "z"
        if is_unbound_plane or is_unbound_frame_z:
            risks.append({
                "kind": "UNBOUND_OFFSET_PLANE",
                "parameter": nm,
                "feature_hint": p.get("feature_hint") or _extract_feature_hint(nm),
                "message": (
                    f"Offset plane/frame parameter '{nm}' is not driven by any formula while the "
                    "part also contains a Pad length; editing thickness may silently decouple "
                    "features referencing this plane."
                ),
            })
    return risks


def _matches_filter(text: str, pattern: str | None) -> bool:
    if not pattern:
        return True
    try:
        return re.search(pattern, text, re.IGNORECASE) is not None
    except re.error:
        return pattern.casefold() in text.casefold()


def _constraint_unit(type_code: int | None) -> str | None:
    if type_code == 6:
        return "deg"
    if type_code == 1:
        return "mm"
    return None


def _read_pose_brief(app: Any, comp: Any) -> tuple[list[float] | None, float | None]:
    try:
        pose = position_components(app, comp.Position)
        origin = [round(float(pose[9]), 6), round(float(pose[10]), 6), round(float(pose[11]), 6)]
        rot_z_deg = round(math.degrees(math.atan2(float(pose[1]), float(pose[0]))), 6)
        return origin, rot_z_deg
    except Exception:  # noqa: BLE001
        return None, None


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except Exception:  # noqa: BLE001
        return None


def _read_constraint_entry(cst: Any, scope_path: str) -> dict[str, Any]:
    name = str(getattr(cst, "Name", ""))
    type_code = _safe_int(getattr(cst, "Type", None))
    status_code = _safe_int(getattr(cst, "Status", None))
    status = "resolved" if status_code == 0 else (f"status_{status_code}" if status_code is not None else "unknown")
    try:
        active = not bool(cst.IsInactive())
    except Exception:  # noqa: BLE001
        active = True
    dimensional = False
    value: float | None = None
    unit: str | None = None
    try:
        dim = cst.Dimension
        val = float(dim.Value)
        dimensional = True
        value = round(val, 9)
        unit = _constraint_unit(type_code)
    except Exception:  # noqa: BLE001
        dimensional = False
        value = None
        unit = None

    return {
        "scope_path": scope_path,
        "name": name,
        "full_selector": f"{scope_path}::{name}" if scope_path else name,
        "type_code": type_code,
        "status": status,
        "active": active,
        "dimensional": dimensional,
        "value": value,
        "unit": unit,
        "editable": dimensional and active,
    }


def walk_assembly_tree_dict(
    app: Any,
    root_product: Any,
    *,
    filter_pattern: str | None = None,
    editable_only: bool = False,
) -> dict[str, Any]:
    """Recursively enumerate constraints, components, and subassemblies."""
    constraints_out: list[dict[str, Any]] = []
    components_out: list[dict[str, Any]] = []
    subassemblies_out: list[dict[str, Any]] = []
    visited_refs: set[str] = set()

    def _visit(product: Any, scope_path: str, visit_constraints: bool) -> None:
        if visit_constraints:
            try:
                cs = product.Connections("CATIAConstraints")
                c_count = int(cs.Count)
            except Exception:  # noqa: BLE001
                cs = None
                c_count = 0
            if cs is not None:
                for idx in range(1, c_count + 1):
                    entry = _read_constraint_entry(cs.Item(idx), scope_path)
                    if editable_only and not entry["editable"]:
                        continue
                    if not (
                        _matches_filter(entry["full_selector"], filter_pattern)
                        or _matches_filter(entry["name"], filter_pattern)
                    ):
                        continue
                    constraints_out.append(entry)

        try:
            prods = product.Products
            p_count = int(prods.Count)
        except Exception:  # noqa: BLE001
            return

        for idx in range(1, p_count + 1):
            child = prods.Item(idx)
            cname = str(getattr(child, "Name", ""))
            cpn = str(getattr(child, "PartNumber", ""))
            child_path = f"{scope_path}/{cname}" if scope_path else cname
            ref_prod = None
            is_subasm = False
            try:
                ref_prod = child.ReferenceProduct
                if int(ref_prod.Products.Count) > 0:
                    is_subasm = True
            except Exception:  # noqa: BLE001
                ref_prod = None
                is_subasm = False
            origin_mm, rot_z_deg = _read_pose_brief(app, child)
            components_out.append({
                "path": child_path,
                "name": cname,
                "part_number": cpn,
                "scope_path": scope_path,
                "is_subassembly": is_subasm,
                "origin_mm": origin_mm,
                "rotation_about_z_deg": rot_z_deg,
            })
            if is_subasm and ref_prod is not None:
                sub_key = cpn or cname
                subassemblies_out.append({
                    "scope_path": child_path,
                    "name": cname,
                    "part_number": cpn,
                })
                walk_inner_cs = sub_key not in visited_refs
                visited_refs.add(sub_key)
                _visit(ref_prod, child_path, walk_inner_cs)

    _visit(root_product, "", True)
    editable_count = sum(1 for c in constraints_out if c.get("editable"))
    return {
        "constraints": constraints_out,
        "components": components_out,
        "subassemblies": subassemblies_out,
        "total_count": len(constraints_out),
        "editable_count": editable_count,
    }


def _collect_relations_map(part: Any) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    relations_out: list[dict[str, Any]] = []
    driven_map: dict[str, list[str]] = {}
    try:
        rels = part.Relations
        count = int(rels.Count)
    except Exception:  # noqa: BLE001
        return relations_out, driven_map

    for idx in range(1, count + 1):
        try:
            rel = rels.Item(idx)
            rname = str(getattr(rel, "Name", f"Relation.{idx}"))
        except Exception:  # noqa: BLE001
            continue
        expr = ""
        try:
            expr = str(getattr(rel, "Value", "") or "")
        except Exception:  # noqa: BLE001
            expr = ""
        outputs: list[str] = []
        try:
            nb_out = int(getattr(rel, "NbOutParameters", 0) or 0)
        except Exception:  # noqa: BLE001
            nb_out = 0
        for slot in range(1, nb_out + 1):
            try:
                out_name = str(rel.GetOutParameter(slot).Name)
            except Exception:  # noqa: BLE001
                continue
            outputs.append(out_name)
            driven_map.setdefault(out_name, []).append(rname)
        relations_out.append({
            "name": rname,
            "expression": expr,
            "outputs": outputs,
        })
    return relations_out, driven_map


class MeasurementL4InspectMixin:
    """Mixin adding ``catia_inspect_editable_parameters`` to :class:`MeasurementTools`."""

    def _inspect_editable_parameters(self, args: dict[str, Any]) -> dict[str, Any]:
        scope_arg = str(args.get("scope") or "auto").strip().lower()
        if scope_arg not in ("auto", "part", "assembly"):
            raise ArgumentRejected(
                f"Unknown scope {scope_arg!r}; expected 'auto', 'part', or 'assembly'.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        filter_pattern = str(args["filter"]).strip() if args.get("filter") else None
        editable_only = bool(args.get("editable_only", False))
        include_system = bool(args.get("include_system", False))
        max_items = int(args.get("max_items", 200))
        if max_items < 1 or max_items > 1000:
            raise ArgumentRejected(
                f"max_items must be in 1..1000, got {max_items}.",
                code="BAD_ARGUMENT",
                stage="validate",
            )

        self.conn.ensure_connected()
        doc = self.conn.active_document
        doc_name = str(getattr(doc, "Name", "") or "")
        doc_type = str(getattr(doc, "Type", "") or "")
        is_product = doc_name.lower().endswith(".catproduct") or "product" in doc_type.casefold()
        effective_scope = ("assembly" if is_product else "part") if scope_arg == "auto" else scope_arg

        if effective_scope == "assembly":
            try:
                root_product = doc.Product
            except Exception as exc:  # noqa: BLE001
                raise PreconditionRejected(
                    f"Active document is not an assembly (.CATProduct): {exc}",
                    code="NOT_AN_ASSEMBLY",
                ) from exc
            tree = walk_assembly_tree_dict(
                self.conn.app,
                root_product,
                filter_pattern=filter_pattern,
                editable_only=editable_only,
            )
            truncated = len(tree["constraints"]) > max_items
            constraints_slice = tree["constraints"][:max_items]
            msg = (
                f"Inspected assembly '{doc_name}': {tree['editable_count']}/{tree['total_count']} "
                f"editable constraint(s), {len(tree['components'])} component(s), "
                f"{len(tree['subassemblies'])} subassembly instance(s)."
            )
            return success_result(
                "catia_inspect_editable_parameters",
                msg,
                data={
                    "scope": "assembly",
                    "document": doc_name,
                    "constraints": constraints_slice,
                    "components": tree["components"],
                    "subassemblies": tree["subassemblies"],
                    "total_count": tree["total_count"],
                    "editable_count": tree["editable_count"],
                    "truncated": truncated,
                },
                modified=False,
            )

        part = self.conn.get_active_part()
        relations, driven_map = _collect_relations_map(part)
        params = part.Parameters
        all_entries: list[dict[str, Any]] = []
        for idx in range(1, int(params.Count) + 1):
            p = params.Item(idx)
            pname = str(getattr(p, "Name", ""))
            if not _matches_filter(pname, filter_pattern):
                continue
            try:
                pval = p.Value
            except Exception:  # noqa: BLE001
                pval = None
            raw_type = type(p).__name__
            entry = classify_parameter_entry(
                pname,
                pval,
                driven_by=driven_map.get(pname, []),
                raw_type_name=raw_type,
            )
            all_entries.append(entry)

        risks = detect_associativity_risks(all_entries, relations)
        filtered: list[dict[str, Any]] = []
        for entry in all_entries:
            if not include_system and entry.get("is_system"):
                continue
            if editable_only and not entry.get("editable"):
                continue
            filtered.append(entry)

        total_count = len(filtered)
        editable_count = sum(1 for e in filtered if e.get("editable"))
        truncated = total_count > max_items
        msg = (
            f"Inspected part '{doc_name}': {editable_count}/{total_count} editable parameter(s), "
            f"{len(relations)} relation(s), {len(risks)} associativity risk(s)."
        )
        return success_result(
            "catia_inspect_editable_parameters",
            msg,
            data={
                "scope": "part",
                "document": doc_name,
                "parameters": filtered[:max_items],
                "relations": relations,
                "associativity_risks": risks,
                "total_count": total_count,
                "editable_count": editable_count,
                "truncated": truncated,
            },
            modified=False,
        )
