# -*- coding: utf-8 -*-
"""Deterministic CrossCAD-IR Layer 1 exporter for CATIA V5 (``catia_export_ir``, CA-07).

Walks ``part.MainBody.Shapes`` using locale-independent VB ``TypeName`` via
CATScript, reads exact sketch frames via :func:`catia_mcp.sketch_frames.read_absolute_axes`,
extracts 2D profile entities (``Line2D``, ``Circle2D``) directly from COM
without relying on session memory, converts fillet/chamfer edges to geometric
mid-point anchors (never topology indices, never fake zeros), self-validates
with ``crosscad_ir.validate()``, and optionally writes bare ``.ir.json`` or a
``crosscad-package/1`` bundle.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from crosscad_ir import validate as cx_validate

from catia_mcp.crosscad.baseline import catia_inertia_to_baseline
from catia_mcp.crosscad.units import _cross, _dot, _norm, deg_to_rad, mm_to_m, vec_mm_to_m
from catia_mcp.results import CodedError, success_result
from catia_mcp.sketch_frames import read_absolute_axes

_VB_EXPORT_HELPERS = (
    "Public Function cx_typename(obj)\n"
    "    cx_typename = TypeName(obj)\n"
    "End Function\n"
    "Public Function cx_pt2d(pt)\n"
    "    Dim a(1)\n"
    "    pt.GetCoordinates a\n"
    "    cx_pt2d = a\n"
    "End Function\n"
    "Public Function cx_circ2d(c)\n"
    "    Dim o(1), out(2)\n"
    "    c.GetCenter o\n"
    "    out(0) = o(0): out(1) = o(1): out(2) = c.Radius\n"
    "    cx_circ2d = out\n"
    "End Function\n"
    "Public Function cx_edge_pts(m)\n"
    "    Dim p(8)\n"
    "    m.GetPointsOnCurve p\n"
    "    cx_edge_pts = p\n"
    "End Function\n"
    "Public Function cx_point(m)\n"
    "    Dim p(2)\n"
    "    m.GetPoint p\n"
    "    cx_point = p\n"
    "End Function\n"
    "Public Function cx_hole_origin(h)\n"
    "    Dim o(2)\n"
    "    h.GetOrigin o\n"
    "    cx_hole_origin = o\n"
    "End Function\n"
    "Public Function cx_hole_dir(h)\n"
    "    Dim d(2)\n"
    "    h.GetDirection d\n"
    "    cx_hole_dir = d\n"
    "End Function\n"
    "Public Function cx_rp_d1(rp)\n"
    "    Dim d(2)\n"
    "    rp.GetFirstDirection d\n"
    "    cx_rp_d1 = d\n"
    "End Function\n"
    "Public Function cx_rp_d2(rp)\n"
    "    Dim d(2)\n"
    "    rp.GetSecondDirection d\n"
    "    cx_rp_d2 = d\n"
    "End Function\n"
    "Public Function cx_dir(m)\n"
    "    Dim d(2)\n"
    "    m.GetDirection d\n"
    "    cx_dir = d\n"
    "End Function\n"
    "Public Function cx_plane_info(m)\n"
    "    Dim p(8)\n"
    "    m.GetPlane p\n"
    "    cx_plane_info = p\n"
    "End Function\n"
)

_AXIS_TO_DATUM_PAIR = {
    "x": ["front", "top"],
    "y": ["front", "right"],
    "z": ["top", "right"],
}


def _vec_to_cardinal_axis(vec: list[float] | tuple[float, ...], *, allow_neg: bool = False) -> str:
    if len(vec) >= 3:
        pairs = ((float(vec[0]), "x"), (float(vec[1]), "y"), (float(vec[2]), "z"))
        val, name = max(pairs, key=lambda p: abs(p[0]))
        if abs(val) > 0.5:
            return f"-{name}" if (allow_neg and val < 0.0) else name
    return "x"

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,27}$")
_DATUM_PLANES = (
    ("front", (0.0, 0.0, 1.0)),
    ("top", (0.0, 1.0, 0.0)),
    ("right", (1.0, 0.0, 0.0)),
)


def _slug_id(raw: str, prefix: str, idx: int, used: set[str]) -> str:
    s = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").lower()).strip("_")
    if not s or not s[0].isalpha():
        s = f"{prefix}_{idx}"
    base = s[:24]
    cand = base
    n = 1
    while cand in used or not _ID_RE.match(cand):
        suffix = f"_{n}"
        cand = f"{base[: max(1, 28 - len(suffix))]}{suffix}"
        n += 1
    used.add(cand)
    return cand


def _round_m(val: float) -> float:
    return round(float(val), 9)


def _round_vec_m(vec_mm: list[float] | tuple[float, ...]) -> list[float]:
    return [_round_m(x) for x in vec_mm_to_m(vec_mm)]


def _round_dir(vec: list[float] | tuple[float, ...]) -> list[float]:
    n = _norm(vec)
    return [round(float(x), 9) for x in n]


def _classify_sketch_ref(origin_m: list[float], xdir: list[float], ydir: list[float]) -> dict[str, Any]:
    n = _norm(_cross(xdir, ydir))
    for datum_name, dn in _DATUM_PLANES:
        if abs(_dot(n, dn)) > 0.999:
            offset = _round_m(_dot(origin_m, dn))
            ref: dict[str, Any] = {"datum": datum_name}
            if abs(offset) > 1e-9:
                ref["offset"] = offset
            return ref
    return {"plane": {"origin": [_round_m(c) for c in origin_m], "normal": [round(float(c), 9) for c in n]}}


def _detect_axis_aligned_rectangle(
    lines_mm: list[tuple[list[float], list[float]]],
    tol: float = 1e-4,
) -> dict[str, Any] | None:
    """Detect a single closed axis-aligned rectangle from 4 ``Line2D`` segments (in mm)."""
    if len(lines_mm) != 4:
        return None
    pts: list[tuple[float, float]] = []
    for sp, ep in lines_mm:
        dx = abs(ep[0] - sp[0])
        dy = abs(ep[1] - sp[1])
        if dx > tol and dy > tol:
            return None
        pts.append((float(sp[0]), float(sp[1])))
        pts.append((float(ep[0]), float(ep[1])))
    xs = sorted(p[0] for p in pts)
    ys = sorted(p[1] for p in pts)
    xmin, xmax = xs[0], xs[-1]
    ymin, ymax = ys[0], ys[-1]
    if xmax - xmin <= tol or ymax - ymin <= tol:
        return None
    corners = {(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)}
    for px, py in pts:
        if not any(abs(px - cx) <= tol and abs(py - cy) <= tol for cx, cy in corners):
            return None
    return {
        "kind": "rectangle",
        "cx": _round_m(mm_to_m((xmin + xmax) * 0.5)),
        "cy": _round_m(mm_to_m((ymin + ymax) * 0.5)),
        "width": _round_m(mm_to_m(xmax - xmin)),
        "height": _round_m(mm_to_m(ymax - ymin)),
    }


def _vb_eval(app: Any, fn: str, args: list[Any]) -> Any:
    return app.SystemService.Evaluate(_VB_EXPORT_HELPERS, 0, fn, args)


def _read_sketch_profile_m(app: Any, sketch: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract 2D profile entities from ``sketch.GeometricElements`` via CATScript."""
    warnings: list[dict[str, Any]] = []
    lines_mm: list[tuple[list[float], list[float]]] = []
    circles: list[dict[str, Any]] = []
    ge = sketch.GeometricElements
    for j in range(1, int(ge.Count) + 1):
        g = ge.Item(j)
        try:
            gtn = str(_vb_eval(app, "cx_typename", [g]))
        except Exception:  # noqa: BLE001
            continue
        if gtn in ("Axis2D", "Point2D"):
            continue
        try:
            if bool(g.Construction):
                continue
        except Exception:  # noqa: BLE001
            pass
        if gtn == "Line2D":
            try:
                sp = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.StartPoint])]
                ep = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.EndPoint])]
                lines_mm.append((sp, ep))
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Line2D read failed: {exc}"})
        elif gtn == "Circle2D":
            try:
                cx, cy, rad = [float(x) for x in _vb_eval(app, "cx_circ2d", [g])]
                circles.append({
                    "kind": "circle",
                    "cx": _round_m(mm_to_m(cx)),
                    "cy": _round_m(mm_to_m(cy)),
                    "radius": _round_m(mm_to_m(rad)),
                })
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Circle2D read failed: {exc}"})
        else:
            warnings.append({"code": "SKETCH_ENTITY_SKIPPED", "message": f"Unsupported sketch entity {gtn!r}."})

    entities: list[dict[str, Any]] = []
    rect = _detect_axis_aligned_rectangle(lines_mm)
    if rect is not None:
        entities.append(rect)
    else:
        for sp, ep in lines_mm:
            entities.append({
                "kind": "line",
                "x1": _round_m(mm_to_m(sp[0])),
                "y1": _round_m(mm_to_m(sp[1])),
                "x2": _round_m(mm_to_m(ep[0])),
                "y2": _round_m(mm_to_m(ep[1])),
            })
    entities.extend(circles)
    return entities, warnings


