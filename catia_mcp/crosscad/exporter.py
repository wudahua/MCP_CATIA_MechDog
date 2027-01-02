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

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from crosscad_ir import (
    validate as cx_validate,
    verify_export as cx_verify_export,
    verify_package as cx_verify_package,
)

from catia_mcp.crosscad.baseline import catia_inertia_to_baseline
from catia_mcp.crosscad.open_sheet import (
    build_open_sheet_baseline,
    count_solid_features,
    measure_hybrid_shape_tight_bbox_mm,
)
from catia_mcp.crosscad.sketch_intent import extract_sketch_intent_from_catia
from catia_mcp.crosscad.units import _cross, _dot, _norm, deg_to_rad, mm_to_m, vec_mm_to_m
from catia_mcp.results import CodedError, success_result
from catia_mcp.sketch_frames import read_absolute_axes
from catia_mcp.topo_search import nls_of, search_topology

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
    "Public Function cx_cog(m)\n"
    "    Dim c(2)\n"
    "    m.GetCOG c\n"
    "    cx_cog = c\n"
    "End Function\n"
    "Public Function cx_param_ext(c)\n"
    "    Dim a(1)\n"
    "    c.GetParamExtents a\n"
    "    cx_param_ext = a\n"
    "End Function\n"
    "Public Function cx_pt_at(c, t)\n"
    "    Dim p(1)\n"
    "    c.GetPointAtParam t, p\n"
    "    cx_pt_at = p\n"
    "End Function\n"
    "Public Function cx_el_center(e)\n"
    "    Dim o(1)\n"
    "    e.GetCenter o\n"
    "    cx_el_center = o\n"
    "End Function\n"
    "Public Function cx_el_major(e)\n"
    "    Dim o(1)\n"
    "    e.GetMajorAxis o\n"
    "    cx_el_major = o\n"
    "End Function\n"
    "Public Function cx_loft_sec(h, idx)\n"
    "    On Error Resume Next\n"
    "    Dim r, o, pt\n"
    "    Set r = Nothing\n"
    "    h.GetSectionFromLoft idx, r, o, pt\n"
    "    If Err.Number <> 0 Or r Is Nothing Then\n"
    "        cx_loft_sec = \"\"\n"
    "    Else\n"
    "        cx_loft_sec = r.DisplayName\n"
    "    End If\n"
    "End Function\n"
    "Public Function cx_draft_pull(dom)\n"
    "    Dim d(2)\n"
    "    dom.GetPullingDirection d\n"
    "    cx_draft_pull = d\n"
    "End Function\n"
    "Public Function cx_is_centerline(sk, g)\n"
    "    On Error Resume Next\n"
    "    Dim cl\n"
    "    Set cl = Nothing\n"
    "    Set cl = sk.CenterLine\n"
    "    If Err.Number <> 0 Or cl Is Nothing Then\n"
    "        Err.Clear\n"
    "        cx_is_centerline = False\n"
    "    ElseIf cl Is g Then\n"
    "        cx_is_centerline = True\n"
    "    Else\n"
    "        cx_is_centerline = (Len(cl.Name) > 0 And cl.Name = g.Name)\n"
    "    End If\n"
    "End Function\n"
    "Public Function cx_centerline_pts(sk)\n"
    "    On Error Resume Next\n"
    "    Dim cl, p1(1), p2(1), out(3)\n"
    "    Set cl = Nothing\n"
    "    Set cl = sk.CenterLine\n"
    "    If Err.Number <> 0 Or cl Is Nothing Then\n"
    "        Err.Clear\n"
    "        cx_centerline_pts = Array()\n"
    "        Exit Function\n"
    "    End If\n"
    "    cl.StartPoint.GetCoordinates p1\n"
    "    cl.EndPoint.GetCoordinates p2\n"
    "    If Err.Number <> 0 Then\n"
    "        Err.Clear\n"
    "        cx_centerline_pts = Array()\n"
    "        Exit Function\n"
    "    End If\n"
    "    out(0) = p1(0): out(1) = p1(1): out(2) = p2(0): out(3) = p2(1)\n"
    "    cx_centerline_pts = out\n"
    "End Function\n"
)


def _extract_brp_key(display_name: str) -> str | None:
    """Extract the balanced ``Brp:(...)`` core identifier from a CATIA BRep name."""
    idx = display_name.find("Face:(")
    if idx < 0:
        idx = display_name.find("Brp:(")
    else:
        idx += len("Face:(")
    if idx < 0 or not display_name[idx:].startswith("Brp:("):
        return None
    depth = 0
    for pos in range(idx, len(display_name)):
        ch = display_name[pos]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return display_name[idx : pos + 1]
    return None


def _project_point_onto_plane(
    pt: list[float] | tuple[float, ...],
    plane_origin: list[float] | tuple[float, ...],
    plane_normal: list[float] | tuple[float, ...],
) -> list[float]:
    """Orthogonally project 3D point ``pt`` onto ``(plane_origin, plane_normal)``."""
    if len(pt) < 3 or len(plane_origin) < 3 or len(plane_normal) < 3:
        return [float(c) for c in pt[:3]]
    nx, ny, nz = float(plane_normal[0]), float(plane_normal[1]), float(plane_normal[2])
    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nlen <= 1e-12:
        return [float(pt[0]), float(pt[1]), float(pt[2])]
    ux, uy, uz = nx / nlen, ny / nlen, nz / nlen
    dx = float(pt[0]) - float(plane_origin[0])
    dy = float(pt[1]) - float(plane_origin[1])
    dz = float(pt[2]) - float(plane_origin[2])
    dist = dx * ux + dy * uy + dz * uz
    return [
        float(pt[0]) - dist * ux,
        float(pt[1]) - dist * uy,
        float(pt[2]) - dist * uz,
    ]


def _collect_predraft_faces_by_brp(
    app: Any,
    doc: Any,
    part: Any,
    spa: Any,
    owner_body: Any,
    draft_shape: Any,
    prev_shape: Any | None,
    *,
    is_last_shape: bool = True,
) -> dict[str, tuple[list[float], list[float]]]:
    """Read pre-draft planar face centroids (mm) and normals keyed by BRep ``Brp:(...)``.

    ``Draft.FacesToDraft`` returns MF BRep selecting references whose
    ``SPAWorkbench.GetMeasurable(...).GetCOG`` reports ``plane_origin`` (with
    ``Area == 0``) on CATIA V5-6R2020. Temporarily deactivating ``draft_shape``
    (and rolling ``InWorkObject`` back to ``prev_shape``) exposes the exact
    pre-draft BRep faces before restoring everything unconditionally in ``finally``.
    """
    result: dict[str, tuple[list[float], list[float]]] = {}
    orig_iwo = part.InWorkObject
    sel = doc.Selection
    inactivated = False
    try:
        was_inactive = False
        try:
            was_inactive = bool(part.IsInactive(draft_shape))
        except Exception:  # noqa: BLE001
            was_inactive = False
        if not was_inactive:
            try:
                part.Inactivate(draft_shape)
                inactivated = True
            except Exception:  # noqa: BLE001
                inactivated = False
        if prev_shape is not None:
            part.InWorkObject = prev_shape
            if not is_last_shape:
                part.UpdateObject(prev_shape)
            else:
                part.Update()
        elif inactivated:
            part.Update()
        sel.Clear()
        sel.Add(owner_body)
        search_topology(sel, "Face")
        for idx in range(1, int(sel.Count) + 1):
            item = sel.Item(idx)
            fref = item.Reference
            fname = nls_of(item) or str(getattr(fref, "DisplayName", "") or "")
            if fname.startswith(("Selection_Border", "Selection_Wire")):
                continue
            key = _extract_brp_key(fname)
            if not key:
                continue
            try:
                fm = spa.GetMeasurable(fref)
                cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [fm])]
                fpinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [fm])]
                f_norm = _norm(_cross(fpinfo[3:6], fpinfo[6:9])) if len(fpinfo) >= 9 else [0.0, 0.0, 0.0]
                result[key] = (cog_mm, f_norm)
            except Exception:  # noqa: BLE001
                continue
    finally:
        try:
            sel.Clear()
        except Exception:  # noqa: BLE001
            pass
        if inactivated:
            try:
                part.Activate(draft_shape)
            except Exception:  # noqa: BLE001
                pass
        part.InWorkObject = orig_iwo
        part.Update()
    return result


SUPPORTED_EXPORT_SCHEMA_VERSIONS: tuple[str, ...] = (
    "crosscad-ir/1.0",
    "crosscad-ir/1.1",
    "crosscad-ir/1.2",
    "crosscad-ir/1.3",
    "crosscad-ir/1.4",
)
_SCHEMA_VERSION_RANK: dict[str, int] = {
    v: i for i, v in enumerate(SUPPORTED_EXPORT_SCHEMA_VERSIONS)
}


def _bump_schema_version(ctx: dict[str, Any], min_version: str) -> str:
    """Monotonically raise ``ctx['schema_version']`` without ever downgrading."""
    cur = str(ctx.get("schema_version") or "crosscad-ir/1.1")
    if _SCHEMA_VERSION_RANK.get(min_version, -1) > _SCHEMA_VERSION_RANK.get(cur, -1):
        ctx["schema_version"] = min_version
        return min_version
    return cur


def _supports_profile_13() -> bool:
    try:
        import crosscad_ir.profiles as cx_profiles

        return "1.3" in getattr(cx_profiles, "PROFILES_SUPPORTED", ())
    except Exception:  # noqa: BLE001
        return False


def _supports_profile_14() -> bool:
    try:
        import crosscad_ir.profiles as cx_profiles

        return "1.4" in getattr(cx_profiles, "PROFILES_SUPPORTED", ())
    except Exception:  # noqa: BLE001
        return False


def _export_gsd_curve_cached(app: Any, part: Any, spa: Any, curve_obj: Any, ctx: dict[str, Any]) -> str | None:
    """Export a GSD curve (``HybridShapeCircleCtrRad`` or ``Sketch``) once and cache its node ID."""
    from catia_mcp.crosscad.v14_export import export_gsd_driving_circle

    cname = str(getattr(curve_obj, "Name", "") or "").strip()
    cache: dict[str, str] = ctx.setdefault("gsd_curve_name_to_id", {})
    if cname and cname in cache:
        return cache[cname]
    if hasattr(curve_obj, "GeometricElements"):
        sk_id, _ = _export_sketch_node(app, curve_obj, 880 + len(cache), ctx, force_new=False)
        if sk_id and cname:
            cache[cname] = sk_id
        return sk_id
    try:
        tn = str(_vb_eval(app, "cx_typename", [curve_obj]) or "")
    except Exception:  # noqa: BLE001
        return None
    if tn == "HybridShapeCircleCtrRad" and _supports_profile_14():
        nid = _slug_id(cname, "sk_path", 880 + len(cache), ctx["used_ids"])
        node = export_gsd_driving_circle(app, part, spa, curve_obj, nid, _classify_sketch_ref)
        ctx["nodes"].append(node)
        ctx.setdefault("sketch_frames", {})[nid] = node["frame"]
        ctx["name_to_node_id"][cname] = nid
        if cname:
            cache[cname] = nid
        _bump_schema_version(ctx, "crosscad-ir/1.4")
        return nid
    return None


