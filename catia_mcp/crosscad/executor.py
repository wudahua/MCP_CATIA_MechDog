# -*- coding: utf-8 -*-
"""Deterministic CrossCAD-IR executor for CATIA V5 (``catia_execute_ir``, CA-04).

Compiles offline via :func:`catia_mcp.crosscad.compiler.compile_ir_to_plan`,
rejects any invalid/GAP graph with ``native_called=False``, snapshots S0/S1
around execution for hard rollback verification (Appendix L P1-4), and
supports ``verify_mode='final_reload'`` (save -> close -> reopen -> measure)
plus ``crosscad_ir.baseline.compare(...)``.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from catia_mcp.crosscad.baseline import catia_inertia_to_baseline, compare_baselines
from catia_mcp.crosscad.compiler import compile_ir_to_plan
from catia_mcp.crosscad.guards import diff_model_snapshots
from catia_mcp.crosscad.open_sheet import (
    build_open_sheet_baseline,
    build_open_sheet_metrics,
    count_solid_features,
    measure_hybrid_shape_tight_bbox_mm,
    measure_hybrid_shape_topology_stl,
)
from catia_mcp.crosscad.units import _cross, _dot, _norm
from catia_mcp.results import CodedError, success_result

MAX_IR_FILE_BYTES = 16 * 1024 * 1024  # 16 MiB


def _capture_model_snapshot(part: Any) -> dict[str, Any]:
    """Capture S0/S1 structural snapshot (never relies on unstable COM sketch IDs)."""
    bodies: list[str] = []
    try:
        for i in range(1, int(part.Bodies.Count) + 1):
            bodies.append(str(part.Bodies.Item(i).Name))
    except Exception:  # noqa: BLE001
        pass

    shapes_count = 0
    shape_types: list[str] = []
    try:
        shapes = part.MainBody.Shapes
        shapes_count = int(shapes.Count)
        for i in range(1, shapes_count + 1):
            sh = shapes.Item(i)
            shape_types.append(str(getattr(sh, "Name", "")).split(".", 1)[0])
    except Exception:  # noqa: BLE001
        pass

    hybrid_bodies: dict[str, int] = {}
    try:
        hbs = part.HybridBodies
        for i in range(1, int(hbs.Count) + 1):
            hb = hbs.Item(i)
            nm = str(getattr(hb, "Name", f"hb_{i}"))
            cnt = int(hb.HybridShapes.Count) if hasattr(hb, "HybridShapes") else 0
            hybrid_bodies[nm] = cnt
    except Exception:  # noqa: BLE001
        pass

    in_work = ""
    try:
        in_work = str(part.InWorkObject.Name)
    except Exception:  # noqa: BLE001
        pass

    return {
        "bodies": bodies,
        "shapes_count": shapes_count,
        "shape_types": shape_types,
        "hybrid_bodies": hybrid_bodies,
        "in_work_object": in_work,
    }


def _load_ir_payload(
    args: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Load IR graph and optional baseline with strict ``ir``/``ir_file`` mutual exclusion."""
    has_ir = args.get("ir") is not None
    has_file = args.get("ir_file") is not None
    if has_ir == has_file:
        raise CodedError(
            "Provide exactly one of 'ir' or 'ir_file' (never both or neither).",
            code="IR_INVALID_INPUT",
            stage="validate",
            modified=False,
        )

    baseline = args.get("baseline") if isinstance(args.get("baseline"), dict) else None
    if args.get("baseline_file"):
        bp = Path(str(args["baseline_file"]))
        if bp.is_file():
            baseline = json.loads(bp.read_text(encoding="utf-8-sig"))

    if has_ir:
        raw = args["ir"]
        if not isinstance(raw, dict):
            raise CodedError(
                "'ir' must be a JSON object.",
                code="IR_INVALID_INPUT",
                stage="validate",
                modified=False,
            )
        graph = raw.get("graph", raw) if "nodes" not in raw and isinstance(raw.get("graph"), dict) else raw
        return graph, baseline

    fpath = Path(str(args["ir_file"]))
    if not fpath.is_file():
        raise CodedError(
            f"IR file not found: {fpath}",
            code="IR_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    if fpath.stat().st_size > MAX_IR_FILE_BYTES:
        raise CodedError(
            f"IR file exceeds 16 MiB limit: {fpath.stat().st_size} bytes.",
            code="IR_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    raw = json.loads(fpath.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise CodedError(
            f"IR file did not contain a JSON object: {fpath}",
            code="IR_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    # Support .analysis.json wrapper or bare IR graph
    if "nodes" not in raw and isinstance(raw.get("graph"), dict):
        graph = raw["graph"]
    elif "nodes" not in raw and isinstance(raw.get("ir"), dict):
        graph = raw["ir"]
    else:
        graph = raw

    if baseline is None:
        if isinstance(raw.get("baseline"), dict):
            baseline = raw["baseline"]
        else:
            stem = fpath.name
            if stem.endswith(".ir.json"):
                cand = fpath.with_name(stem[: -len(".ir.json")] + ".baseline.json")
            else:
                cand = fpath.with_suffix(".baseline.json")
            if cand.is_file():
                baseline = json.loads(cand.read_text(encoding="utf-8-sig"))
    return graph, baseline


def _invoke_tool(tool_router: dict[str, Any], name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    module = tool_router.get(name)
    if module is None:
        raise CodedError(f"Tool '{name}' is not registered in this profile.", code="TOOL_NOT_FOUND", stage="execute")
    res = module.execute(name, arguments)
    if isinstance(res, dict):
        return res
    if isinstance(res, str):
        try:
            parsed = json.loads(res)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "message": str(res), "data": {}}


def _compute_surface_offset_signed_shift_m(
    app: Any,
    part: Any,
    spa: Any,
    off_cog_mm: list[float] | tuple[float, ...],
    graph: dict[str, Any] | None,
) -> float | None:
    """Measure signed offset displacement (m) along source surface/sketch normal."""
    from catia_mcp.tools.measurement import read_measurable_array

    if not isinstance(graph, dict):
        return None
    nodes = [n for n in (graph.get("nodes") or []) if isinstance(n, dict)]
    off_nodes = [n for n in nodes if n.get("type") == "surface_offset"]
    if not off_nodes:
        return None
    off_node = off_nodes[-1]
    src_id = str(off_node.get("surface") or "").strip()
    if not src_id:
        return None

    node_by_id = {str(n.get("id") or ""): n for n in nodes if n.get("id")}
    src_node = node_by_id.get(src_id)
    src_normal: list[float] | None = None
    if isinstance(src_node, dict) and src_node.get("sketch"):
        sk_node = node_by_id.get(str(src_node["sketch"]))
        frame = (sk_node or {}).get("frame")
        if isinstance(frame, dict) and frame.get("xdir") and frame.get("ydir"):
            src_normal = _norm(_cross(frame["xdir"], frame["ydir"]))

    try:
        src_hs = part.FindObjectByName(src_id)
        if src_hs is None:
            return None
        sm = spa.GetMeasurable(part.CreateReferenceFromObject(src_hs))
        src_cog_mm = read_measurable_array(app, sm, "GetCOG", 3)
        if src_normal is None:
            pinfo = read_measurable_array(app, sm, "GetPlane", 9)
            if len(pinfo) >= 9:
                src_normal = _norm(_cross(pinfo[3:6], pinfo[6:9]))
    except Exception:  # noqa: BLE001
        return None

    if src_normal is None:
        return None
    disp_m = [(float(off_cog_mm[i]) - float(src_cog_mm[i])) * 1e-3 for i in range(3)]
    return float(_dot(disp_m, src_normal))


def _measure_last_hybrid_surface(
    conn: Any,
    part: Any,
    node_features: dict[str, str],
    *,
    graph: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Measure surface area & COG of the latest valid surface HybridShape (Area > 0)."""
    from catia_mcp.tools.measurement import read_measurable_array

    try:
        doc = part.Parent
        try:
            spa = doc.GetWorkbench("SPAWorkbench")
        except AttributeError:
            spa = conn.app.GetWorkbench("SPAWorkbench")
    except Exception:  # noqa: BLE001
        return None

    candidates: list[Any] = []
    # Prefer node_features in reverse creation order, then all HybridBodies shapes.
    for feat_name in reversed(list(node_features.values())):
        try:
            cand = part.FindObjectByName(feat_name)
            if cand is not None:
                candidates.append(cand)
        except Exception:  # noqa: BLE001
            continue
    try:
        hbs = part.HybridBodies
        for i in range(int(hbs.Count), 0, -1):
            hb = hbs.Item(i)
            if hasattr(hb, "HybridShapes"):
                hs_col = hb.HybridShapes
                for j in range(int(hs_col.Count), 0, -1):
                    candidates.append(hs_col.Item(j))
    except Exception:  # noqa: BLE001
        pass

    for hs in candidates:
        try:
            m = spa.GetMeasurable(part.CreateReferenceFromObject(hs))
            area_m2 = float(m.Area)
            if area_m2 <= 1e-12:
                continue
            cog_mm = read_measurable_array(conn.app, m, "GetCOG", 3)
            try:
                tight_bbox_mm = measure_hybrid_shape_tight_bbox_mm(
                    part, spa, hs, cog_mm=cog_mm
                )
            except Exception:  # noqa: BLE001
                tight_bbox_mm = None
            normal_dir: list[float] | None = None
            try:
                pinfo = read_measurable_array(conn.app, m, "GetPlane", 9)
                if len(pinfo) >= 9:
                    normal_dir = _norm(_cross(pinfo[3:6], pinfo[6:9]))
            except Exception:  # noqa: BLE001
                normal_dir = None
            solid_count = count_solid_features(part)
            try:
                topo = measure_hybrid_shape_topology_stl(doc, part, hs)
            except Exception:  # noqa: BLE001
                topo = None
            signed_shift_m = _compute_surface_offset_signed_shift_m(
                conn.app, part, spa, cog_mm, graph
            )
            return {
                "name": str(getattr(hs, "Name", "")),
                "tight_bbox_mm": tight_bbox_mm,
                "solid_count": solid_count,
                "topology": topo,
                "baseline": build_open_sheet_baseline(
                    area_m2,
                    cog_mm,
                    tight_bbox_mm=tight_bbox_mm,
                    solid_count=solid_count,
                    normal_dir=normal_dir,
                    boundary_loops=(topo or {}).get("boundary_loops"),
                    connected_components=(topo or {}).get("connected_components"),
                    signed_shift_m=signed_shift_m,
                ),
            }
        except Exception:  # noqa: BLE001
            continue
    return None


def _vb_get_show_state(app: Any, doc: Any, obj: Any) -> int | None:
    """Read CATIA VisProperties show state (0=Shown, 1=Hidden) via VBScript."""
    vb = (
        "Public Function cx_get_show(doc, o)\n"
        "    Dim s\n"
        "    doc.Selection.Clear\n"
        "    doc.Selection.Add o\n"
        "    doc.Selection.VisProperties.GetShow s\n"
        "    doc.Selection.Clear\n"
        "    cx_get_show = s\n"
        "End Function\n"
    )
    try:
        val = app.SystemService.Evaluate(vb, 0, "cx_get_show", [doc, obj])
        return int(val)
    except Exception:  # noqa: BLE001
        return None


def _measure_tight_bbox_mm(tool_router: dict[str, Any], part: Any = None) -> dict[str, Any] | None:
    if "catia_get_extreme_point" not in tool_router:
        return None

    hidden_restore: list[tuple[Any, int]] = []
    main_body_restore: tuple[Any, int] | None = None
    sel = None
    if part is not None:
        try:
            doc = part.Parent
            app = getattr(doc, "Application", None)
            sel = doc.Selection
            hbs = part.HybridBodies
            hb_count = int(hbs.Count)
            if hb_count > 0:
                for i in range(1, hb_count + 1):
                    hb = hbs.Item(i)
                    prev = _vb_get_show_state(app, doc, hb) if app is not None else 0
                    hidden_restore.append((hb, 0 if prev is None else prev))
                sel.Clear()
                for hb, _ in hidden_restore:
                    sel.Add(hb)
                sel.VisProperties.SetShow(1)  # catVisPropertyNoShowAttr
                sel.Clear()
                mb = part.MainBody
                mb_prev = _vb_get_show_state(app, doc, mb) if app is not None else 0
                if mb_prev == 1:
                    main_body_restore = (mb, 1)
                sel.Add(mb)
                sel.VisProperties.SetShow(0)  # catVisPropertyShowAttr
                sel.Clear()
        except Exception:  # noqa: BLE001
            hidden_restore = []
            main_body_restore = None

    try:
        r = _invoke_tool(
            tool_router,
            "catia_get_extreme_point",
            {"axis": "all", "tolerance_mm": 0.001},
        )
        if not r.get("ok", True):
            return None
        data = r.get("data") or {}
        box = data.get("box")
        if (
            isinstance(box, dict)
            and isinstance(box.get("min"), dict)
            and isinstance(box.get("max"), dict)
        ):
            mn = box["min"]
            mx = box["max"]
            out_min = {"x": float(mn["x"]), "y": float(mn["y"]), "z": float(mn["z"])}
            out_max = {"x": float(mx["x"]), "y": float(mx["y"]), "z": float(mx["z"])}
            # On multi-feature solids, CATIA's tip_feature reference can measure only
            # the last feature (e.g. F5 back_boss) instead of the whole body. Since a
            # solid always contains its own STL mesh, take the outer hull when mesh
            # bounds exist (exact on curved solids covered by tip_feature AND exact on
            # planar multi-feature bosses where tip_feature under-reports).
            mchk = data.get("cross_checked_against_mesh") or {}
            m_low = mchk.get("mesh_min")
            m_high = mchk.get("mesh_max")
            if (
                isinstance(m_low, (list, tuple))
                and len(m_low) == 3
                and isinstance(m_high, (list, tuple))
                and len(m_high) == 3
            ):
                for i, ax in enumerate("xyz"):
                    out_min[ax] = min(out_min[ax], float(m_low[i]))
                    out_max[ax] = max(out_max[ax], float(m_high[i]))
            return {"min": out_min, "max": out_max}
    except Exception:  # noqa: BLE001
        pass
    finally:
        if sel is not None and (hidden_restore or main_body_restore is not None):
            try:
                for obj, prev_state in hidden_restore:
                    sel.Clear()
                    sel.Add(obj)
                    sel.VisProperties.SetShow(prev_state)
                if main_body_restore is not None:
                    sel.Clear()
                    sel.Add(main_body_restore[0])
                    sel.VisProperties.SetShow(main_body_restore[1])
                sel.Clear()
            except Exception:  # noqa: BLE001
                pass
    if "catia_get_bounding_box" in tool_router:
        try:
            bb = _invoke_tool(tool_router, "catia_get_bounding_box", {})
            if bb.get("ok", True):
                bdata = bb.get("data") or {}
                mn = bdata.get("min")
                mx = bdata.get("max")
                if (
                    isinstance(mn, dict)
                    and isinstance(mx, dict)
                    and all(ax in mn and ax in mx for ax in "xyz")
                ):
                    return {
                        "min": {ax: float(mn[ax]) for ax in "xyz"},
                        "max": {ax: float(mx[ax]) for ax in "xyz"},
                        "conservative": True,
                    }
        except Exception:  # noqa: BLE001
            return None
    return None


def _rollback_features(part: Any, created_names: list[str]) -> None:
    """Best-effort reverse deletion of created Part Design features."""
    doc = part.Parent
    sel = doc.Selection
    for feat_name in reversed(created_names):
        try:
            feat = part.FindObjectByName(feat_name)
            sel.Clear()
            sel.Add(feat)
            sel.Delete()
        except Exception:  # noqa: BLE001
            continue
    try:
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass
    try:
        part.Update()
    except Exception:  # noqa: BLE001
        pass


def _resolve_nested_comp_path(
    raw: str,
    step_outputs: dict[str, dict[str, Any]],
    comp_step_to_node: dict[str, str],
    comp_sub_maps: dict[str, dict[str, Any]],
) -> str:
    """Resolve ``$sub_1_add.data.component/block_1`` -> ``SUB.1/BLOCK.1`` recursively."""
    if not raw.startswith("$"):
        return raw
    if "/" not in raw:
        return str(_resolve_step_refs(raw, step_outputs))
    head, rest = raw.split("/", 1)
    resolved_head = str(_resolve_step_refs(head, step_outputs))
    sid = head[1:].split(".", 1)[0]
    comp_nid = comp_step_to_node.get(sid)
    cur_meta = comp_sub_maps.get(comp_nid or "") or {}
    out_segs = [resolved_head]
    for seg in [s for s in rest.split("/") if s]:
        nf_map = cur_meta.get("node_features") or {}
        out_segs.append(str(nf_map.get(seg, seg)))
        cur_meta = (cur_meta.get("sub_node_maps") or {}).get(seg) or {}
    return "/".join(out_segs)


def _resolve_step_refs(
    obj: Any,
    step_outputs: dict[str, dict[str, Any]],
    comp_step_to_node: dict[str, str] | None = None,
    comp_sub_maps: dict[str, dict[str, Any]] | None = None,
) -> Any:
    """Resolve simple ``$step_id.data.field`` and nested ``$sub_add.data.component/child`` refs."""
    if isinstance(obj, str) and obj.startswith("$") and "." in obj:
        if "/" in obj and comp_step_to_node is not None and comp_sub_maps is not None:
            return _resolve_nested_comp_path(obj, step_outputs, comp_step_to_node, comp_sub_maps)
        parts = obj[1:].split(".")
        sid = parts[0]
        cur: Any = step_outputs.get(sid)
        for key in parts[1:]:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return obj
        return cur
    if isinstance(obj, dict):
        return {k: _resolve_step_refs(v, step_outputs, comp_step_to_node, comp_sub_maps) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_step_refs(v, step_outputs, comp_step_to_node, comp_sub_maps) for v in obj]
    return obj


def _rollback_constraints(product: Any, count_before: int) -> int:
    """Remove constraints added beyond ``count_before`` and re-update the product."""
    removed = 0
    try:
        csts = product.Connections("CATIAConstraints")
        while int(csts.Count) > count_before:
            csts.Remove(int(csts.Count))
            removed += 1
        product.Update()
    except Exception:  # noqa: BLE001
        pass
    return removed


def _resolve_node_refs(obj: Any, node_features: dict[str, str]) -> Any:
    """Resolve ``$node.<nid>`` references in part plans (dicts and lists); drop unresolved."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, str) and v.startswith("$node."):
                nid = v[len("$node."):]
                resolved = node_features.get(nid)
                if resolved is not None:
                    out[k] = resolved
            else:
                out[k] = _resolve_node_refs(v, node_features)
        return out
    if isinstance(obj, list):
        out_list: list[Any] = []
        for v in obj:
            if isinstance(v, str) and v.startswith("$node."):
                nid = v[len("$node."):]
                resolved = node_features.get(nid)
                if resolved is not None:
                    out_list.append(resolved)
            else:
                out_list.append(_resolve_node_refs(v, node_features))
        return out_list
    return obj


def _prepare_ascii_save_target(
    raw_target: Path,
    *,
    fallback_stem: str,
    warnings: list[dict[str, Any]],
) -> tuple[Path, Path | None]:
    """Return ``(ascii_save_path, copy_dest_path_if_non_ascii)`` for CATIA-6."""
    if raw_target.name.isascii():
        return raw_target, None
    stage_dir = Path(tempfile.mkdtemp(prefix="catia_ascii_stage_"))
    safe_stem = "".join(ch if ch.isascii() and (ch.isalnum() or ch == "_") else "_" for ch in fallback_stem).strip("_") or "crosscad_model"
    staged = stage_dir / f"{safe_stem}{raw_target.suffix}"
    warnings.append({
        "code": "NON_ASCII_SAVE_PATH_FALLBACK",
        "message": (
            f"Save target basename '{raw_target.name}' is non-ASCII; staging via ASCII "
            f"path '{staged}' for CATIA SaveAs compatibility."
        ),
    })
    return staged, raw_target


def _close_product_then_parts(app: Any, target_part_paths: set[str] | None = None, product_doc: Any = None) -> None:
    """Close ``.CATProduct`` BEFORE child ``.CATPart`` documents to avoid COM hangs.

    Handles cascading child closes when closing a parent ``.CATProduct`` shrinks
    ``app.Documents.Count`` dynamically.
    """
    if product_doc is not None:
        try:
            product_doc.Close()
        except Exception:  # noqa: BLE001
            pass
    if app is None:
        return
    tried_prods: set[str] = set()
    for _ in range(64):
        try:
            count = int(app.Documents.Count)
        except Exception:  # noqa: BLE001
            return
        if count <= 0:
            return
        closed_one = False
        for idx in range(1, count + 1):
            try:
                d = app.Documents.Item(idx)
                dname = str(getattr(d, "Name", ""))
                if not dname.lower().endswith(".catproduct"):
                    continue
                dkey = (str(getattr(d, "FullName", "") or "") or dname).lower()
                if dkey in tried_prods:
                    continue
                tried_prods.add(dkey)
                d.Close()
                after = int(app.Documents.Count)
                if after < count:
                    closed_one = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not closed_one:
            break
    if target_part_paths is None:
        return
    norm_targets = {str(Path(p).resolve()).lower() for p in target_part_paths}
    for _ in range(128):
        try:
            count = int(app.Documents.Count)
        except Exception:  # noqa: BLE001
            return
        if count <= 0:
            return
        closed_one = False
        for idx in range(count, 0, -1):
            try:
                d = app.Documents.Item(idx)
                full = str(getattr(d, "FullName", "") or "")
                if full and str(Path(full).resolve()).lower() in norm_targets:
                    d.Close()
                    closed_one = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not closed_one:
            break


def _resolve_child_ir_path(raw_path: str, base_dir: Path | None) -> Path:
    p = Path(raw_path)
    if p.is_absolute():
        return p.resolve()
    if base_dir is not None:
        direct = (base_dir / p).resolve()
        if not direct.is_file() and base_dir.name.lower() == "assemblies":
            pkg_root_cand = (base_dir.parent / p).resolve()
            if pkg_root_cand.is_file():
                return pkg_root_cand
        return direct
    return p.resolve()


def _is_assembly_json_file(path: Path) -> bool:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(raw, dict):
        return False
    if str(raw.get("document_type") or "").strip().lower() == "assembly":
        return True
    return any(
        isinstance(n, dict) and n.get("type") in ("component", "mate")
        for n in (raw.get("nodes") or [])
    )


def _execute_assembly_ir(
    conn: Any,
    tool_router: dict[str, Any],
    plan: Any,
    *,
    create_part: bool,
    keep_open: bool,
    save_path_arg: Any,
    model_name: Any,
    verify_mode: str = "final_reload",
    base_dir: Path | None = None,
    baseline: dict[str, Any] | None = None,
    baseline_tier: str = "core_strict",
    _shared_parts_dir: Path | None = None,
    _child_cache: dict[str, dict[str, Any]] | None = None,
    _is_nested_call: bool = False,
) -> dict[str, Any]:
    """Execute an assembly CrossCAD-IR graph with recursive pure-IR child build & 5-stage mates."""
    conn.ensure_connected()
    app = getattr(conn, "app", None)
    doc = None
    product = None
    step_outputs: dict[str, dict[str, Any]] = {}
    node_features: dict[str, str] = {}
    comp_step_to_node: dict[str, str] = {}
    comp_sub_maps: dict[str, dict[str, Any]] = {}
    built_child_parts: dict[str, str] = {}
    child_cache: dict[str, dict[str, Any]] = _child_cache if _child_cache is not None else {}
    tmp_parts_dir: Path | None = _shared_parts_dir
    owns_tmp_parts_dir = False
    tmp_asm_dir: Path | None = None
    executed_steps = 0
    stage_results: list[dict[str, Any]] = []
    current_stage: int | None = None
    stage_csts_before = 0
    rolled_back = 0

    try:
        non_mate_steps = [dict(s) for s in plan.steps if s["tool"] != "catia_add_assembly_constraint"]
        mate_steps = [s for s in plan.steps if s["tool"] == "catia_add_assembly_constraint"]

        # 2A: Pre-build any .ir.json child component references (parts or nested sub-assemblies).
        rewritten_non_mate: list[dict[str, Any]] = []
        for step in non_mate_steps:
            args_copy = dict(step["args"])
            if step["tool"] == "catia_add_component":
                comp_step_to_node[step["id"]] = step["node_id"]
                raw_fp = str(args_copy.get("file_path") or "")
                if raw_fp.lower().endswith(".json"):
                    child_ir_path = _resolve_child_ir_path(raw_fp, base_dir)
                    if not child_ir_path.is_file():
                        raise CodedError(
                            f"Assembly child IR file not found: {child_ir_path}",
                            code="CHILD_PART_NOT_FOUND",
                            stage="validate",
                            modified=False,
                        )
                    key = str(child_ir_path).lower()
                    if key not in child_cache:
                        if tmp_parts_dir is None:
                            tmp_parts_dir = Path(tempfile.mkdtemp(prefix="crosscad_asm_parts_"))
                            owns_tmp_parts_dir = True
                        stem = child_ir_path.name
                        if stem.lower().endswith(".ir.json"):
                            stem = stem[: -len(".ir.json")]
                        else:
                            stem = child_ir_path.stem
                        safe_stem = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in stem).strip("_") or "PART"
                        is_child_asm = _is_assembly_json_file(child_ir_path)
                        ext = ".CATProduct" if is_child_asm else ".CATPart"
                        child_catfile = tmp_parts_dir / f"{safe_stem.upper()}{ext}"
                        child_args: dict[str, Any] = {
                            "ir_file": str(child_ir_path),
                            "save_path": str(child_catfile),
                            "verify_mode": "memory",
                            "keep_open": False,
                            "model_name": safe_stem.upper(),
                        }
                        if is_child_asm:
                            child_args["base_dir"] = str(child_ir_path.parent)
                            child_res = execute_ir(
                                conn,
                                tool_router,
                                child_args,
                                _shared_parts_dir=tmp_parts_dir,
                                _child_cache=child_cache,
                                _is_nested_call=True,
                            )
                        else:
                            child_res = execute_ir(conn, tool_router, child_args)
                        if not child_res.get("ok"):
                            raise CodedError(
                                f"Failed to build child {'sub-assembly' if is_child_asm else 'part'} "
                                f"from '{child_ir_path}': {child_res.get('message')}",
                                code="CHILD_PART_BUILD_FAILED",
                                stage="execute",
                                modified=True,
                            )
                        cdata = child_res.get("data") or {}
                        child_cache[key] = {
                            "file_path": str(child_catfile),
                            "is_assembly": is_child_asm,
                            "node_features": dict(cdata.get("node_features") or {}),
                            "sub_node_maps": dict(cdata.get("comp_sub_maps") or {}),
                        }
                        built_child_parts[raw_fp] = str(child_catfile)
                    cached = child_cache[key]
                    if cached.get("is_assembly"):
                        comp_sub_maps[step["node_id"]] = cached
                    args_copy["file_path"] = str(cached["file_path"])
            rewritten_non_mate.append({**step, "args": args_copy})

        if create_part:
            _invoke_tool(tool_router, "catia_new_product", {})
        doc = conn.active_document
        product = doc.Product

        for step in rewritten_non_mate:
            resolved_args = _resolve_step_refs(
                dict(step["args"]), step_outputs, comp_step_to_node, comp_sub_maps
            )
            res = _invoke_tool(tool_router, step["tool"], resolved_args)
            if not res.get("ok", True):
                raise CodedError(
                    str(res.get("message") or f"Step '{step['id']}' failed"),
                    code=str(res.get("code") or "EXECUTION_ERROR"),
                    stage="execute",
                    modified=True,
                )
            step_outputs[step["id"]] = res
            executed_steps += 1
            data = res.get("data") or {}
            cname = data.get("component") or data.get("instance_name")
            if cname:
                node_features[step["node_id"]] = str(cname)

        for stage in (0, 1, 2, 3, 4):
            batch = [s for s in mate_steps if int(s.get("mate_stage", 4)) == stage]
            if not batch:
                continue
            current_stage = stage
            try:
                stage_csts_before = int(product.Connections("CATIAConstraints").Count)
            except Exception:  # noqa: BLE001
                stage_csts_before = 0
            applied_in_stage = 0
            for step in batch:
                resolved_args = _resolve_step_refs(
                    dict(step["args"]), step_outputs, comp_step_to_node, comp_sub_maps
                )
                res = _invoke_tool(tool_router, step["tool"], resolved_args)
                if not res.get("ok", True):
                    raise CodedError(
                        str(res.get("message") or f"Mate '{step['id']}' failed in stage {stage}"),
                        code=str(res.get("code") or "MATE_STAGE_FAILED"),
                        stage="execute",
                        modified=True,
                    )
                status = (res.get("data") or {}).get("status")
                if status is not None and int(status) != 0:
                    raise CodedError(
                        f"Mate '{step['id']}' solved with non-zero Status={status} in stage {stage}.",
                        code="MATE_STATUS_NONZERO",
                        stage="execute",
                        modified=True,
                    )
                step_outputs[step["id"]] = res
                executed_steps += 1
                applied_in_stage += 1
                cname = (res.get("data") or {}).get("name") or step["id"]
                if step["node_id"] not in node_features:
                    node_features[step["node_id"]] = str(cname)
                elif step["id"] != step["node_id"]:
                    node_features[step["id"]] = str(cname)
            stage_results.append({"stage": stage, "applied": applied_in_stage, "status": "ok"})
            current_stage = None

        saved_path: str | None = None
        copy_dest_path: Path | None = None
        asm_warnings: list[dict[str, Any]] = list(plan.warnings)
        reloaded = False
        if verify_mode == "final_reload":
            if save_path_arg:
                raw_target = Path(str(save_path_arg)).expanduser().resolve()
                raw_target.parent.mkdir(parents=True, exist_ok=True)
                target, copy_dest_path = _prepare_ascii_save_target(
                    raw_target,
                    fallback_stem=str(model_name or "crosscad_asm"),
                    warnings=asm_warnings,
                )
                saved_path = str(target)
            else:
                tmp_asm_dir = Path(tempfile.mkdtemp(prefix="crosscad_asm_reload_"))
                safe_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch == "_") else "_" for ch in str(model_name or "crosscad_asm")) or "crosscad_asm"
                saved_path = str(tmp_asm_dir / f"{safe_name}.CATProduct")
            _invoke_tool(tool_router, "catia_save_document", {"file_path": saved_path, "overwrite": True})
            all_built_paths = {str(v["file_path"]) for v in child_cache.values()}
            _close_product_then_parts(app, all_built_paths, product_doc=doc)
            doc = None
            _invoke_tool(tool_router, "catia_open_document", {"file_path": saved_path})
            doc = conn.active_document
            product = doc.Product
            reloaded = True
            if copy_dest_path is not None:
                shutil.copy2(saved_path, copy_dest_path)
                saved_path = str(copy_dest_path)
        elif save_path_arg:
            raw_target = Path(str(save_path_arg)).expanduser().resolve()
            raw_target.parent.mkdir(parents=True, exist_ok=True)
            target, copy_dest_path = _prepare_ascii_save_target(
                raw_target,
                fallback_stem=str(model_name or "crosscad_asm"),
                warnings=asm_warnings,
            )
            saved_path = str(target)
            _invoke_tool(tool_router, "catia_save_document", {"file_path": saved_path, "overwrite": True})
            if copy_dest_path is not None:
                shutil.copy2(saved_path, copy_dest_path)
                saved_path = str(copy_dest_path)

        solved_poses: dict[str, list[float]] = {}
        csts_count = 0
        if "catia_list_components" in tool_router:
            comps_res = _invoke_tool(tool_router, "catia_list_components", {})
            for comp in (comps_res.get("data") or {}).get("components") or []:
                nm = str(comp.get("name") or "")
                pos = comp.get("position")
                if isinstance(pos, dict):
                    solved_poses[nm] = [round(float(pos["x"]), 6), round(float(pos["y"]), 6), round(float(pos["z"]), 6)]
        if "catia_list_constraints" in tool_router:
            csts_res = _invoke_tool(tool_router, "catia_list_constraints", {})
            csts_count = len((csts_res.get("data") or {}).get("constraints") or [])

        asm_baseline_verdict = "NOT_PROVIDED"
        asm_baseline_cmp: dict[str, Any] | None = None
        asm_actual_baseline: dict[str, Any] | None = None
        if baseline is not None and "catia_get_inertia" in tool_router:
            in_res = _invoke_tool(tool_router, "catia_get_inertia", {})
            if in_res.get("ok", True) and (in_res.get("data") or {}).get("volume_mm3") is not None:
                asm_actual_baseline = catia_inertia_to_baseline(in_res["data"], tight_bbox_mm=None)
                asm_baseline_cmp = compare_baselines(baseline, asm_actual_baseline, tier=baseline_tier)
                asm_baseline_verdict = str(asm_baseline_cmp.get("verdict", "UNKNOWN"))
            else:
                asm_baseline_verdict = "UNKNOWN"

        verify = {
            "mode": verify_mode,
            "saved_file_reloaded_and_verified": reloaded,
            "solved_poses_mm": solved_poses,
            "constraints_count": csts_count,
            "baseline_verdict": asm_baseline_verdict,
            "actual_baseline": asm_actual_baseline,
            "baseline_comparison": asm_baseline_cmp,
        }

        asm_data = {
            "status": "succeeded",
            "native_called": True,
            "document_type": "assembly",
            "executed_steps": executed_steps,
            "mate_stages": stage_results,
            "built_child_parts": built_child_parts,
            "verify": verify,
            "schema_version": plan.schema_version,
            "profile_version": plan.profile_version,
            "errors": [],
            "gaps": plan.gaps,
            "compatibility": plan.compatibility,
            "warnings": asm_warnings,
            "node_features": node_features,
            "comp_sub_maps": comp_sub_maps,
            "transfer_tier": plan.transfer_tier,
            "model_path": saved_path if save_path_arg else None,
        }
        if baseline is not None and asm_baseline_verdict in ("FAIL", "UNKNOWN"):
            fail_code = "BASELINE_MISMATCH" if asm_baseline_verdict == "FAIL" else "BASELINE_UNVERIFIED"
            asm_data["status"] = "failed" if asm_baseline_verdict == "FAIL" else "unverified"
            return {
                "ok": False,
                "code": fail_code,
                "tool": "catia_execute_ir",
                "modified": True,
                "message": f"Assembly CrossCAD-IR baseline check did not pass: verdict={asm_baseline_verdict}.",
                "data": asm_data,
            }

        return success_result(
            "catia_execute_ir",
            (
                f"Assembly CrossCAD-IR executed ({executed_steps} step(s), "
                f"{len(stage_results)} mate stage(s), verify={verify_mode}, "
                f"built_parts={len(built_child_parts)}, baseline={asm_baseline_verdict})."
            ),
            data=asm_data,
            modified=True,
        )
    except Exception as exc:  # noqa: BLE001
        orig_code = getattr(exc, "code", "COM_ERROR")
        if product is not None and current_stage is not None:
            rolled_back = _rollback_constraints(product, stage_csts_before)
            stage_results.append({
                "stage": current_stage,
                "status": "rolled_back",
                "rolled_back_constraints": rolled_back,
            })
        document_discarded = False
        if doc is not None and create_part and not keep_open and not save_path_arg:
            try:
                all_built_paths = {str(v["file_path"]) for v in child_cache.values()}
                _close_product_then_parts(app, all_built_paths, product_doc=doc)
                document_discarded = True
                doc = None
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": False,
            "code": str(orig_code),
            "tool": "catia_execute_ir",
            "modified": not document_discarded,
            "message": str(exc),
            "data": {
                "status": "failed",
                "native_called": True,
                "document_type": "assembly",
                "executed_steps": executed_steps,
                "failed_stage": current_stage,
                "rolled_back_constraints": rolled_back,
                "mate_stages": stage_results,
                "built_child_parts": built_child_parts,
                "errors": [{"code": str(orig_code), "message": str(exc)}],
                "gaps": plan.gaps,
                "compatibility": plan.compatibility,
                "warnings": plan.warnings,
                "node_features": node_features,
                "document_discarded": document_discarded,
                "transfer_tier": plan.transfer_tier,
                "model_path": None,
            },
        }
    finally:
        all_built_paths = {str(v["file_path"]) for v in child_cache.values()}
        if not keep_open and not save_path_arg:
            if doc is not None or all_built_paths:
                _close_product_then_parts(app, all_built_paths, product_doc=doc)
            if tmp_asm_dir is not None and tmp_asm_dir.is_dir():
                shutil.rmtree(tmp_asm_dir, ignore_errors=True)
            if not _is_nested_call and owns_tmp_parts_dir and tmp_parts_dir is not None and tmp_parts_dir.is_dir():
                shutil.rmtree(tmp_parts_dir, ignore_errors=True)
        elif not keep_open and doc is not None:
            _close_product_then_parts(app, all_built_paths, product_doc=doc)