def _read_edge_anchors_m(app: Any, spa: Any, refs: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert ``ObjectsToFillet``/``ElementsToChamfer`` references into geometric anchors."""
    anchors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for k in range(1, int(refs.Count) + 1):
        ref = refs.Item(k)
        try:
            m = spa.GetMeasurable(ref)
            pts = [float(x) for x in _vb_eval(app, "cx_edge_pts", [m])]
            if len(pts) < 6:
                continue
            mid_mm = pts[3:6]
            mid_m = _round_vec_m(mid_mm)
            if all(abs(c) <= 1e-12 for c in mid_m):
                warnings.append({
                    "code": "EDGE_ANCHOR_ZERO_SKIPPED",
                    "message": "Edge midpoint was exactly [0,0,0]; skipped to avoid FAKE_ZERO_ANCHOR.",
                })
                continue
            entry: dict[str, Any] = {"near": mid_m}
            try:
                length_mm = float(m.Length)
                if length_mm > 0.0:
                    entry["length"] = _round_m(mm_to_m(length_mm))
            except Exception:  # noqa: BLE001
                pass
            anchors.append(entry)
        except Exception as exc:  # noqa: BLE001
            warnings.append({"code": "EDGE_ANCHOR_UNREADABLE", "message": f"Edge anchor read failed: {exc}"})
    return anchors, warnings


def _invoke_tool(tool_router: dict[str, Any] | None, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
    if not tool_router or name not in tool_router:
        return None
    res = tool_router[name].execute(name, arguments)
    if isinstance(res, dict):
        return res
    if isinstance(res, str):
        try:
            parsed = json.loads(res)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            return None
    return None


def _build_baseline_from_tools(tool_router: dict[str, Any] | None) -> dict[str, Any] | None:
    in_res = _invoke_tool(tool_router, "catia_get_inertia", {})
    if not in_res or not in_res.get("ok", True):
        return None
    inertia = in_res.get("data") or {}
    if inertia.get("volume_mm3") is None or inertia.get("area_mm2") is None:
        return None
    tight_bbox: dict[str, Any] | None = None
    ext_res = _invoke_tool(tool_router, "catia_get_extreme_point", {"axis": "all", "tolerance_mm": 0.001})
    if ext_res and ext_res.get("ok", True):
        ext_data = ext_res.get("data") or {}
        box = ext_data.get("box")
        if isinstance(box, dict) and isinstance(box.get("min"), dict) and isinstance(box.get("max"), dict):
            out_min = {ax: float(box["min"][ax]) for ax in "xyz"}
            out_max = {ax: float(box["max"][ax]) for ax in "xyz"}
            mchk = ext_data.get("cross_checked_against_mesh") or {}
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
            tight_bbox = {"min": out_min, "max": out_max}
    return catia_inertia_to_baseline(inertia, tight_bbox_mm=tight_bbox, source_cad="catia")


def export_part_to_ir(
    conn: Any,
    tool_router: dict[str, Any] | None,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Export the active CATPart's ``MainBody.Shapes`` to CrossCAD-IR Layer 1."""
    schema_version = str(args.get("schema_version") or "crosscad-ir/1.1").strip()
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
    part = conn.get_active_part()
    spa = doc.GetWorkbench("SPAWorkbench")
    shapes = part.MainBody.Shapes

    nodes: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    catia_name_to_node_id: dict[str, str] = {}
    used_ext = False

    for i in range(1, int(shapes.Count) + 1):
        sh = shapes.Item(i)
        sh_name = str(getattr(sh, "Name", f"feat_{i}"))
        try:
            vb_type = str(_vb_eval(app, "cx_typename", [sh]))
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "FEATURE_TYPE_UNREADABLE", "feature": sh_name, "message": str(exc)})
            continue

        if vb_type in ("Pad", "Pocket"):
            sk = sh.Sketch
            sk_name = str(getattr(sk, "Name", f"sk_{i}"))
            axes_list = read_absolute_axes(app, [sk])
            if not axes_list:
                gaps.append({
                    "code": "SKETCH_FRAME_UNREADABLE",
                    "feature": sh_name,
                    "message": f"Sketch {sk_name!r} GetAbsoluteAxisData failed.",
                })
                continue
            origin_mm, u_raw, v_raw = axes_list[0]
            origin_m = _round_vec_m(origin_mm)
            xdir = _round_dir(u_raw)
            ydir = _round_dir(v_raw)
            entities, sk_warns = _read_sketch_profile_m(app, sk)
            warnings.extend(sk_warns)
            if not entities:
                gaps.append({
                    "code": "SKETCH_EMPTY_PROFILE",
                    "feature": sh_name,
                    "message": f"Sketch {sk_name!r} yielded no exportable 2D profile entities.",
                })
                continue
            sk_id = _slug_id(sk_name, "sk", i, used_ids)
            nodes.append({
                "id": sk_id,
                "type": "sketch",
                "ref": _classify_sketch_ref(origin_m, xdir, ydir),
                "frame": {"origin": origin_m, "xdir": xdir, "ydir": ydir},
                "profile": entities,
            })

            fl = sh.FirstLimit
            limit_mode = int(fl.LimitMode)
            is_sym = bool(getattr(sh, "IsSymmetric", False))
            dir_ori = int(getattr(sh, "DirectionOrientation", 0))
            reversed_flag = dir_ori != 0
            if is_sym:
                end = "mid_plane"
            elif limit_mode == 2:
                end = "through_all"
            else:
                end = "blind"
            ext_id = _slug_id(sh_name, "pad" if vb_type == "Pad" else "pkt", i, used_ids)
            ext_node: dict[str, Any] = {
                "id": ext_id,
                "type": "extrude",
                "sketch": sk_id,
                "operation": "boss" if vb_type == "Pad" else "cut",
                "end": end,
                "reversed": reversed_flag,
            }
            if end in ("blind", "mid_plane"):
                dim_mm = float(fl.Dimension.Value)
                ext_node["depth"] = _round_m(mm_to_m(dim_mm * (2.0 if is_sym else 1.0)))
            nodes.append(ext_node)
            catia_name_to_node_id[sh_name] = ext_id

        elif vb_type == "ConstRadEdgeFillet":
            radius_mm = float(sh.Radius.Value)
            anchors, f_warns = _read_edge_anchors_m(app, spa, sh.ObjectsToFillet)
            warnings.extend(f_warns)
            if not anchors:
                gaps.append({
                    "code": "FILLET_NO_GEOMETRIC_ANCHOR",
                    "feature": sh_name,
                    "message": "Could not extract geometric edge midpoint anchors for fillet.",
                })
                continue
            fid = _slug_id(sh_name, "fillet", i, used_ids)
            nodes.append({
                "id": fid,
                "type": "fillet",
                "radius": _round_m(mm_to_m(radius_mm)),
                "edges": anchors,
            })

        elif vb_type == "Chamfer":
            try:
                len1_mm = float(sh.Length1.Value)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CHAMFER_READ_FAILED", "feature": sh_name, "message": str(exc)})
                continue
            anchors, c_warns = _read_edge_anchors_m(app, spa, sh.ElementsToChamfer)
            warnings.extend(c_warns)
            if not anchors:
                gaps.append({
                    "code": "CHAMFER_NO_GEOMETRIC_ANCHOR",
                    "feature": sh_name,
                    "message": "Could not extract geometric edge midpoint anchors for chamfer.",
                })
                continue
            cid = _slug_id(sh_name, "chamfer", i, used_ids)
            cnode: dict[str, Any] = {
                "id": cid,
                "type": "chamfer",
                "distance": _round_m(mm_to_m(len1_mm)),
                "edges": anchors,
            }
            nodes.append(cnode)

        elif vb_type == "Shell":
            try:
                thk_mm = float(sh.InternalThickness.Value)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "SHELL_READ_FAILED", "feature": sh_name, "message": str(exc)})
                continue
            sid = _slug_id(sh_name, "shell", i, used_ids)
            nodes.append({
                "id": sid,
                "type": "shell",
                "thickness": _round_m(mm_to_m(thk_mm)),
            })

        elif vb_type in ("Shaft", "Groove"):
            try:
                sk = sh.Sketch
                sk_name = str(getattr(sk, "Name", f"sk_{i}"))
                axes_list = read_absolute_axes(app, [sk])
                if not axes_list:
                    gaps.append({
                        "code": "SKETCH_FRAME_UNREADABLE",
                        "feature": sh_name,
                        "message": f"Sketch {sk_name!r} GetAbsoluteAxisData failed.",
                    })
                    continue
                origin_mm, u_raw, v_raw = axes_list[0]
                origin_m = _round_vec_m(origin_mm)
                xdir = _round_dir(u_raw)
                ydir = _round_dir(v_raw)
                entities, sk_warns = _read_sketch_profile_m(app, sk)
                warnings.extend(sk_warns)
                if not entities:
                    gaps.append({
                        "code": "SKETCH_EMPTY_PROFILE",
                        "feature": sh_name,
                        "message": f"Sketch {sk_name!r} yielded no exportable 2D profile entities.",
                    })
                    continue
                angle_deg = float(sh.FirstAngle.Value)
                axis_label = "horizontal"
                try:
                    ra_name = str(getattr(sh.RevoluteAxis, "DisplayName", "") or "").lower()
                    if any(tok in ra_name for tok in ("纵向", "vert", "v dir", "vdirection")):
                        axis_label = "vertical"
                except Exception:  # noqa: BLE001
                    pass
                sk_id = _slug_id(sk_name, "sk", i, used_ids)
                nodes.append({
                    "id": sk_id,
                    "type": "sketch",
                    "ref": _classify_sketch_ref(origin_m, xdir, ydir),
                    "frame": {"origin": origin_m, "xdir": xdir, "ydir": ydir},
                    "profile": entities,
                })
                rid = _slug_id(sh_name, "shaft" if vb_type == "Shaft" else "groove", i, used_ids)
                nodes.append({
                    "id": rid,
                    "type": "revolve",
                    "sketch": sk_id,
                    "operation": "boss" if vb_type == "Shaft" else "cut",
                    "angle": round(deg_to_rad(angle_deg), 9) if angle_deg > 0 else round(2.0 * math.pi, 9),
                    "axis": axis_label,
                })
                catia_name_to_node_id[sh_name] = rid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "REVOLVE_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Hole":
            try:
                diam_mm = float(sh.Diameter.Value)
                origin_mm = [float(x) for x in _vb_eval(app, "cx_hole_origin", [sh])]
                try:
                    h_dir = [round(float(x), 9) for x in _norm([float(x) for x in _vb_eval(app, "cx_hole_dir", [sh])])]
                except Exception:  # noqa: BLE001
                    h_dir = [0.0, 0.0, -1.0]
                bl = sh.BottomLimit
                limit_mode = int(bl.LimitMode)
                is_through = limit_mode == 2
                hid = _slug_id(sh_name, "hole", i, used_ids)
                hnode: dict[str, Any] = {
                    "id": hid,
                    "type": "hole",
                    "diameter": _round_m(mm_to_m(diam_mm)),
                    "point": _round_vec_m(origin_mm),
                    "axis": h_dir,
                }
                if is_through:
                    hnode["through"] = True
                else:
                    hnode["depth"] = _round_m(mm_to_m(float(bl.Dimension.Value)))
                nodes.append(hnode)
                catia_name_to_node_id[sh_name] = hid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "HOLE_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "VarRadEdgeFillet":
            try:
                anchors, f_warns = _read_edge_anchors_m(app, spa, sh.EdgesToFillet)
                warnings.extend(f_warns)
                if not anchors:
                    gaps.append({
                        "code": "VAR_FILLET_NO_ANCHOR",
                        "feature": sh_name,
                        "message": "Could not extract geometric edge anchors for variable fillet.",
                    })
                    continue
                cps: list[dict[str, Any]] = []
                iv = sh.ImposedVertices
                for k in range(1, int(iv.Count) + 1):
                    vref = iv.Item(k)
                    r_mm = float(sh.ImposedVertexRadius(vref).Value)
                    pt_mm = [float(x) for x in _vb_eval(app, "cx_point", [spa.GetMeasurable(vref)])]
                    cps.append({
                        "radius": _round_m(mm_to_m(r_mm)),
                        "point": _round_vec_m(pt_mm),
                    })
                if len(cps) < 2:
                    gaps.append({
                        "code": "VAR_FILLET_TOO_FEW_POINTS",
                        "feature": sh_name,
                        "message": f"Expected >=2 imposed vertices, got {len(cps)}.",
                    })
                    continue
                schema_version = "crosscad-ir/1.2"
                vfid = _slug_id(sh_name, "var_fillet", i, used_ids)
                nodes.append({
                    "id": vfid,
                    "type": "var_fillet",
                    "edges": anchors,
                    "control_points": cps,
                })
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "VAR_FILLET_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "RectPattern":
            try:
                rep1 = sh.FirstDirectionRepartition
                count1 = int(rep1.InstancesCount.Value)
                spacing1_mm = float(rep1.Spacing.Value)
                item_name = str(sh.ItemToCopy.Name)
                feat_ref = catia_name_to_node_id.get(item_name, item_name)
                try:
                    d1_vec = [float(x) for x in _vb_eval(app, "cx_rp_d1", [sh])]
                    d1 = _vec_to_cardinal_axis(d1_vec, allow_neg=True)
                except Exception:  # noqa: BLE001
                    d1 = "x"
                pid = _slug_id(sh_name, "lpat", i, used_ids)
                pnode: dict[str, Any] = {
                    "id": pid,
                    "type": "linear_pattern",
                    "feature": feat_ref,
                    "direction": d1,
                    "count": count1,
                    "spacing": _round_m(mm_to_m(spacing1_mm)),
                }
                try:
                    rep2 = sh.SecondDirectionRepartition
                    count2 = int(rep2.InstancesCount.Value)
                    if count2 > 1:
                        pnode["count2"] = count2
                        pnode["spacing2"] = _round_m(mm_to_m(float(rep2.Spacing.Value)))
                        try:
                            d2_vec = [float(x) for x in _vb_eval(app, "cx_rp_d2", [sh])]
                            pnode["direction2"] = _vec_to_cardinal_axis(d2_vec, allow_neg=True)
                        except Exception:  # noqa: BLE001
                            pass
                except Exception:  # noqa: BLE001
                    pass
                nodes.append(pnode)
                catia_name_to_node_id[sh_name] = pid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "RECT_PATTERN_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "CircPattern":
            try:
                arep = sh.AngularRepartition
                count = int(arep.InstancesCount.Value)
                step_deg = float(arep.AngularSpacing.Value)
                item_name = str(sh.ItemToCopy.Name)
                feat_ref = catia_name_to_node_id.get(item_name, item_name)
                ax_key = "z"
                try:
                    hb = part.HybridBodies.Item("PatternAxis")
                    for j in range(1, int(hb.HybridShapes.Count) + 1):
                        hs = hb.HybridShapes.Item(j)
                        hs_name = str(getattr(hs, "Name", "")).upper()
                        if "PATTERN_AXIS" in hs_name or "PATTERNAXIS" in hs_name:
                            dvec = [float(x) for x in _vb_eval(app, "cx_dir", [spa.GetMeasurable(part.CreateReferenceFromObject(hs))])]
                            ax_key = _vec_to_cardinal_axis(dvec, allow_neg=False)
                except Exception:  # noqa: BLE001
                    pass
                total_deg = step_deg * count if abs(step_deg * count - 360.0) <= 1e-3 else step_deg * max(1, count - 1)
                pid = _slug_id(sh_name, "cpat", i, used_ids)
                nodes.append({
                    "id": pid,
                    "type": "circular_pattern",
                    "feature": feat_ref,
                    "axis": {"datums": _AXIS_TO_DATUM_PAIR.get(ax_key, ["top", "right"])},
                    "count": count,
                    "angle_deg": round(min(360.0, max(1e-6, total_deg)), 6),
                })
                catia_name_to_node_id[sh_name] = pid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "CIRC_PATTERN_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Mirror":
            try:
                plane_datum = "right"
                try:
                    mp = sh.MirroringPlane
                    pinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [spa.GetMeasurable(mp)])]
                    if len(pinfo) >= 9:
                        pn = _norm(_cross(pinfo[3:6], pinfo[6:9]))
                        ax = _vec_to_cardinal_axis(pn, allow_neg=False)
                        plane_datum = {"x": "right", "y": "top", "z": "front"}.get(ax, "right")
                except Exception:  # noqa: BLE001
                    mp_name = str(getattr(sh.MirroringPlane, "DisplayName", "") or "").lower()
                    if "xy" in mp_name:
                        plane_datum = "front"
                    elif "zx" in mp_name or "xz" in mp_name:
                        plane_datum = "top"
                mid = _slug_id(sh_name, "mirror", i, used_ids)
                earlier_ids = list(catia_name_to_node_id.values())
                mirror_node: dict[str, Any] = {
                    "id": mid,
                    "type": "mirror",
                    "plane": plane_datum,
                    "features": [earlier_ids[-1]] if earlier_ids else [],
                }
                nodes.append(mirror_node)
                catia_name_to_node_id[sh_name] = mid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "MIRROR_READ_FAILED", "feature": sh_name, "message": str(exc)})

        else:
            gaps.append({
                "code": "UNSUPPORTED_CATIA_FEATURE",
                "feature": sh_name,
                "message": f"Feature type {vb_type!r} is not yet exported to CrossCAD-IR Layer 1.",
            })

    if not nodes:
        raise CodedError(
            "No exportable PartBody features found in active CATPart.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )

    graph: dict[str, Any] = {
        "schema_version": schema_version,
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": nodes,
    }
    if used_ext:
        graph["extensions_used"] = ["catia"]

    rep = cx_validate(graph)
    if rep.errors:
        raise CodedError(
            f"Exported CrossCAD-IR failed validation ({len(rep.errors)} error(s)): {rep.errors[0].get('message')}",
            code="EXPORT_INVALID_IR",
            stage="validate",
            modified=False,
        )

    baseline = _build_baseline_from_tools(tool_router) if include_baseline else None
    written_files: list[str] = []
    if output_path_arg:
        out_path = Path(str(output_path_arg)).expanduser().resolve()
        if out_format == "package":
            out_path.mkdir(parents=True, exist_ok=True)
            ir_file = out_path / "model.ir.json"
            ir_file.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(ir_file))
            if baseline is not None:
                b_file = out_path / "baseline.json"
                b_file.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_files.append(str(b_file))
            manifest = {
                "package_schema": "crosscad-package/1",
                "schema_version": schema_version,
                "source_cad": "catia",
                "ir_file": "model.ir.json",
                "baseline_file": "baseline.json" if baseline is not None else None,
                "node_count": len(nodes),
                "gaps": gaps,
            }
            m_file = out_path / "manifest.json"
            m_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(m_file))
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written_files.append(str(out_path))
            if baseline is not None:
                name = out_path.name
                b_file = out_path.with_name(
                    name[: -len(".ir.json")] + ".baseline.json"
                    if name.endswith(".ir.json")
                    else out_path.stem + ".baseline.json"
                )
                b_file.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                written_files.append(str(b_file))

    return success_result(
        "catia_export_ir",
        f"Exported {len(nodes)} CrossCAD-IR node(s) (schema={schema_version}, gaps={len(gaps)}).",
        data={
            "ir": graph,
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