def _build_draft_node(
    nid: str,
    angle_deg: float,
    pull_vec: list[float] | tuple[float, ...],
    neutral_plane: dict[str, Any],
    faces: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a normalized Profile 1.3 ``draft`` node (strictly positive angle in rad)."""
    if len(pull_vec) < 3:
        raise CodedError(
            f"Draft {nid!r} pulling direction has fewer than 3 components.",
            code="DRAFT_INVALID_PULL_DIR",
            stage="export",
            modified=False,
        )
    pv = [float(pull_vec[0]), float(pull_vec[1]), float(pull_vec[2])]
    pnorm = math.sqrt(sum(c * c for c in pv))
    if pnorm <= 1e-9:
        raise CodedError(
            f"Draft {nid!r} pulling direction is zero-length.",
            code="DRAFT_INVALID_PULL_DIR",
            stage="export",
            modified=False,
        )
    p_unit = [c / pnorm for c in pv]
    ang = float(angle_deg)
    if ang < 0.0:
        ang = abs(ang)
        p_unit = [-c for c in p_unit]
    angle_rad = deg_to_rad(ang)
    if not (0.0 < angle_rad < (math.pi * 0.5)):
        raise CodedError(
            f"Draft {nid!r} angle {ang} deg is outside (0, 90).",
            code="DRAFT_INVALID_ANGLE",
            stage="export",
            modified=False,
        )
    if not faces:
        raise CodedError(
            f"Draft {nid!r} has no drafted face anchors.",
            code="DRAFT_NO_FACES",
            stage="export",
            modified=False,
        )
    return {
        "id": nid,
        "type": "draft",
        "neutral_plane": neutral_plane,
        "pull_direction": _round_dir(p_unit),
        "angle": _round_m(angle_rad),
        "faces": faces,
    }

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
    out = round(float(val), 9)
    return 0.0 if out == 0.0 else out


def _round_vec_m(vec_mm: list[float] | tuple[float, ...]) -> list[float]:
    return [_round_m(x) for x in vec_mm_to_m(vec_mm)]


def _round_dir(vec: list[float] | tuple[float, ...]) -> list[float]:
    n = _norm(vec)
    return [_round_m(x) for x in n]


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


def _is_sketch_centerline(app: Any, sketch: Any, geom: Any) -> bool:
    """Return True when ``geom`` is ``sketch.CenterLine`` (revolution axis, not profile)."""
    try:
        return bool(_vb_eval(app, "cx_is_centerline", [sketch, geom]))
    except Exception:  # noqa: BLE001
        pass
    try:
        cl = getattr(sketch, "CenterLine", None)
        if cl is None:
            return False
        if geom is cl:
            return True
        cl_name = str(getattr(cl, "Name", "") or "")
        g_name = str(getattr(geom, "Name", "") or "")
        return bool(cl_name and g_name and cl_name == g_name)
    except Exception:  # noqa: BLE001
        return False


def _read_sketch_centerline_axis_m(app: Any, sketch: Any) -> dict[str, float] | None:
    """Read ``sketch.CenterLine`` endpoints as a 2D axis dict in meters, or None."""
    pts: list[float] | None = None
    try:
        raw = _vb_eval(app, "cx_centerline_pts", [sketch])
        if raw is not None and len(raw) >= 4:
            pts = [float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])]
    except Exception:  # noqa: BLE001
        pts = None
    if pts is None:
        try:
            cl = getattr(sketch, "CenterLine", None)
            if cl is not None:
                sp = [float(x) for x in _vb_eval(app, "cx_pt2d", [cl.StartPoint])]
                ep = [float(x) for x in _vb_eval(app, "cx_pt2d", [cl.EndPoint])]
                if len(sp) >= 2 and len(ep) >= 2:
                    pts = [sp[0], sp[1], ep[0], ep[1]]
        except Exception:  # noqa: BLE001
            pts = None
    if not pts:
        return None
    x1, y1, x2, y2 = (_round_m(mm_to_m(v)) for v in pts)
    if math.hypot(x2 - x1, y2 - y1) <= 1e-9:
        return None
    return {"x1": x1, "y1": y1, "x2": x2, "y2": y2}


def _read_sketch_profile_m(
    app: Any,
    sketch: Any,
    *,
    preserve_lines: bool = False,
    record_out: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract 2D profile entities from ``sketch.GeometricElements`` via CATScript."""
    warnings: list[dict[str, Any]] = []
    lines_mm: list[tuple[list[float], list[float]]] = []
    line_objs: list[Any] = []
    others: list[dict[str, Any]] = []
    other_objs: list[tuple[str, Any]] = []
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
            if _is_sketch_centerline(app, sketch, g):
                continue
            try:
                sp = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.StartPoint])]
                ep = [float(x) for x in _vb_eval(app, "cx_pt2d", [g.EndPoint])]
                lines_mm.append((sp, ep))
                line_objs.append(g)
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Line2D read failed: {exc}"})
        elif gtn == "Circle2D":
            try:
                t0, t1 = [float(x) for x in _vb_eval(app, "cx_param_ext", [g])]
                span = abs(t1 - t0)
                if span < 2.0 * math.pi - 1e-4 and span > 1e-6:
                    p0 = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, t0])]
                    pm = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, 0.5 * (t0 + t1)])]
                    p1 = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, t1])]
                    others.append({
                        "kind": "arc_3point",
                        "x1": _round_m(mm_to_m(p0[0])),
                        "y1": _round_m(mm_to_m(p0[1])),
                        "xm": _round_m(mm_to_m(pm[0])),
                        "ym": _round_m(mm_to_m(pm[1])),
                        "x2": _round_m(mm_to_m(p1[0])),
                        "y2": _round_m(mm_to_m(p1[1])),
                    })
                    other_objs.append(("arc_3point", g))
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                cx, cy, rad = [float(x) for x in _vb_eval(app, "cx_circ2d", [g])]
                others.append({
                    "kind": "circle",
                    "cx": _round_m(mm_to_m(cx)),
                    "cy": _round_m(mm_to_m(cy)),
                    "radius": _round_m(mm_to_m(rad)),
                })
                other_objs.append(("circle", g))
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Circle2D read failed: {exc}"})
        elif gtn == "Ellipse2D":
            try:
                cx, cy = [float(x) for x in _vb_eval(app, "cx_el_center", [g])]
                mx, my = [float(x) for x in _vb_eval(app, "cx_el_major", [g])]
                mn = math.hypot(mx, my)
                if mn > 1e-12:
                    mx, my = mx / mn, my / mn
                else:
                    mx, my = 1.0, 0.0
                maj_r = float(g.MajorRadius)
                min_r = float(g.MinorRadius)
                # Canonical D3 ellipse: center + major endpoint (x1, y1) + minor endpoint (x2, y2)
                others.append({
                    "kind": "ellipse",
                    "cx": _round_m(mm_to_m(cx)),
                    "cy": _round_m(mm_to_m(cy)),
                    "x1": _round_m(mm_to_m(cx + mx * maj_r)),
                    "y1": _round_m(mm_to_m(cy + my * maj_r)),
                    "x2": _round_m(mm_to_m(cx - my * min_r)),
                    "y2": _round_m(mm_to_m(cy + mx * min_r)),
                })
                other_objs.append(("ellipse", g))
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Ellipse2D read failed: {exc}"})
        elif gtn == "Spline2D":
            try:
                t0, t1 = [float(x) for x in _vb_eval(app, "cx_param_ext", [g])]
                n_seg = 48
                flat: list[float] = []
                pts_mm: list[list[float]] = []
                for k in range(n_seg + 1):
                    tk = t0 + (t1 - t0) * (k / n_seg)
                    px, py = [float(x) for x in _vb_eval(app, "cx_pt_at", [g, tk])]
                    pts_mm.append([px, py])
                    flat.append(_round_m(mm_to_m(px)))
                    flat.append(_round_m(mm_to_m(py)))
                is_closed = math.hypot(pts_mm[0][0] - pts_mm[-1][0], pts_mm[0][1] - pts_mm[-1][1]) <= 1e-3
                if is_closed and len(flat) >= 8:
                    # Drop the repeated closing point; catia_sketch_spline(..., closed=True)
                    # appends control[0] itself when building the closed spline.
                    flat = flat[:-2]
                sp_ent: dict[str, Any] = {"kind": "spline", "points": flat}
                if is_closed:
                    sp_ent["closed"] = True
                others.append(sp_ent)
                other_objs.append(("spline", g))
            except Exception as exc:  # noqa: BLE001
                warnings.append({"code": "SKETCH_ENTITY_UNREADABLE", "message": f"Spline2D read failed: {exc}"})
        else:
            warnings.append({"code": "SKETCH_ENTITY_SKIPPED", "message": f"Unsupported sketch entity {gtn!r}."})

    entities: list[dict[str, Any]] = []
    rect = _detect_axis_aligned_rectangle(lines_mm) if (not others and not preserve_lines) else None
    if rect is not None:
        entities.append(rect)
    else:
        for li, (sp, ep) in enumerate(lines_mm):
            entities.append({
                "kind": "line",
                "x1": _round_m(mm_to_m(sp[0])),
                "y1": _round_m(mm_to_m(sp[1])),
                "x2": _round_m(mm_to_m(ep[0])),
                "y2": _round_m(mm_to_m(ep[1])),
            })
            if record_out is not None:
                lobj = line_objs[li]
                rec: dict[str, Any] = {"profile_idx": len(entities) - 1, "curve_name": str(getattr(lobj, "Name", "") or "")}
                try:
                    rec["start_name"] = str(getattr(lobj.StartPoint, "Name", "") or "")
                    rec["end_name"] = str(getattr(lobj.EndPoint, "Name", "") or "")
                except Exception:  # noqa: BLE001
                    pass
                record_out.append(rec)
    base_idx = len(entities)
    entities.extend(others)
    if record_out is not None:
        for oi, (okind, oobj) in enumerate(other_objs):
            rec = {"profile_idx": base_idx + oi, "curve_name": str(getattr(oobj, "Name", "") or "")}
            if okind in ("circle", "arc_3point"):
                try:
                    rec["center_name"] = str(getattr(oobj.CenterPoint, "Name", "") or "")
                except Exception:  # noqa: BLE001
                    pass
            if okind == "arc_3point":
                try:
                    rec["start_name"] = str(getattr(oobj.StartPoint, "Name", "") or "")
                    rec["end_name"] = str(getattr(oobj.EndPoint, "Name", "") or "")
                except Exception:  # noqa: BLE001
                    pass
            record_out.append(rec)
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