def _bind_assoc_formulas(
    part: Any,
    expect: dict[str, Any],
    sketch_name: str,
    node_features: dict[str, str],
    runtime_warnings: list[dict[str, Any]],
) -> None:
    """Create native CATIA Formulas for top-face tracking."""
    pad_nid = expect.get("bind_z_to_pad")
    if not pad_nid:
        return
    try:
        params = part.Parameters
        rels = part.Relations
        all_params: list[tuple[str, Any]] = []
        for i in range(1, int(params.Count) + 1):
            p = params.Item(i)
            all_params.append((str(p.Name), p))

        pad_feat = str(node_features.get(str(pad_nid)) or "Pad.1")
        src_p = next(
            (
                p for nm, p in all_params
                if (f"\\{pad_feat}\\" in nm or "\\Pad.1\\" in nm or "\\凸台.1\\" in nm)
                and ("\\FirstLimit\\" in nm or "\\第一限制\\" in nm)
                and (nm.lower().endswith("\\length") or nm.endswith("\\长度"))
            ),
            None,
        )
        if src_p is not None:
            src_expr = str(params.GetNameToUseInRelation(src_p))
            for pt_tag in ("O", "U", "V"):
                dst_p = next(
                    (
                        p for nm, p in all_params
                        if f"\\{sketch_name}_FRAME.{pt_tag}\\Z" in nm
                    ),
                    None,
                )
                if dst_p is not None:
                    rels.CreateFormula(f"assoc_{sketch_name}_{pt_tag}_z", "", dst_p, src_expr)
            part.Update()
    except Exception as exc:  # noqa: BLE001
        runtime_warnings.append({
            "code": "ASSOC_FORMULA_BIND_FAILED",
            "node_id": sketch_name,
            "message": f"Associative formula binding skipped for '{sketch_name}': {exc}",
        })