def _build_baseline_from_tools(tool_router: dict[str, Any] | None, part: Any = None) -> dict[str, Any] | None:
    in_res = _invoke_tool(tool_router, "catia_get_inertia", {})
    if not in_res or not in_res.get("ok", True):
        return None
    inertia = in_res.get("data") or {}
    if inertia.get("volume_mm3") is None or inertia.get("area_mm2") is None:
        return None
    from catia_mcp.crosscad.executor import _measure_tight_bbox_mm

    tight_bbox = _measure_tight_bbox_mm(tool_router or {}, part=part) if tool_router else None
    return catia_inertia_to_baseline(inertia, tight_bbox_mm=tight_bbox, source_cad="catia")


_BOOLEAN_TYPE_MAP = {
    "Add": "add",
    "Assemble": "add",
    "Remove": "subtract",
    "Intersect": "common",
}


def _export_sketch_node(
    app: Any,
    sk: Any,
    fallback_idx: int,
    ctx: dict[str, Any],
    *,
    force_new: bool = False,
) -> tuple[str | None, str | None]:
    sk_name = str(getattr(sk, "Name", f"sk_{fallback_idx}"))
    if not force_new and sk_name in ctx["sketch_name_to_id"]:
        return ctx["sketch_name_to_id"][sk_name], None
    axes_list = read_absolute_axes(app, [sk])
    if not axes_list:
        return None, f"Sketch {sk_name!r} GetAbsoluteAxisData failed."
    origin_mm, u_raw, v_raw = axes_list[0]
    origin_m = _round_vec_m(origin_mm)
    xdir = _round_dir(u_raw)
    ydir = _round_dir(v_raw)
    csts_col = getattr(sk, "Constraints", None)
    has_csts = False
    try:
        has_csts = csts_col is not None and int(csts_col.Count) > 0
    except Exception:  # noqa: BLE001
        has_csts = False
    entity_records: list[dict[str, Any]] = []
    entities, sk_warns = _read_sketch_profile_m(
        app, sk, preserve_lines=has_csts, record_out=entity_records if has_csts else None
    )
    ctx["warnings"].extend(sk_warns)
    if not entities:
        return None, f"Sketch {sk_name!r} yielded no exportable 2D profile entities."
    sk_id = _slug_id(sk_name, "sk", fallback_idx, ctx["used_ids"])
    sk_node: dict[str, Any] = {
        "id": sk_id,
        "type": "sketch",
        "ref": _classify_sketch_ref(origin_m, xdir, ydir),
        "frame": {"origin": origin_m, "xdir": xdir, "ydir": ydir},
        "profile": entities,
    }
    if has_csts and entity_records:
        try:
            intent_fields = extract_sketch_intent_from_catia(app, sk, entities, entity_records)
            if intent_fields:
                sk_node.update(intent_fields)
        except Exception as exc:  # noqa: BLE001
            ctx["warnings"].append({
                "code": "SKETCH_INTENT_EXPORT_FAILED",
                "node_id": sk_id,
                "message": f"Sketch constraint export failed on {sk_name!r}: {exc}",
            })
    ctx["nodes"].append(sk_node)
    ctx["sketch_name_to_id"][sk_name] = sk_id
    ctx.setdefault("sketch_frames", {})[sk_id] = {
        "origin": origin_m,
        "xdir": xdir,
        "ydir": ydir,
    }
    return sk_id, None


def _classify_thick_surface_sides(
    top_mm: float,
    bot_mm: float,
    off_side: int,
) -> tuple[str | None, float, str | None]:
    """Map CATIA ``ThickSurface`` offsets (mm) and ``OffsetSide`` to Profile 1.3 ``thicken``."""
    top = float(top_mm)
    bot = float(bot_mm)
    has_top = top > 1e-6
    has_bot = bot > 1e-6
    if has_top and has_bot:
        if abs(top - bot) <= 1e-4:
            return "both", top, None
        return None, 0.0, "THICK_SURFACE_ASYMMETRIC_UNSUPPORTED"
    if has_top:
        return ("side1" if int(off_side) == 0 else "side2"), top, None
    if has_bot:
        return ("side2" if int(off_side) == 0 else "side1"), bot, None
    return None, 0.0, "THICK_SURFACE_ZERO_THICKNESS"


def _build_mirror_export_node(
    mid: str,
    plane_datum: str,
    earlier_ids: list[str],
    schema_version: str,
) -> dict[str, Any]:
    """Build Profile 1.3 ``mirror_body`` or legacy ``mirror`` node for whole-body CATIA Mirror."""
    if (
        _SCHEMA_VERSION_RANK.get(str(schema_version), -1) >= _SCHEMA_VERSION_RANK["crosscad-ir/1.3"]
        and earlier_ids
    ):
        return {
            "id": mid,
            "type": "mirror_body",
            "plane": {"datum": plane_datum},
            "bodies": [earlier_ids[-1]],
            "merge_solids": True,
        }
    return {
        "id": mid,
        "type": "mirror",
        "plane": plane_datum,
        "features": [earlier_ids[-1]] if earlier_ids else [],
    }


def _find_loft_hybridshape(body: Any, sh_name: str) -> Any | None:
    try:
        return body.HybridShapes.Item(sh_name)
    except Exception:  # noqa: BLE001
        return None


def _export_body_shapes(
    app: Any,
    part: Any,
    spa: Any,
    owner_body: Any,
    ctx: dict[str, Any],
    *,
    is_tool_body: bool = False,
) -> str | None:
    """Export all shapes of ``owner_body`` into ``ctx['nodes']``, returning the last body node ID."""
    shapes = owner_body.Shapes
    nodes: list[dict[str, Any]] = ctx["nodes"]
    warnings: list[dict[str, Any]] = ctx["warnings"]
    gaps: list[dict[str, Any]] = ctx["gaps"]
    used_ids: set[str] = ctx["used_ids"]
    catia_name_to_node_id: dict[str, str] = ctx["name_to_node_id"]
    last_body_node_id: str | None = None

    for i in range(1, int(shapes.Count) + 1):
        sh = shapes.Item(i)
        sh_name = str(getattr(sh, "Name", f"feat_{i}"))
        try:
            vb_type = str(_vb_eval(app, "cx_typename", [sh]))
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "FEATURE_TYPE_UNREADABLE", "feature": sh_name, "message": str(exc)})
            continue

        if vb_type in ("Pad", "Pocket"):
            sk_obj = None
            sk_err = None
            try:
                sk_obj = sh.Sketch
            except Exception as exc:  # noqa: BLE001 - PadFromRef/PocketFromRef fails .Sketch on B30
                sk_err = str(exc)

            sk_id: str | None = None
            from_ref_reversed: bool | None = None
            if sk_obj is not None:
                sk_id, sk_err = _export_sketch_node(app, sk_obj, i, ctx, force_new=True)
            elif _supports_profile_14():
                from catia_mcp.crosscad.v14_export import (
                    _vb as _v14_vb,
                    export_gsd_attached_wire,
                    find_closed_gsd_wire_for_extrude,
                )

                used_wires: set[str] = ctx.setdefault("used_gsd_wires", set())
                matched = find_closed_gsd_wire_for_extrude(app, part, spa, sh, used_wires)
                if matched is not None:
                    wire_obj, wire_normal = matched
                    wname = str(getattr(wire_obj, "Name", "") or f"wire_{i}")
                    wid = _slug_id(wname, "sk_att", i, used_ids)
                    att = export_gsd_attached_wire(
                        app, part, spa, wire_obj, wid,
                        lambda co: _export_gsd_curve_cached(app, part, spa, co, ctx),
                    )
                    if att is not None:
                        att_node, _ = att
                        nodes.append(att_node)
                        ctx.setdefault("sketch_frames", {})[wid] = att_node["frame"]
                        catia_name_to_node_id[wname] = wid
                        used_wires.add(wname)
                        sk_id = wid
                        _bump_schema_version(ctx, "crosscad-ir/1.4")
                        try:
                            d_raw = _v14_vb(app, "v14_ext_dir", [sh])
                            d_unit = _norm([float(x) for x in d_raw])
                            dir_ori_ref = int(getattr(sh, "DirectionOrientation", 0))
                            eff_dot = _dot(d_unit, wire_normal) * (-1.0 if dir_ori_ref != 0 else 1.0)
                            from_ref_reversed = eff_dot < 0.0
                        except Exception:  # noqa: BLE001
                            from_ref_reversed = None
            if sk_id is None:
                gaps.append({
                    "code": "SKETCH_EMPTY_PROFILE" if "entities" in (sk_err or "") else "SKETCH_FRAME_UNREADABLE",
                    "feature": sh_name,
                    "message": sk_err or "Failed to export sketch.",
                })
                continue

            fl = sh.FirstLimit
            limit_mode = int(fl.LimitMode)
            is_sym = bool(getattr(sh, "IsSymmetric", False))
            dir_ori = int(getattr(sh, "DirectionOrientation", 0))
            reversed_flag = (from_ref_reversed if from_ref_reversed is not None else (dir_ori != 0))
            sl_mode = 0
            dim2_mm = 0.0
            try:
                sl = getattr(sh, "SecondLimit", None)
                if sl is not None:
                    sl_mode = int(sl.LimitMode)
                    if sl_mode == 0:
                        dim2_mm = float(sl.Dimension.Value)
            except Exception:  # noqa: BLE001
                sl_mode = 0
                dim2_mm = 0.0
            override_depth_mm: float | None = None
            if not is_sym and limit_mode == 0 and sl_mode == 0 and dim2_mm > 1e-6:
                dim1_mm = float(fl.Dimension.Value)
                if dim1_mm > 1e-6 and abs(dim1_mm - dim2_mm) <= 1e-4:
                    end = "mid_plane"
                    override_depth_mm = dim1_mm + dim2_mm
                elif dim1_mm <= 1e-6:
                    end = "blind"
                    reversed_flag = not reversed_flag
                    override_depth_mm = dim2_mm
                else:
                    gaps.append({
                        "code": "EXTRUDE_ASYMMETRIC_SECOND_LIMIT",
                        "feature": sh_name,
                        "message": (
                            f"Asymmetric two-sided extrude (FirstLimit={dim1_mm:.4f} mm, "
                            f"SecondLimit={dim2_mm:.4f} mm) is not exported as single-depth blind."
                        ),
                    })
                    continue
            elif is_sym:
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
                if override_depth_mm is not None:
                    ext_node["depth"] = _round_m(mm_to_m(override_depth_mm))
                else:
                    dim_mm = float(fl.Dimension.Value)
                    ext_node["depth"] = _round_m(mm_to_m(dim_mm * (2.0 if is_sym else 1.0)))
            if is_tool_body:
                ext_node["merge_result"] = False
            nodes.append(ext_node)
            catia_name_to_node_id[sh_name] = ext_id
            last_body_node_id = ext_id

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
            fillet_node: dict[str, Any] = {
                "id": fid,
                "type": "fillet",
                "radius": _round_m(mm_to_m(radius_mm)),
                "edges": anchors,
            }
            try:
                if int(getattr(sh, "EdgePropagation", 0)) == 1:  # catTangencyFilletEdgePropagation
                    fillet_node["propagate_tangent"] = True
            except Exception:  # noqa: BLE001
                pass
            nodes.append(fillet_node)
            catia_name_to_node_id[sh_name] = fid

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
            ch_node: dict[str, Any] = {
                "id": cid,
                "type": "chamfer",
                "distance": _round_m(mm_to_m(len1_mm)),
                "edges": anchors,
            }
            try:
                ch_mode = int(getattr(sh, "Mode", 1))
            except Exception:  # noqa: BLE001
                ch_mode = 1
            if ch_mode == 0:  # catTwoLengthChamfer (catLengthLength)
                try:
                    len2_mm = float(sh.Length2.Value)
                    if len2_mm > 0.0 and abs(len2_mm - len1_mm) > 1e-6:
                        ch_node["distance2"] = _round_m(mm_to_m(len2_mm))
                except Exception:  # noqa: BLE001
                    pass
            else:  # catLengthAngleChamfer (mode == 1)
                try:
                    ang_deg = float(sh.Angle.Value)
                    if 0.0 < ang_deg < 90.0 and abs(ang_deg - 45.0) > 1e-6:
                        ch_node["angle"] = round(deg_to_rad(ang_deg), 9)
                except Exception:  # noqa: BLE001
                    pass
            try:
                if int(sh.Propagation) == 0:  # catTangencyChamfer (PartTypeLib.tlb: 0=tangency, 1=minimal)
                    ch_node["propagate_tangent"] = True
            except Exception:  # noqa: BLE001
                pass
            nodes.append(ch_node)
            catia_name_to_node_id[sh_name] = cid

        elif vb_type == "Shell":
            try:
                thk_mm = float(sh.InternalThickness.Value)
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "SHELL_READ_FAILED", "feature": sh_name, "message": str(exc)})
                continue
            sid = _slug_id(sh_name, "shell", i, used_ids)
            snode: dict[str, Any] = {
                "id": sid,
                "type": "shell",
                "thickness": _round_m(mm_to_m(thk_mm)),
            }
            remove_faces: list[dict[str, Any]] = []
            try:
                ftr = sh.FacesToRemove
                for k in range(1, int(ftr.Count) + 1):
                    fref = ftr.Item(k)
                    cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [spa.GetMeasurable(fref)])]
                    cog_m = _round_vec_m(cog_mm)
                    if all(abs(c) <= 1e-12 for c in cog_m):
                        warnings.append({
                            "code": "SHELL_FACE_ANCHOR_ZERO_SKIPPED",
                            "message": f"Shell {sh_name!r} removed face COG was [0,0,0]; skipped to avoid FAKE_ZERO_ANCHOR.",
                        })
                        continue
                    remove_faces.append({"near": cog_m})
            except Exception as exc:  # noqa: BLE001
                warnings.append({
                    "code": "SHELL_FACES_UNREADABLE",
                    "message": f"Shell {sh_name!r} FacesToRemove read failed: {exc}",
                })
            if remove_faces:
                snode["remove_faces"] = remove_faces
            nodes.append(snode)
            catia_name_to_node_id[sh_name] = sid

        elif vb_type in ("Shaft", "Groove"):
            try:
                sk_id, sk_err = _export_sketch_node(app, sh.Sketch, i, ctx, force_new=True)
                if sk_id is None:
                    gaps.append({
                        "code": "SKETCH_EMPTY_PROFILE" if "entities" in (sk_err or "") else "SKETCH_FRAME_UNREADABLE",
                        "feature": sh_name,
                        "message": sk_err or "Failed to export revolve sketch.",
                    })
                    continue
                angle_deg = float(sh.FirstAngle.Value)
                axis_dict = _read_sketch_centerline_axis_m(app, sh.Sketch)
                if axis_dict is None:
                    axis_dict = {"x1": 0.0, "y1": 0.0, "x2": 0.05, "y2": 0.0}
                    try:
                        ra_name = str(getattr(sh.RevoluteAxis, "DisplayName", "") or "").lower()
                        if any(tok in ra_name for tok in ("纵向", "vert", "v dir", "vdirection")):
                            axis_dict = {"x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 0.05}
                    except Exception:  # noqa: BLE001
                        pass
                rid = _slug_id(sh_name, "shaft" if vb_type == "Shaft" else "groove", i, used_ids)
                rev_node: dict[str, Any] = {
                    "id": rid,
                    "type": "revolve",
                    "sketch": sk_id,
                    "operation": "boss" if vb_type == "Shaft" else "cut",
                    "angle": round(deg_to_rad(angle_deg), 9) if angle_deg > 0 else round(2.0 * math.pi, 9),
                    "axis": axis_dict,
                }
                if is_tool_body:
                    rev_node["merge_result"] = False
                nodes.append(rev_node)
                catia_name_to_node_id[sh_name] = rid
                last_body_node_id = rid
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
                if _supports_profile_14() and int(getattr(sh, "ThreadingMode", 1)) == 0:
                    from catia_mcp.crosscad.v14_export import build_hole_thread_dict

                    td_mm = float(sh.ThreadDiameter.Value)
                    tp_mm = float(sh.ThreadPitch.Value)
                    try:
                        tdep_mm: float | None = float(sh.ThreadDepth.Value)
                    except Exception:  # noqa: BLE001
                        tdep_mm = None
                    tside = int(getattr(sh, "ThreadSide", 0))
                    th_dict = build_hole_thread_dict(
                        drill_diameter_m=hnode["diameter"],
                        hole_depth_m=hnode.get("depth"),
                        is_through=is_through,
                        thread_diameter_mm=td_mm,
                        thread_pitch_mm=tp_mm,
                        thread_depth_mm=tdep_mm,
                        thread_side_code=tside,
                    )
                    if th_dict is not None:
                        hnode["thread"] = th_dict
                        _bump_schema_version(ctx, "crosscad-ir/1.4")
                nodes.append(hnode)
                catia_name_to_node_id[sh_name] = hid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "HOLE_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Thread":
            if not _supports_profile_14():
                gaps.append({
                    "code": "UNSUPPORTED_CATIA_FEATURE",
                    "feature": sh_name,
                    "message": "Thread export requires crosscad-ir/1.4 (Profile 1.4.0).",
                })
                continue
            try:
                from catia_mcp.crosscad.v14_export import export_thread_shape

                tid = _slug_id(sh_name, "th", i, used_ids)
                th_node = export_thread_shape(
                    app, ctx["doc"], part, spa, owner_body, sh, tid, _extract_brp_key
                )
                nodes.append(th_node)
                catia_name_to_node_id[sh_name] = tid
                _bump_schema_version(ctx, "crosscad-ir/1.4")
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "THREAD_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "UserPattern":
            if not _supports_profile_14():
                gaps.append({
                    "code": "USER_PATTERN_UNSUPPORTED",
                    "feature": sh_name,
                    "message": "UserPattern export requires crosscad-ir/1.4 (hole.points[]).",
                })
                continue
            try:
                from catia_mcp.crosscad.v14_export import (
                    merge_user_pattern_into_hole_points,
                    read_user_pattern_loc_points_m,
                )

                seed_name = str(sh.ItemToCopy.Name)
                seed_id = catia_name_to_node_id.get(seed_name)
                loc_pts_m = read_user_pattern_loc_points_m(app, sh.FeatureToLocatePositions)
                merged = bool(
                    seed_id
                    and merge_user_pattern_into_hole_points(
                        nodes,
                        seed_id=seed_id,
                        loc_points_m=loc_pts_m,
                        name_to_node_id=catia_name_to_node_id,
                        seed_catia_name=seed_name,
                        pattern_catia_name=sh_name,
                    )
                )
                if merged:
                    _bump_schema_version(ctx, "crosscad-ir/1.4")
                else:
                    gaps.append({
                        "code": "USER_PATTERN_NON_HOLE_UNSUPPORTED",
                        "feature": sh_name,
                        "message": f"UserPattern seed {seed_name!r} could not be merged into hole.points[].",
                    })
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "USER_PATTERN_READ_FAILED", "feature": sh_name, "message": str(exc)})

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
                _bump_schema_version(ctx, "crosscad-ir/1.2")
                vfid = _slug_id(sh_name, "var_fillet", i, used_ids)
                nodes.append({
                    "id": vfid,
                    "type": "var_fillet",
                    "edges": anchors,
                    "control_points": cps,
                })
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "VAR_FILLET_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Split":
            try:
                pinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [spa.GetMeasurable(sh.Surface)])]
                if len(pinfo) < 9:
                    gaps.append({
                        "code": "SPLIT_SURFACE_UNREADABLE",
                        "feature": sh_name,
                        "message": "Split cutter did not report plane coordinates.",
                    })
                    continue
                origin_m = _round_vec_m(pinfo[0:3])
                xdir = _round_dir(pinfo[3:6])
                ydir = _round_dir(pinfo[6:9])
                split_side = int(sh.SplittingSide)
                side = "positive" if split_side == 1 else "negative"
                sk_id = _slug_id(f"sk_split_{i}", "sk_split", i, used_ids)
                surf_id = _slug_id(f"surf_split_{i}", "surf_split", i, used_ids)
                cut_id = _slug_id(sh_name, "split", i, used_ids)
                nodes.append({
                    "id": sk_id,
                    "type": "sketch",
                    "ref": _classify_sketch_ref(origin_m, xdir, ydir),
                    "frame": {"origin": origin_m, "xdir": xdir, "ydir": ydir},
                    "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.2, "height": 0.2}],
                })
                nodes.append({"id": surf_id, "type": "surface_planar", "sketch": sk_id})
                nodes.append({"id": cut_id, "type": "surface_cut", "surface": surf_id, "side": side})
                _bump_schema_version(ctx, "crosscad-ir/1.2")
                catia_name_to_node_id[sh_name] = cut_id
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "SPLIT_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type in ("Rib", "Slot"):
            try:
                sk_id, sk_err = _export_sketch_node(app, sh.Sketch, i, ctx)
                cc_ref = sh.CenterCurve
                if hasattr(cc_ref, "GeometricElements"):
                    cc_obj = cc_ref
                else:
                    cc_name = getattr(cc_ref, "Name", None) or getattr(cc_ref, "DisplayName", None)
                    cc_obj = part.FindObjectByName(cc_name) if cc_name else cc_ref
                path_id, path_err = _export_sketch_node(app, cc_obj, i + 100, ctx)
                if not sk_id or not path_id or sk_id == path_id:
                    gaps.append({
                        "code": "SWEEP_READ_FAILED",
                        "feature": sh_name,
                        "message": sk_err or path_err or "Could not resolve distinct profile/path sketches.",
                    })
                    continue
                sw_id = _slug_id(sh_name, "sweep", i, used_ids)
                sw_node: dict[str, Any] = {
                    "id": sw_id,
                    "type": "sweep",
                    "sketch": sk_id,
                    "path": path_id,
                    "operation": "boss" if vb_type == "Rib" else "cut",
                }
                if is_tool_body:
                    sw_node["merge_result"] = False
                nodes.append(sw_node)
                catia_name_to_node_id[sh_name] = sw_id
                last_body_node_id = sw_id
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "SWEEP_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Stiffener":
            try:
                sk_id, sk_err = _export_sketch_node(app, sh.Sketch, i, ctx, force_new=True)
                if sk_id is None:
                    gaps.append({
                        "code": "STIFFENER_SKETCH_UNREADABLE",
                        "feature": sh_name,
                        "message": sk_err or "Failed to export stiffener sketch.",
                    })
                    continue
                thk_mm = float(sh.Thickness.Value)
                rid = _slug_id(sh_name, "rib", i, used_ids)
                rnode: dict[str, Any] = {
                    "id": rid,
                    "type": "rib",
                    "sketch": sk_id,
                    "thickness": _round_m(mm_to_m(thk_mm)),
                }
                try:
                    sym = bool(sh.IsSymmetric)
                    if _SCHEMA_VERSION_RANK.get(str(ctx.get("schema_version")), -1) >= _SCHEMA_VERSION_RANK["crosscad-ir/1.3"]:
                        is_top = bool(getattr(sh, "IsFromTop", True))
                        rnode["direction"] = "normal_to_sketch" if is_top else "parallel_to_sketch"
                        rnode["thickness_side"] = "both" if sym else "side1"
                        if not is_top:
                            sk_frame = ctx.get("sketch_frames", {}).get(sk_id) or {}
                            xdir = sk_frame.get("xdir") or [1.0, 0.0, 0.0]
                            rnode["material_direction"] = [float(c) for c in xdir]
                    else:
                        rnode["symmetric"] = sym
                except Exception:  # noqa: BLE001
                    pass
                nodes.append(rnode)
                catia_name_to_node_id[sh_name] = rid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "STIFFENER_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "AnyObject":
            hs_loft = _find_loft_hybridshape(owner_body, sh_name)
            if hs_loft is not None and "Loft" in str(_vb_eval(app, "cx_typename", [hs_loft])):
                try:
                    sec_ids: list[str] = []
                    for sidx in range(1, 16):
                        sec_name = str(_vb_eval(app, "cx_loft_sec", [hs_loft, sidx]) or "").strip()
                        if not sec_name:
                            break
                        sec_obj = part.FindObjectByName(sec_name)
                        sec_id, sec_err = _export_sketch_node(app, sec_obj, i * 10 + sidx, ctx)
                        if sec_id is None:
                            raise CodedError(
                                sec_err or f"Loft section {sec_name!r} unreadable",
                                code="LOFT_READ_FAILED",
                                stage="export",
                                modified=False,
                            )
                        sec_ids.append(sec_id)
                    if len(sec_ids) < 2:
                        gaps.append({
                            "code": "LOFT_TOO_FEW_SECTIONS",
                            "feature": sh_name,
                            "message": f"Expected >=2 loft sections, got {len(sec_ids)}.",
                        })
                        continue
                    lid = _slug_id(sh_name, "loft", i, used_ids)
                    loft_node: dict[str, Any] = {
                        "id": lid,
                        "type": "loft",
                        "profiles": sec_ids,
                    }
                    if is_tool_body:
                        loft_node["merge_result"] = False
                    nodes.append(loft_node)
                    catia_name_to_node_id[sh_name] = lid
                    last_body_node_id = lid
                except Exception as exc:  # noqa: BLE001
                    gaps.append({"code": "LOFT_READ_FAILED", "feature": sh_name, "message": str(exc)})
            else:
                gaps.append({
                    "code": "UNSUPPORTED_CATIA_FEATURE",
                    "feature": sh_name,
                    "message": f"Feature type {vb_type!r} is not yet exported to CrossCAD-IR Layer 1.",
                })

        elif vb_type in _BOOLEAN_TYPE_MAP:
            try:
                tool_body = sh.Body
                if last_body_node_id is None:
                    gaps.append({
                        "code": "COMBINE_MISSING_MAIN_BODY",
                        "feature": sh_name,
                        "message": f"Boolean {vb_type!r} has no preceding body node on main body.",
                    })
                    continue
                tool_last_id = _export_body_shapes(
                    app, part, spa, tool_body, ctx, is_tool_body=True
                )
                if tool_last_id is None:
                    gaps.append({
                        "code": "COMBINE_EMPTY_TOOL_BODY",
                        "feature": sh_name,
                        "message": f"Tool body {getattr(tool_body, 'Name', '?')!r} produced no exportable solid node.",
                    })
                    continue
                cid = _slug_id(sh_name, "comb", i, used_ids)
                nodes.append({
                    "id": cid,
                    "type": "combine",
                    "main_body": last_body_node_id,
                    "tool_bodies": [tool_last_id],
                    "combine_type": _BOOLEAN_TYPE_MAP[vb_type],
                })
                catia_name_to_node_id[sh_name] = cid
                last_body_node_id = cid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "COMBINE_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "CloseSurface":
            gaps.append({
                "code": "CLOSE_SURFACE_SWEEP_UNREADABLE",
                "feature": sh_name,
                "message": (
                    "CATIA V5 R30 Automation does not expose Profile/FirstGuideCrv on "
                    "HybridShapeSweepExplicit (E_NOINTERFACE); export Part Design Rib/Slot "
                    "or author sweep IR directly."
                ),
            })

        elif vb_type == "RectPattern":
            try:
                rep1 = sh.FirstDirectionRepartition
                count1 = int(rep1.InstancesCount.Value)
                spacing1_mm = float(rep1.Spacing.Value)
                item_name = str(sh.ItemToCopy.Name)
                feat_ref = catia_name_to_node_id.get(item_name, item_name)
                try:
                    d1_vec = [float(x) for x in _vb_eval(app, "cx_rp_d1", [sh])]
                    if not bool(getattr(sh, "FirstOrientation", True)):
                        d1_vec = [-c for c in d1_vec]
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
                            if not bool(getattr(sh, "SecondOrientation", True)):
                                d2_vec = [-c for c in d2_vec]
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
                mirror_node = _build_mirror_export_node(
                    mid,
                    plane_datum,
                    earlier_ids,
                    str(ctx.get("schema_version") or "crosscad-ir/1.1"),
                )
                nodes.append(mirror_node)
                catia_name_to_node_id[sh_name] = mid
                last_body_node_id = mid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "MIRROR_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "Draft":
            if not _supports_profile_13():
                gaps.append({
                    "code": "DRAFT_REQUIRES_PROFILE_13",
                    "feature": sh_name,
                    "message": (
                        "Installed crosscad-ir package predates Profile 1.3; "
                        "install crosscad-ir >= 1.3.0 to export 'draft' nodes."
                    ),
                })
                continue
            try:
                dom = sh.DraftDomains.Item(1)
                angle_deg = float(dom.DraftAngle.Value)
                pull_vec = [float(x) for x in _vb_eval(app, "cx_draft_pull", [dom])]

                predraft_map: dict[str, tuple[list[float], list[float]]] = {}
                part_doc = ctx.get("doc")
                if part_doc is not None:
                    try:
                        prev_sh = shapes.Item(i - 1) if i > 1 else None
                        predraft_map = _collect_predraft_faces_by_brp(
                            app,
                            part_doc,
                            part,
                            spa,
                            owner_body,
                            sh,
                            prev_sh,
                            is_last_shape=(i == int(shapes.Count)),
                        )
                    except Exception:  # noqa: BLE001
                        predraft_map = {}

                nref = dom.NeutralElement
                nm = spa.GetMeasurable(nref)
                npinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [nm])]
                if len(npinfo) < 9:
                    gaps.append({
                        "code": "DRAFT_NEUTRAL_UNREADABLE",
                        "feature": sh_name,
                        "message": "Draft neutral element did not report plane info.",
                    })
                    continue
                n_key = _extract_brp_key(str(getattr(nref, "DisplayName", "") or ""))
                if n_key and n_key in predraft_map:
                    ncog_mm, _ = predraft_map[n_key]
                else:
                    ncog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [nm])]
                n_vec = _norm(_cross(npinfo[3:6], npinfo[6:9]))
                if math.sqrt(sum(c * c for c in ncog_mm)) > 1e-6:
                    neutral_plane: dict[str, Any] = {
                        "kind": "plane",
                        "near": _round_vec_m(ncog_mm),
                        "dir": _round_dir(n_vec),
                    }
                else:
                    origin_m = _round_vec_m(npinfo[0:3])
                    classified = _classify_sketch_ref(origin_m, npinfo[3:6], npinfo[6:9])
                    if "datum" not in classified:
                        gaps.append({
                            "code": "DRAFT_NEUTRAL_ANCHOR_ZERO",
                            "feature": sh_name,
                            "message": "Oblique neutral face COG is [0,0,0] and cannot form a valid non-zero anchor.",
                        })
                        continue
                    neutral_plane = classified

                faces: list[dict[str, Any]] = []
                ftd = dom.FacesToDraft
                for k in range(1, int(ftd.Count) + 1):
                    fref = ftd.Item(k)
                    fm = spa.GetMeasurable(fref)
                    f_key = _extract_brp_key(str(getattr(fref, "DisplayName", "") or ""))
                    if f_key and f_key in predraft_map:
                        fcog_mm, _ = predraft_map[f_key]
                    else:
                        fcog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [fm])]
                    try:
                        fpinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [fm])]
                        f_norm = _norm(_cross(fpinfo[3:6], fpinfo[6:9])) if len(fpinfo) >= 9 else _norm(
                            [float(x) for x in _vb_eval(app, "cx_dir", [fm])]
                        )
                    except Exception:  # noqa: BLE001
                        fpinfo = []
                        f_norm = [0.0, 0.0, 0.0]
                    if len(fpinfo) >= 9 and math.sqrt(sum(c * c for c in f_norm)) > 1e-6:
                        fcog_mm = _project_point_onto_plane(fcog_mm, fpinfo[0:3], f_norm)
                    fcog_m = _round_vec_m(fcog_mm)
                    if all(abs(c) <= 1e-12 for c in fcog_m):
                        warnings.append({
                            "code": "DRAFT_FACE_ANCHOR_ZERO_SKIPPED",
                            "message": f"Draft {sh_name!r} face {k} COG was [0,0,0]; skipped.",
                        })
                        continue
                    f_anchor: dict[str, Any] = {"kind": "plane", "near": fcog_m}
                    if math.sqrt(sum(c * c for c in f_norm)) > 1e-6:
                        f_anchor["dir"] = _round_dir(f_norm)
                    faces.append(f_anchor)

                did = _slug_id(sh_name, "draft", i, used_ids)
                dnode = _build_draft_node(did, angle_deg, pull_vec, neutral_plane, faces)
                _bump_schema_version(ctx, "crosscad-ir/1.3")
                nodes.append(dnode)
                catia_name_to_node_id[sh_name] = did
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "DRAFT_READ_FAILED", "feature": sh_name, "message": str(exc)})

        elif vb_type == "ThickSurface":
            try:
                surf_ref = sh.Surface
                surf_name = str(
                    getattr(surf_ref, "DisplayName", None)
                    or getattr(surf_ref, "Name", None)
                    or ""
                ).strip()
                surf_hs = _find_hybrid_shape_by_name(part, surf_name)
                if surf_hs is None:
                    gaps.append({
                        "code": "THICK_SURFACE_SOURCE_NOT_FOUND",
                        "feature": sh_name,
                        "message": f"ThickSurface source surface {surf_name!r} was not found in HybridBodies.",
                    })
                    continue
                surf_id = _export_gsd_surface_node(app, part, spa, surf_hs, ctx)
                if surf_id is None:
                    continue
                top_mm = float(sh.TopOffset.Value)
                bot_mm = float(sh.BotOffset.Value)
                off_side = int(getattr(sh, "OffsetSide", 0))
                side, t_mm, err_code = _classify_thick_surface_sides(top_mm, bot_mm, off_side)
                if err_code is not None or side is None:
                    gaps.append({
                        "code": err_code or "THICK_SURFACE_READ_FAILED",
                        "feature": sh_name,
                        "message": (
                            f"ThickSurface {sh_name!r} offsets top={top_mm} mm, bot={bot_mm} mm, "
                            f"offset_side={off_side} cannot be mapped to Profile 1.3 thicken."
                        ),
                    })
                    continue
                tid = _slug_id(sh_name, "thicken", i, used_ids)
                nodes.append({
                    "id": tid,
                    "type": "thicken",
                    "surface": surf_id,
                    "thickness": _round_m(mm_to_m(t_mm)),
                    "side": side,
                })
                catia_name_to_node_id[sh_name] = tid
                last_body_node_id = tid
            except Exception as exc:  # noqa: BLE001
                gaps.append({"code": "THICK_SURFACE_READ_FAILED", "feature": sh_name, "message": str(exc)})

        else:
            gaps.append({
                "code": "UNSUPPORTED_CATIA_FEATURE",
                "feature": sh_name,
                "message": f"Feature type {vb_type!r} is not yet exported to CrossCAD-IR Layer 1.",
            })

    return last_body_node_id