def execute_ir(
    conn: Any,
    tool_router: dict[str, Any],
    args: dict[str, Any],
    *,
    _shared_parts_dir: Path | None = None,
    _child_cache: dict[str, dict[str, Any]] | None = None,
    _is_nested_call: bool = False,
) -> dict[str, Any]:
    """Execute a CrossCAD-IR graph deterministically on CATIA V5."""
    graph, baseline = _load_ir_payload(args)
    allow_partial = bool(args.get("allow_partial", False))
    verify_mode = str(args.get("verify_mode", "final_reload") or "final_reload").strip().lower()
    if verify_mode not in ("final_reload", "memory"):
        raise CodedError(
            f"Unsupported verify_mode {verify_mode!r}; expected 'final_reload' or 'memory'.",
            code="IR_INVALID_INPUT",
            stage="validate",
            modified=False,
        )
    create_part = bool(args.get("create_part", True))
    keep_open = bool(args.get("keep_open", False))
    save_path_arg = args.get("save_path")
    model_name = args.get("model_name")
    baseline_tier = str(args.get("baseline_tier", "core_strict") or "core_strict")

    plan = compile_ir_to_plan(graph, allow_partial=allow_partial)
    if not plan.ok:
        data = {
            "status": "rejected",
            "native_called": False,
            "schema_version": plan.schema_version,
            "profile_version": plan.profile_version,
            "errors": plan.errors,
            "gaps": plan.gaps,
            "compatibility": plan.compatibility,
            "warnings": plan.warnings,
            "node_features": {},
            "verify": {"saved_file_reloaded_and_verified": False},
            "transfer_tier": plan.transfer_tier,
            "model_path": None,
        }
        return {
            "ok": False,
            "code": "CROSSCAD_GAP_REJECTED" if (plan.gaps and not plan.errors) else "CROSSCAD_REJECTED",
            "tool": "catia_execute_ir",
            "modified": False,
            "message": (
                f"CrossCAD-IR rejected offline (native_called=False): "
                f"{len(plan.errors)} error(s), {len(plan.gaps)} gap(s)."
            ),
            "data": data,
        }

    is_assembly = (
        str(graph.get("document_type") or "").strip().lower() == "assembly"
        or any(
            isinstance(n, dict) and n.get("type") in ("component", "mate")
            for n in (graph.get("nodes") or [])
        )
    )
    if is_assembly:
        base_dir: Path | None = None
        if args.get("base_dir"):
            base_dir = Path(str(args["base_dir"])).expanduser().resolve()
        elif args.get("ir_file"):
            base_dir = Path(str(args["ir_file"])).expanduser().resolve().parent
        return _execute_assembly_ir(
            conn,
            tool_router,
            plan,
            create_part=create_part,
            keep_open=keep_open,
            save_path_arg=save_path_arg,
            model_name=model_name,
            verify_mode=verify_mode,
            base_dir=base_dir,
            baseline=baseline,
            baseline_tier=baseline_tier,
            _shared_parts_dir=_shared_parts_dir,
            _child_cache=_child_cache,
            _is_nested_call=_is_nested_call,
        )

    conn.ensure_connected()
    doc = None
    part = None
    tmp_dir: Path | None = None
    saved_path: str | None = None
    created_features: list[str] = []
    node_features: dict[str, str] = {}
    runtime_warnings: list[dict[str, Any]] = list(plan.warnings)
    intent_metrics_list: list[dict[str, Any]] = []
    degraded_steps: list[dict[str, Any]] = []
    s0: dict[str, Any] = {}
    executed_steps = 0

    base_dir_for_part: Path | None = None
    if args.get("base_dir"):
        base_dir_for_part = Path(str(args["base_dir"])).expanduser().resolve()
    elif args.get("package_dir"):
        base_dir_for_part = Path(str(args["package_dir"])).expanduser().resolve()
    elif args.get("ir_file"):
        base_dir_for_part = Path(str(args["ir_file"])).expanduser().resolve().parent

    starts_with_base_brep = bool(plan.steps) and str(plan.steps[0].get("tool")) == "_catia_base_brep"

    try:
        if create_part and not starts_with_base_brep:
            _invoke_tool(tool_router, "catia_new_part", {"defer_save": True})
            if model_name and "catia_set_part_number" in tool_router:
                _invoke_tool(tool_router, "catia_set_part_number", {"part_number": str(model_name)})
        if not starts_with_base_brep:
            doc = conn.active_document
            part = conn.get_active_part()
            s0 = _capture_model_snapshot(part)

        for step in plan.steps:
            resolved_args = _resolve_node_refs(dict(step["args"]), node_features)
            if str(step["tool"]) == "_catia_base_brep" and base_dir_for_part is not None:
                resolved_args.setdefault("base_dir", str(base_dir_for_part))
            if str(step["tool"]).startswith("_catia_"):
                from catia_mcp.crosscad.v14_runtime import dispatch_internal_step

                res = dispatch_internal_step(conn, part, tool_router, step["tool"], resolved_args)
                if str(step["tool"]) == "_catia_base_brep":
                    doc = conn.active_document
                    part = conn.get_active_part()
                    if model_name and "catia_set_part_number" in tool_router:
                        try:
                            _invoke_tool(tool_router, "catia_set_part_number", {"part_number": str(model_name)})
                        except Exception:  # noqa: BLE001
                            pass
                    s0 = _capture_model_snapshot(part)
            elif step["tool"] == "catia_hole":
                try:
                    res = _invoke_tool(tool_router, step["tool"], resolved_args)
                except CodedError as hole_exc:
                    if "removed no material" in str(hole_exc).lower():
                        flipped_args = dict(resolved_args)
                        flipped_args["reverse"] = not bool(resolved_args.get("reverse", False))
                        res = _invoke_tool(tool_router, step["tool"], flipped_args)
                        runtime_warnings.append({
                            "code": "HOLE_AUTO_REVERSED",
                            "node_id": step["node_id"],
                            "message": (
                                f"Hole '{step['node_id']}' removed no material with "
                                f"reverse={bool(resolved_args.get('reverse', False))}; "
                                f"retried with reverse={flipped_args['reverse']}."
                            ),
                        })
                    else:
                        raise
            else:
                res = _invoke_tool(tool_router, step["tool"], resolved_args)
            if not res.get("ok", True):
                err_code = str(res.get("code") or "EXECUTION_ERROR")
                err_msg = str(res.get("message") or f"Step '{step['id']}' failed")
                raise CodedError(err_msg, code=err_code, stage="execute", modified=True)
            executed_steps += 1
            data = res.get("data") or {}
            if isinstance(data.get("design_intent_metrics"), dict):
                intent_metrics_list.append(data["design_intent_metrics"])
            if data.get("degraded") is True:
                degraded_steps.append({
                    "node_id": step["node_id"],
                    "tool": step["tool"],
                    "attempted_edges": data.get("attempted_edges"),
                    "succeeded_edges": data.get("succeeded_edges"),
                    "skipped_edges": data.get("skipped_edges"),
                })
            if isinstance(data.get("warnings"), list):
                runtime_warnings.extend(data["warnings"])
            fname = data.get("feature_name") or data.get("sketch_name")
            if fname:
                node_features[step["node_id"]] = str(fname)
                if data.get("feature_name"):
                    created_features.append(str(fname))
            # Check volume sign expect if provided
            expect = step.get("expect") or {}
            if step["tool"] == "catia_create_sketch" and expect.get("bind_z_to_pad"):
                _bind_assoc_formulas(
                    part,
                    expect,
                    str(fname or step["args"].get("name") or step["node_id"]),
                    node_features,
                    runtime_warnings,
                )
            dv = data.get("delta_volume_mm3")
            if data.get("zero_material_delta") is True and expect.get("allow_zero_delta") is True:
                runtime_warnings.append({
                    "code": "zero_material_delta",
                    "node_id": step["node_id"],
                    "message": "Buried boss updated cleanly inside existing solid with zero net volume delta.",
                })
            elif dv is not None and expect.get("delta_volume_sign") == "+" and float(dv) <= 0.0:
                raise CodedError(
                    f"Node '{step['node_id']}' expected positive volume delta, got {dv}.",
                    code="ZERO_MATERIAL",
                    stage="verify",
                    modified=True,
                )
            elif dv is not None and expect.get("delta_volume_sign") == "-" and float(dv) >= 0.0:
                raise CodedError(
                    f"Node '{step['node_id']}' expected negative volume delta, got {dv}.",
                    code="ZERO_MATERIAL",
                    stage="verify",
                    modified=True,
                )

        # Verification & reload
        reloaded = False
        copy_dest_path: Path | None = None
        if verify_mode == "final_reload":
            if save_path_arg:
                raw_target = Path(str(save_path_arg)).expanduser().resolve()
                raw_target.parent.mkdir(parents=True, exist_ok=True)
                target, copy_dest_path = _prepare_ascii_save_target(
                    raw_target,
                    fallback_stem=str(model_name or "crosscad_part"),
                    warnings=runtime_warnings,
                )
            else:
                tmp_dir = Path(tempfile.mkdtemp(prefix="catia_cx_exec_"))
                safe_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch == "_") else "_" for ch in str(model_name or "crosscad_part")) or "crosscad_part"
                target = tmp_dir / f"{safe_name}.CATPart"
            saved_path = str(target)
            _invoke_tool(tool_router, "catia_save_document", {"file_path": saved_path, "overwrite": True})
            _invoke_tool(tool_router, "catia_close_document", {"save": False})
            _invoke_tool(tool_router, "catia_open_document", {"file_path": saved_path})
            doc = conn.active_document
            part = conn.get_active_part()
            reloaded = True
            if copy_dest_path is not None:
                shutil.copy2(saved_path, copy_dest_path)
                saved_path = str(copy_dest_path)
        elif save_path_arg:
            raw_target = Path(str(save_path_arg)).expanduser().resolve()
            raw_target.parent.mkdir(parents=True, exist_ok=True)
            target, copy_dest_path = _prepare_ascii_save_target(
                raw_target,
                fallback_stem=str(model_name or "crosscad_part"),
                warnings=runtime_warnings,
            )
            saved_path = str(target)
            _invoke_tool(tool_router, "catia_save_document", {"file_path": saved_path, "overwrite": True})
            if copy_dest_path is not None:
                shutil.copy2(saved_path, copy_dest_path)
                saved_path = str(copy_dest_path)

        allow_surface_fallback = (
            baseline is None
            or str(baseline.get("output_kind") or "").strip().lower() == "open_sheet"
            or (baseline.get("volume_m3") == 0.0 and float(baseline.get("surface_area_m2") or 0.0) > 0.0)
        )
        try:
            inertia_res = _invoke_tool(tool_router, "catia_get_inertia", {})
        except CodedError as inertia_exc:
            if allow_surface_fallback and str(inertia_exc.code) in ("PRECONDITION_FAILED", "NO_MATERIAL"):
                inertia_res = {"ok": False, "code": str(inertia_exc.code), "message": str(inertia_exc), "data": {}}
            else:
                raise
        inertia = inertia_res.get("data") or {}
        has_solid_mass = (
            inertia_res.get("ok", True)
            and inertia.get("volume_mm3") is not None
            and inertia.get("area_mm2") is not None
        )
        surface_only = not has_solid_mass and baseline is None
        tight_bbox: dict[str, Any] | None = None
        actual_baseline: dict[str, Any] | None = None
        baseline_cmp: dict[str, Any] | None = None
        open_sheet_metrics: dict[str, Any] | None = None
        baseline_verdict = "NOT_PROVIDED"

        if has_solid_mass:
            tight_bbox = _measure_tight_bbox_mm(tool_router, part=part)
            actual_baseline = catia_inertia_to_baseline(inertia, tight_bbox_mm=tight_bbox)
            if baseline is not None:
                baseline_cmp = compare_baselines(baseline, actual_baseline, tier=baseline_tier)
                baseline_verdict = str(baseline_cmp.get("verdict", "UNKNOWN"))
        else:
            # Pure open-surface part (e.g., Profile 1.3 surface_offset_open_v13):
            # measure the last created HybridShape directly via SPAWorkbench.
            surf_metrics = _measure_last_hybrid_surface(conn, part, node_features, graph=graph)
            if surf_metrics is not None:
                actual_baseline = surf_metrics["baseline"]
                tight_bbox = surf_metrics.get("tight_bbox_mm")
                open_sheet_metrics = build_open_sheet_metrics(
                    actual_baseline, expected_baseline=baseline
                )
                surface_only = True
                if baseline is not None:
                    baseline_cmp = compare_baselines(
                        baseline, actual_baseline, tier=baseline_tier, output_kind="open_sheet"
                    )
                    baseline_verdict = str(baseline_cmp.get("verdict", "UNKNOWN"))
            elif not surface_only:
                raise CodedError(
                    f"Expected solid baseline verification, but catia_get_inertia returned no solid mass: {inertia_res.get('message')}",
                    code="NO_MATERIAL",
                    stage="execute",
                )

        is_conservative_bbox = bool(isinstance(tight_bbox, dict) and tight_bbox.get("conservative"))
        if is_conservative_bbox:
            runtime_warnings.append({
                "code": "BBOX_MESH_CONSERVATIVE_FALLBACK",
                "message": (
                    "catia_get_extreme_point did not return an exact box; fell back to "
                    "tessellated mesh bounding box (bbox_is_conservative=true)."
                ),
            })

        verify: dict[str, Any] = {
            "mode": verify_mode,
            "saved_file_reloaded_and_verified": reloaded,
            "surface_only": surface_only,
            "output_kind": "solid" if has_solid_mass else "open_sheet",
            "baseline_verdict": baseline_verdict,
            "metrics": {
                "volume_mm3": inertia.get("volume_mm3") if has_solid_mass else None,
                "area_mm2": (
                    inertia.get("area_mm2")
                    if has_solid_mass
                    else (actual_baseline["surface_area_m2"] * 1e6 if actual_baseline else None)
                ),
                "center_of_gravity_mm": (
                    inertia.get("center_of_gravity_mm")
                    if has_solid_mass
                    else (
                        {
                            "x": actual_baseline["center_of_mass_m"][0] * 1e3,
                            "y": actual_baseline["center_of_mass_m"][1] * 1e3,
                            "z": actual_baseline["center_of_mass_m"][2] * 1e3,
                        }
                        if actual_baseline and "center_of_mass_m" in actual_baseline
                        else None
                    )
                ),
                "tight_bbox_mm": None if is_conservative_bbox else tight_bbox,
                **({"mesh_bbox_mm": {"min": tight_bbox["min"], "max": tight_bbox["max"]}} if is_conservative_bbox else {}),
            },
            "actual_baseline": actual_baseline,
            "baseline_comparison": baseline_cmp,
        }
        if surface_only and open_sheet_metrics is not None:
            verify["open_sheet_metrics"] = open_sheet_metrics
        if intent_metrics_list:
            from catia_mcp.crosscad.sketch_intent import aggregate_design_intent_metrics

            verify["design_intent_metrics"] = aggregate_design_intent_metrics(intent_metrics_list)
        payload = {
            "status": "succeeded",
            "native_called": True,
            "executed_steps": executed_steps,
            "schema_version": plan.schema_version,
            "profile_version": plan.profile_version,
            "errors": [],
            "gaps": plan.gaps,
            "compatibility": plan.compatibility,
            "warnings": runtime_warnings,
            "node_features": node_features,
            "verify": verify,
            "transfer_tier": plan.transfer_tier,
            "model_path": saved_path if save_path_arg else None,
        }
        if degraded_steps:
            payload["degraded"] = True
            payload["degraded_steps"] = degraded_steps
            payload["status"] = "degraded"
            return {
                "ok": False,
                "code": "FEATURE_DEGRADED",
                "tool": "catia_execute_ir",
                "modified": True,
                "message": (
                    f"CrossCAD-IR executed with {len(degraded_steps)} degraded feature step(s) "
                    f"(verify={verify_mode}, baseline={baseline_verdict})."
                ),
                "data": payload,
            }
        if baseline is not None and baseline_verdict in ("FAIL", "UNKNOWN"):
            fail_code = "BASELINE_MISMATCH" if baseline_verdict == "FAIL" else "BASELINE_UNVERIFIED"
            payload["status"] = "failed" if baseline_verdict == "FAIL" else "unverified"
            return {
                "ok": False,
                "code": fail_code,
                "tool": "catia_execute_ir",
                "modified": True,
                "message": (
                    f"CrossCAD-IR baseline verification did not pass: verdict={baseline_verdict} "
                    f"(V={inertia.get('volume_mm3')} mm3)."
                ),
                "data": payload,
            }
        return success_result(
            "catia_execute_ir",
            (
                f"CrossCAD-IR executed ({executed_steps} step(s), verify={verify_mode}, "
                f"V={inertia.get('volume_mm3')} mm3, baseline={baseline_verdict})."
            ),
            data=payload,
            modified=True,
        )
    except Exception as exc:  # noqa: BLE001
        orig_code = getattr(exc, "code", "COM_ERROR")
        rollback_incomplete = False
        rollback_diff: list[str] = []
        document_discarded = False
        if part is not None and s0:
            _rollback_features(part, created_features)
            s1 = _capture_model_snapshot(part)
            rollback_diff = diff_model_snapshots(s0, s1)
            if rollback_diff:
                rollback_incomplete = True
        if (rollback_incomplete or create_part) and doc is not None and not save_path_arg:
            try:
                doc.Close()
                document_discarded = True
                doc = None
            except Exception:  # noqa: BLE001
                pass
        return {
            "ok": False,
            "code": str(orig_code),
            "tool": "catia_execute_ir",
            "modified": not document_discarded,
            "message": str(exc),
            "data": {
                "status": "failed",
                "native_called": True,
                "executed_steps": executed_steps,
                "errors": [{"code": str(orig_code), "message": str(exc)}],
                "gaps": plan.gaps,
                "compatibility": plan.compatibility,
                "warnings": plan.warnings,
                "node_features": node_features,
                "rollback_incomplete": rollback_incomplete,
                "rollback_diff": rollback_diff,
                "document_discarded": document_discarded,
                "transfer_tier": plan.transfer_tier,
                "model_path": None,
            },
        }
    finally:
        if not keep_open and doc is not None and not save_path_arg:
            try:
                doc.Close()
            except Exception:  # noqa: BLE001
                pass
        if tmp_dir is not None and tmp_dir.is_dir():
            shutil.rmtree(tmp_dir, ignore_errors=True)