def _build_open_surface_offset_node(
    off_id: str,
    surf_id: str,
    dist_mm: float,
    src_cog_mm: list[float] | tuple[float, ...],
    off_cog_mm: list[float] | tuple[float, ...],
    src_normal: list[float] | tuple[float, ...],
) -> dict[str, Any]:
    """Build a Profile 1.3 open ``surface_offset`` node with canonical ``reversed`` flag."""
    n = _norm(list(src_normal))
    disp = [float(off_cog_mm[i]) - float(src_cog_mm[i]) for i in range(3)]
    return {
        "id": off_id,
        "type": "surface_offset",
        "surface": surf_id,
        "distance": _round_m(mm_to_m(abs(float(dist_mm)))),
        "reversed": bool(_dot(disp, n) < 0.0),
        "closed": False,
    }


def _find_hybrid_shape_by_name(part: Any, target_name: str) -> Any | None:
    if not target_name:
        return None
    try:
        hbs = part.HybridBodies
        for hbi in range(1, int(hbs.Count) + 1):
            hb = hbs.Item(hbi)
            hshapes = hb.HybridShapes
            for j in range(1, int(hshapes.Count) + 1):
                hs = hshapes.Item(j)
                if str(getattr(hs, "Name", "") or "") == target_name:
                    return hs
    except Exception:  # noqa: BLE001
        return None
    return None


def _resolve_ref_by_name(part: Any, ref: Any) -> Any | None:
    if hasattr(ref, "GeometricElements"):
        return ref
    ref_name = str(getattr(ref, "DisplayName", None) or getattr(ref, "Name", None) or "").strip()
    if not ref_name:
        return None
    hs = _find_hybrid_shape_by_name(part, ref_name)
    if hs is not None:
        return hs
    try:
        return part.FindObjectByName(ref_name)
    except Exception:  # noqa: BLE001
        return None


def _hybrid_extrude_span_mm(begin_mm: float, end_mm: float) -> float:
    """Compute physical span (mm) of a CATIA ``HybridShapeExtrude``.

    Empirically verified on CATIA V5-6R2020 B30 SP0:
    ``BeginOffset`` extends along ``+dir`` and ``EndOffset`` extends along ``-dir``,
    so ``(20, -5)`` yields span ``15 mm`` (``z ∈ [5, 20]``), not ``|20| + |-5| = 25 mm``.
    """
    span = float(begin_mm) + float(end_mm)
    return span if span > 1e-6 else 0.0


def _export_planar_extrude_surface(
    app: Any,
    spa: Any,
    src_hs: Any,
    src_meas: Any,
    src_name: str,
    src_cog_mm: list[float],
    idx: int,
    ctx: dict[str, Any],
) -> tuple[str | None, list[float], str | None]:
    """Reconstruct a planar ``HybridShapeExtrude`` sheet as ``sketch`` + ``surface_planar``."""
    pinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [src_meas])]
    area_mm2 = float(src_meas.Area) * 1e6
    h_mm = _hybrid_extrude_span_mm(float(src_hs.BeginOffset.Value), float(src_hs.EndOffset.Value))
    if len(pinfo) < 9 or h_mm <= 1e-6 or area_mm2 <= 1e-6:
        return None, [0.0, 0.0, 1.0], f"Planar sheet extrude {src_name!r} lacks readable plane/area/height."
    u_vec = _norm(pinfo[3:6])
    v_vec = _norm(pinfo[6:9])
    src_normal = _norm(_cross(u_vec, v_vec))
    w_mm = area_mm2 / h_mm
    origin_m = _round_vec_m(src_cog_mm)
    used_ids: set[str] = ctx["used_ids"]
    sk_id = _slug_id(f"sk_{src_name}", "sk_sf", 500 + idx, used_ids)
    ctx["nodes"].append({
        "id": sk_id,
        "type": "sketch",
        "ref": _classify_sketch_ref(origin_m, _round_dir(u_vec), _round_dir(v_vec)),
        "frame": {
            "origin": origin_m,
            "xdir": _round_dir(u_vec),
            "ydir": _round_dir(v_vec),
        },
        "profile": [
            {
                "kind": "rectangle",
                "cx": 0.0,
                "cy": 0.0,
                "width": _round_m(mm_to_m(w_mm)),
                "height": _round_m(mm_to_m(h_mm)),
            }
        ],
    })
    ctx.setdefault("sketch_frames", {})[sk_id] = {
        "origin": origin_m,
        "xdir": _round_dir(u_vec),
        "ydir": _round_dir(v_vec),
    }
    surf_id = _slug_id(src_name, "sf", 600 + idx, used_ids)
    ctx["nodes"].append({"id": surf_id, "type": "surface_planar", "sketch": sk_id})
    ctx["name_to_node_id"][src_name] = surf_id
    return surf_id, src_normal, None


def _unwrap_extract_to_sketch(app: Any, part: Any, obj: Any) -> Any:
    """Unwrap a ``HybridShapeExtract`` back to its underlying element (e.g. ``Sketch``)."""
    if obj is None:
        return None
    try:
        if str(_vb_eval(app, "cx_typename", [obj]) or "") == "HybridShapeExtract":
            elem = getattr(obj, "Elem", None)
            resolved = _resolve_ref_by_name(part, elem)
            return resolved if resolved is not None else obj
    except Exception:  # noqa: BLE001
        pass
    return obj


def _export_gsd_surface_node(
    app: Any,
    part: Any,
    spa: Any,
    hs_obj: Any,
    ctx: dict[str, Any],
) -> str | None:
    """Recursively export a GSD surface feature to Profile 1.3 CrossCAD-IR nodes."""
    nodes: list[dict[str, Any]] = ctx["nodes"]
    gaps: list[dict[str, Any]] = ctx["gaps"]
    used_ids: set[str] = ctx["used_ids"]
    catia_name_to_node_id: dict[str, str] = ctx["name_to_node_id"]
    surf_cache: dict[str, str] = ctx.setdefault("gsd_surface_name_to_id", {})
    surf_meta: dict[str, tuple[str, list[float], list[float]]] = ctx.setdefault("gsd_surface_meta", {})

    hs_name = str(getattr(hs_obj, "Name", "") or "").strip()
    if hs_name and hs_name in surf_cache:
        return surf_cache[hs_name]

    idx = len(surf_cache) + 1
    try:
        vb_type = str(_vb_eval(app, "cx_typename", [hs_obj]) or "")
    except Exception as exc:  # noqa: BLE001
        gaps.append({"code": "GSD_SURFACE_TYPE_UNREADABLE", "feature": hs_name, "message": str(exc)})
        return None

    if vb_type == "HybridShapeSweepExplicit":
        try:
            # B30 SP0 verified: Profile & FirstGuideCrv are readable; NEVER access the optional second guide.
            prof_obj = _unwrap_extract_to_sketch(app, part, _resolve_ref_by_name(part, hs_obj.Profile))
            guide_obj = _unwrap_extract_to_sketch(app, part, _resolve_ref_by_name(part, hs_obj.FirstGuideCrv))
            if prof_obj is None or guide_obj is None:
                gaps.append({
                    "code": "SURFACE_SWEEP_REF_UNRESOLVED",
                    "feature": hs_name,
                    "message": f"Could not resolve profile/guide sketch for {hs_name!r}.",
                })
                return None
            if hasattr(guide_obj, "GeometricElements"):
                path_id, path_err = _export_sketch_node(app, guide_obj, 850 + idx, ctx, force_new=False)
            else:
                path_id = _export_gsd_curve_cached(app, part, spa, guide_obj, ctx)
                path_err = None if path_id else "Could not export GSD guide curve."
            if hasattr(prof_obj, "GeometricElements"):
                prof_id, prof_err = _export_sketch_node(app, prof_obj, 800 + idx, ctx, force_new=False)
            elif _supports_profile_14():
                from catia_mcp.crosscad.v14_export import export_gsd_attached_wire

                p_name = str(getattr(prof_obj, "Name", "") or f"prof_{idx}")
                p_nid = _slug_id(p_name, "sk_prof", 800 + idx, used_ids)
                att = export_gsd_attached_wire(
                    app, part, spa, prof_obj, p_nid,
                    lambda co: _export_gsd_curve_cached(app, part, spa, co, ctx),
                )
                if att is not None:
                    att_node, _ = att
                    nodes.append(att_node)
                    ctx.setdefault("sketch_frames", {})[p_nid] = att_node["frame"]
                    catia_name_to_node_id[p_name] = p_nid
                    prof_id, prof_err = p_nid, None
                    _bump_schema_version(ctx, "crosscad-ir/1.4")
                else:
                    prof_id, prof_err = None, f"Could not export GSD sweep profile {p_name!r}."
            else:
                prof_id, prof_err = None, "GSD attached profile export requires crosscad-ir/1.4."
            if not prof_id or not path_id or prof_id == path_id:
                gaps.append({
                    "code": "SURFACE_SWEEP_SKETCH_FAILED",
                    "feature": hs_name,
                    "message": prof_err or path_err or "Sweep profile/path sketches invalid or identical.",
                })
                return None
            sw_id = _slug_id(hs_name, "surf_sw", idx, used_ids)
            nodes.append({"id": sw_id, "type": "surface_sweep", "sketch": prof_id, "path": path_id})
            catia_name_to_node_id[hs_name] = sw_id
            surf_cache[hs_name] = sw_id
            return sw_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "SURFACE_SWEEP_READ_FAILED", "feature": hs_name, "message": str(exc)})
            return None

    if vb_type.startswith("HybridShapePlane"):
        try:
            meas = spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))
            pinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [meas])]
            if len(pinfo) < 9:
                gaps.append({
                    "code": "SURFACE_PLANAR_UNREADABLE",
                    "feature": hs_name,
                    "message": f"GSD plane {hs_name!r} did not report 9 plane coordinates.",
                })
                return None
            origin_m = _round_vec_m(pinfo[0:3])
            xdir = _round_dir(pinfo[3:6])
            ydir = _round_dir(pinfo[6:9])
            normal = _norm(_cross(xdir, ydir))
            sk_id = _slug_id(f"sk_{hs_name}", "sk_pln", 500 + idx, used_ids)
            sf_id = _slug_id(hs_name, "sf_pln", 600 + idx, used_ids)
            nodes.append({
                "id": sk_id,
                "type": "sketch",
                "ref": _classify_sketch_ref(origin_m, xdir, ydir),
                "frame": {"origin": origin_m, "xdir": xdir, "ydir": ydir},
                "profile": [{"kind": "rectangle", "cx": 0.0, "cy": 0.0, "width": 0.2, "height": 0.2}],
            })
            ctx.setdefault("sketch_frames", {})[sk_id] = {
                "origin": origin_m,
                "xdir": xdir,
                "ydir": ydir,
            }
            nodes.append({"id": sf_id, "type": "surface_planar", "sketch": sk_id})
            catia_name_to_node_id[hs_name] = sf_id
            surf_cache[hs_name] = sf_id
            surf_meta[hs_name] = (sf_id, list(pinfo[0:3]), normal)
            return sf_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "SURFACE_PLANAR_READ_FAILED", "feature": hs_name, "message": str(exc)})
            return None

    if vb_type == "HybridShapeSplit":
        try:
            cut_ref = hs_obj.GetCuttingElem(1)
            cut_name = str(
                getattr(cut_ref, "DisplayName", None)
                or getattr(cut_ref, "Name", None)
                or ""
            ).strip()
            cut_hs = _find_hybrid_shape_by_name(part, cut_name)
            if cut_hs is None:
                cut_obj = part.FindObjectByName(cut_name) if cut_name else cut_ref
                sk_id, sk_err = _export_sketch_node(app, cut_obj, 500 + idx, ctx)
                if not sk_id:
                    gaps.append({
                        "code": "SURFACE_PLANAR_CUTTER_UNREADABLE",
                        "feature": hs_name,
                        "message": sk_err or f"Could not export split cutter sketch {cut_name!r}.",
                    })
                    return None
                sk_frame = ctx.get("sketch_frames", {}).get(sk_id) or {}
                src_normal = _norm(_cross(sk_frame.get("xdir") or [1.0, 0.0, 0.0], sk_frame.get("ydir") or [0.0, 1.0, 0.0]))
                src_cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))])]
                sf_id = _slug_id(hs_name, "sf", 600 + idx, used_ids)
                nodes.append({"id": sf_id, "type": "surface_planar", "sketch": sk_id})
                catia_name_to_node_id[hs_name] = sf_id
                surf_cache[hs_name] = sf_id
                surf_meta[hs_name] = (sf_id, src_cog_mm, src_normal)
                return sf_id

            elem_obj = _resolve_ref_by_name(part, hs_obj.ElemToCut)
            if elem_obj is None:
                gaps.append({
                    "code": "SURFACE_SPLIT_TARGET_NOT_FOUND",
                    "feature": hs_name,
                    "message": f"Could not resolve target surface for {hs_name!r}.",
                })
                return None
            target_id = _export_gsd_surface_node(app, part, spa, elem_obj, ctx)
            cutter_id = _export_gsd_surface_node(app, part, spa, cut_hs, ctx)
            if not target_id or not cutter_id:
                return None
            cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))])]
            pick_m = _round_vec_m(cog_mm)
            tr_id = _slug_id(hs_name, "trim", 650 + idx, used_ids)
            nodes.append({
                "id": tr_id,
                "type": "trim_surface",
                "surface_bodies": [target_id],
                "trim_tool": cutter_id,
                "keep": True,
                "keep_or_remove": "keep",
                "mutual": False,
                "pick_points": [pick_m],
            })
            catia_name_to_node_id[hs_name] = tr_id
            surf_cache[hs_name] = tr_id
            return tr_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "SURFACE_SPLIT_READ_FAILED", "feature": hs_name, "message": str(exc)})
            return None

    if vb_type == "HybridShapeExtrude":
        try:
            src_meas = spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))
            src_cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [src_meas])]
            # Check if the underlying profile is an open sketch -> export as surface_extrude.
            prof_ref = getattr(hs_obj, "Profil", None)
            prof_obj = _resolve_ref_by_name(part, prof_ref) if prof_ref is not None else None
            if prof_obj is not None and hasattr(prof_obj, "GeometricElements"):
                sk_id, sk_err = _export_sketch_node(app, prof_obj, 500 + idx, ctx)
                if sk_id:
                    depth_mm = _hybrid_extrude_span_mm(
                        float(hs_obj.BeginOffset.Value),
                        float(hs_obj.EndOffset.Value),
                    )
                    if depth_mm > 1e-6:
                        ext_id = _slug_id(hs_name, "sf_ext", 620 + idx, used_ids)
                        nodes.append({
                            "id": ext_id,
                            "type": "surface_extrude",
                            "sketch": sk_id,
                            "depth": _round_m(mm_to_m(depth_mm)),
                        })
                        catia_name_to_node_id[hs_name] = ext_id
                        surf_cache[hs_name] = ext_id
                        surf_meta[hs_name] = (ext_id, src_cog_mm, [0.0, 0.0, 1.0])
                        return ext_id
            surf_id, src_normal, err_msg = _export_planar_extrude_surface(
                app, spa, hs_obj, src_meas, hs_name, src_cog_mm, idx, ctx
            )
            if surf_id is None:
                gaps.append({
                    "code": "SURFACE_PLANAR_EXTRUDE_UNREADABLE",
                    "feature": hs_name,
                    "message": err_msg or "Failed to export planar sheet extrude.",
                })
                return None
            surf_cache[hs_name] = surf_id
            surf_meta[hs_name] = (surf_id, src_cog_mm, src_normal)
            return surf_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "SURFACE_PLANAR_EXTRUDE_UNREADABLE", "feature": hs_name, "message": str(exc)})
            return None

    if vb_type == "HybridShapeAssemble":
        try:
            elem_count = int(hs_obj.GetElementsSize())
            child_ids: list[str] = []
            for k in range(1, elem_count + 1):
                el_ref = hs_obj.GetElement(k)
                el_obj = _resolve_ref_by_name(part, el_ref)
                if el_obj is None:
                    continue
                cid = _export_gsd_surface_node(app, part, spa, el_obj, ctx)
                if cid:
                    child_ids.append(cid)
            if len(child_ids) < 2:
                gaps.append({
                    "code": "KNIT_SURFACE_INCOMPLETE",
                    "feature": hs_name,
                    "message": f"HybridShapeAssemble {hs_name!r} resolved fewer than 2 input surfaces.",
                })
                return None
            knit_id = _slug_id(hs_name, "sf_knit", 720 + idx, used_ids)
            knit_node: dict[str, Any] = {
                "id": knit_id,
                "type": "knit_surface",
                "surfaces": child_ids,
            }
            try:
                tol_mm = float(hs_obj.GetDeviation())
                if math.isfinite(tol_mm) and tol_mm > 0.0:
                    knit_node["knit_tolerance"] = _round_m(mm_to_m(tol_mm))
            except Exception:  # noqa: BLE001
                pass
            nodes.append(knit_node)
            catia_name_to_node_id[hs_name] = knit_id
            surf_cache[hs_name] = knit_id
            try:
                k_meas = spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))
                k_area = float(k_meas.Area)
                k_cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [k_meas])]
                if k_area > 1e-12:
                    try:
                        k_bbox = measure_hybrid_shape_tight_bbox_mm(part, spa, hs_obj, cog_mm=k_cog_mm)
                    except Exception:  # noqa: BLE001
                        k_bbox = None
                    ctx["open_surface_baseline"] = build_open_sheet_baseline(
                        k_area,
                        k_cog_mm,
                        tight_bbox_mm=k_bbox,
                        solid_count=count_solid_features(part),
                    )
            except Exception:  # noqa: BLE001
                pass
            return knit_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "KNIT_SURFACE_READ_FAILED", "feature": hs_name, "message": str(exc)})
            return None

    if vb_type == "HybridShapeOffset":
        try:
            dist_mm = float(hs_obj.OffsetValue.Value)
            src_ref = hs_obj.OffsetedObject
            src_name = str(getattr(src_ref, "DisplayName", None) or getattr(src_ref, "Name", None) or "").strip()
            src_hs = _find_hybrid_shape_by_name(part, src_name)
            if src_hs is None:
                gaps.append({
                    "code": "SURFACE_OFFSET_SOURCE_NOT_FOUND",
                    "feature": hs_name,
                    "message": f"Offset source surface {src_name!r} was not found in HybridBodies.",
                })
                return None
            src_id = _export_gsd_surface_node(app, part, spa, src_hs, ctx)
            if src_id is None:
                return None
            if src_name in surf_meta:
                _, src_cog_mm, src_normal = surf_meta[src_name]
            else:
                src_meas = spa.GetMeasurable(part.CreateReferenceFromObject(src_hs))
                src_cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [src_meas])]
                src_normal = [0.0, 0.0, 1.0]
            off_meas = spa.GetMeasurable(part.CreateReferenceFromObject(hs_obj))
            off_cog_mm = [float(x) for x in _vb_eval(app, "cx_cog", [off_meas])]
            off_area_m2 = float(off_meas.Area)
            off_id = _slug_id(hs_name, "sf_off", 700 + idx, used_ids)
            nodes.append(
                _build_open_surface_offset_node(
                    off_id, src_id, dist_mm, src_cog_mm, off_cog_mm, src_normal
                )
            )
            catia_name_to_node_id[hs_name] = off_id
            surf_cache[hs_name] = off_id
            _bump_schema_version(ctx, "crosscad-ir/1.3")
            if off_area_m2 > 1e-12:
                try:
                    off_bbox_mm = measure_hybrid_shape_tight_bbox_mm(
                        part, spa, hs_obj, cog_mm=off_cog_mm
                    )
                except Exception:  # noqa: BLE001
                    off_bbox_mm = None
                off_normal: list[float] | None = None
                try:
                    pinfo = [float(x) for x in _vb_eval(app, "cx_plane_info", [off_meas])]
                    if len(pinfo) >= 9:
                        off_normal = _norm(_cross(pinfo[3:6], pinfo[6:9]))
                except Exception:  # noqa: BLE001
                    off_normal = list(src_normal) if src_normal else None
                ctx["open_surface_baseline"] = build_open_sheet_baseline(
                    off_area_m2,
                    off_cog_mm,
                    tight_bbox_mm=off_bbox_mm,
                    solid_count=count_solid_features(part),
                    normal_dir=off_normal,
                )
            return off_id
        except Exception as exc:  # noqa: BLE001
            gaps.append({"code": "SURFACE_OFFSET_READ_FAILED", "feature": hs_name, "message": str(exc)})
            return None

    gaps.append({
        "code": "UNSUPPORTED_GSD_SURFACE_TYPE",
        "feature": hs_name,
        "message": f"GSD surface type {vb_type!r} is not yet exported to CrossCAD-IR Layer 1.",
    })
    return None


def _export_gsd_open_surfaces(
    app: Any,
    part: Any,
    spa: Any,
    ctx: dict[str, Any],
) -> None:
    """Export Profile 1.3/1.4 open surface chains (offset / knit / extrude) from GSD sets."""
    surf_cache: dict[str, str] = ctx.setdefault("gsd_surface_name_to_id", {})
    try:
        hbs = part.HybridBodies
        hb_count = int(hbs.Count)
    except Exception:  # noqa: BLE001
        return

    pure_open_part = count_solid_features(part) == 0
    for hbi in range(1, hb_count + 1):
        hb = hbs.Item(hbi)
        hb_name = str(getattr(hb, "Name", "") or "")
        if hb_name == "PatternAxis":
            continue
        try:
            hshapes = hb.HybridShapes
            hs_count = int(hshapes.Count)
        except Exception:  # noqa: BLE001
            continue
        # Pass 1: HybridShapeOffset and HybridShapeAssemble (pull in their source sheets).
        for j in range(1, hs_count + 1):
            hs = hshapes.Item(j)
            try:
                vb_type = str(_vb_eval(app, "cx_typename", [hs]) or "")
            except Exception:  # noqa: BLE001
                continue
            if vb_type not in ("HybridShapeOffset", "HybridShapeAssemble"):
                continue
            off_name = str(getattr(hs, "Name", "") or "").strip()
            if off_name and off_name in surf_cache:
                continue
            _export_gsd_surface_node(app, part, spa, hs, ctx)
        # Pass 2: on pure open-sheet parts, export standalone Extrude/Split sheets not yet cached.
        if pure_open_part and not ctx.get("nodes"):
            for j in range(hs_count, 0, -1):
                hs = hshapes.Item(j)
                try:
                    vb_type = str(_vb_eval(app, "cx_typename", [hs]) or "")
                except Exception:  # noqa: BLE001
                    continue
                if vb_type not in ("HybridShapeExtrude", "HybridShapeSplit"):
                    continue
                s_name = str(getattr(hs, "Name", "") or "").strip()
                if s_name and s_name in surf_cache:
                    continue
                _export_gsd_surface_node(app, part, spa, hs, ctx)
                break


def _export_part_doc_to_graph(
    app: Any,
    part_doc: Any,
    *,
    schema_version: str = "crosscad-ir/1.1",
    part_obj: Any = None,
) -> dict[str, Any]:
    """Export a ``CATPart`` document's ``MainBody.Shapes`` to a validated CrossCAD-IR dict."""
    part = part_obj if part_obj is not None else part_doc.Part
    spa = part_doc.GetWorkbench("SPAWorkbench")
    ctx: dict[str, Any] = {
        "doc": part_doc,
        "nodes": [],
        "warnings": [],
        "gaps": [],
        "used_ids": set(),
        "name_to_node_id": {},
        "sketch_name_to_id": {},
        "schema_version": schema_version,
        "used_ext": False,
    }
    _export_body_shapes(app, part, spa, part.MainBody, ctx)
    _export_gsd_open_surfaces(app, part, spa, ctx)
    nodes = ctx["nodes"]
    if not nodes:
        raise CodedError(
            f"No exportable PartBody features found in CATPart {getattr(part_doc, 'Name', '?')!r}.",
            code="EXPORT_EMPTY_GRAPH",
            stage="validate",
            modified=False,
        )
    out_schema = ctx["schema_version"]
    graph: dict[str, Any] = {
        "schema_version": out_schema,
        "units": "meters",
        "source_cad": "catia",
        "extrude_direction_basis": "sketch_frame",
        "nodes": nodes,
    }
    if out_schema == "crosscad-ir/1.4":
        graph["profile_version"] = "1.4.0"
    if ctx["used_ext"]:
        graph["extensions_used"] = ["catia"]
    rep = cx_validate(graph)
    if rep.errors:
        raise CodedError(
            f"Exported CrossCAD-IR failed validation ({len(rep.errors)} error(s)): {rep.errors[0].get('message')}",
            code="EXPORT_INVALID_IR",
            stage="validate",
            modified=False,
        )
    # Mandatory full Phase 8 outbound export_verify gate (strict_intent=True + source_summary).
    src_roots: list[str] = []
    exp_roots: list[str] = []
    gap_roots = {str(g.get("feature") or "") for g in ctx["gaps"] if g.get("feature")}
    try:
        shs = part.MainBody.Shapes
        for k in range(1, int(shs.Count) + 1):
            nm = str(getattr(shs.Item(k), "Name", "") or "").strip()
            if not nm:
                continue
            src_roots.append(nm)
            if nm in ctx["name_to_node_id"]:
                exp_roots.append(nm)
    except Exception:  # noqa: BLE001
        pass
    if not src_roots:
        for nm in ctx["name_to_node_id"]:
            src_roots.append(nm)
            exp_roots.append(nm)
    source_summary = {
        "source_roots": src_roots,
        "exported_roots": exp_roots,
        "accounted_gap_roots": sorted(gap_roots),
    }
    prof_arg = out_schema.split("/", 1)[-1] if out_schema.startswith("crosscad-ir/") else None
    export_verify = cx_verify_export(
        graph,
        profile=prof_arg,
        source_summary=source_summary,
        strict_intent=True,
        strict_fields=True,
    )
    if not export_verify["ok"]:
        raise CodedError(
            f"Exported CrossCAD-IR failed verify_export ({export_verify['code']}): "
            f"{'; '.join(export_verify['errors'])}",
            code=str(export_verify["code"]),
            stage="validate",
            modified=False,
        )
    return {
        "graph": graph,
        "validation": rep,
        "export_verify": export_verify,
        "warnings": ctx["warnings"],
        "gaps": ctx["gaps"],
        "schema_version": out_schema,
        "open_surface_baseline": ctx.get("open_surface_baseline"),
    }


def export_part_to_ir(
    conn: Any,
    tool_router: dict[str, Any] | None,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Export active ``.CATPart`` or ``.CATProduct`` to validated CrossCAD-IR Layer 1."""
    raw_sv = args.get("schema_version")
    schema_version = str(raw_sv or "crosscad-ir/1.1").strip()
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
    doc_name = str(getattr(doc, "Name", "") or "").lower()
    if doc_name.endswith(".catproduct") or (hasattr(doc, "Product") and not hasattr(doc, "Part")):
        from catia_mcp.crosscad.assembly_exporter import export_assembly_to_ir

        return export_assembly_to_ir(conn, tool_router, args)

    part_obj = conn.get_active_part() if hasattr(conn, "get_active_part") else None
    exported = _export_part_doc_to_graph(
        app, doc, schema_version=schema_version, part_obj=part_obj
    )
    graph = exported["graph"]
    rep = exported["validation"]
    warnings = exported["warnings"]
    gaps = exported["gaps"]
    schema_version = exported["schema_version"]
    nodes = graph["nodes"]

    baseline: dict[str, Any] | None = None
    if include_baseline:
        has_solid = True
        try:
            if part_obj is not None:
                has_solid = int(part_obj.MainBody.Shapes.Count) > 0
        except Exception:  # noqa: BLE001
            has_solid = True
        if has_solid:
            try:
                baseline = _build_baseline_from_tools(tool_router, part=part_obj)
            except Exception:  # noqa: BLE001
                baseline = None
        if baseline is None:
            baseline = exported.get("open_surface_baseline")
    written_files: list[str] = []
    package_verify: dict[str, Any] | None = None
    if output_path_arg:
        out_path = Path(str(output_path_arg)).expanduser().resolve()
        if out_format == "package":
            out_path.mkdir(parents=True, exist_ok=True)
            ir_bytes = (json.dumps(graph, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            ir_file = out_path / "model.ir.json"
            ir_file.write_bytes(ir_bytes)
            written_files.append(str(ir_file))
            manifest: dict[str, Any] = {
                "package_schema": "crosscad-package/1",
                "schema_version": schema_version,
                "source_cad": "catia",
                "ir_file": "model.ir.json",
                "ir_sha256": hashlib.sha256(ir_bytes).hexdigest(),
                "node_count": len(nodes),
                "gaps": gaps,
            }
            if baseline is not None:
                b_bytes = (json.dumps(baseline, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                b_file = out_path / "baseline.json"
                b_file.write_bytes(b_bytes)
                written_files.append(str(b_file))
                manifest["baseline_file"] = "baseline.json"
                manifest["baseline_sha256"] = hashlib.sha256(b_bytes).hexdigest()
            m_file = out_path / "manifest.json"
            m_file.write_bytes((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            written_files.append(str(m_file))
            pkg_rep = cx_verify_package(
                out_path,
                strict_export=True,
                strict_intent=True,
                strict_fields=True,
            )
            package_verify = pkg_rep.to_dict()
            if not pkg_rep.ok:
                first_err = pkg_rep.errors[0]["message"] if pkg_rep.errors else "unknown error"
                raise CodedError(
                    f"Exported CrossCAD-IR package failed verify_package: {first_err}",
                    code="CROSSCAD_PACKAGE_INVALID",
                    stage="verify",
                    modified=False,
                    data={"package_verify": package_verify},
                )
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
            "export_verify": exported.get("export_verify"),
            "package_verify": package_verify,
            "written_files": written_files,
            "format": out_format,
        },
        modified=False,
    )
