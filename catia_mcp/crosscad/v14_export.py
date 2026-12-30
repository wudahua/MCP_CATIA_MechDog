# -*- coding: utf-8 -*-
"""Profile 1.4.0 (RFC-003) export helpers for ``catia_export_ir``.

Pure builders are 100% offline testable against ``crosscad_ir.validate(..., profile='1.4')``;
COM helpers read native CATIA V5 B30 SP0 features:
  * ``Hole`` internal threading metadata (``hole.thread``, ``P0-A2``)
  * ``Thread`` external/internal cosmetic thread (Node #40 ``cosmetic_thread``, ``P0-A2``)
  * ``UserPattern`` locating-points sketch -> ``hole.points[]`` (``P1-A1``)
  * ``HybridShapeCircleCtrRad`` -> ``driving_radius: true`` arc sketch (``P0-A5-1``)
  * Curve-attached GSD wires (``Circle3Points`` / ``Spline`` / ``Polyline``) -> ``sketch.ref.attach`` (``P0-A5-2``)
"""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import _cross, _dot, _norm, mm_to_m, vec_mm_to_m
from catia_mcp.results import CodedError
from catia_mcp.sketch_frames import read_absolute_axes
from catia_mcp.topo_search import search_topology

_VB_V14_HELPERS = (
    "Public Function v14_typename(o)\n"
    "    v14_typename = TypeName(o)\n"
    "End Function\n"
    "Public Function v14_pt2d(pt)\n"
    "    Dim a(1)\n"
    "    pt.GetCoordinates a\n"
    "    v14_pt2d = a\n"
    "End Function\n"
    "Public Function v14_pt3d(m)\n"
    "    Dim p(2)\n"
    "    m.GetPoint p\n"
    "    v14_pt3d = p\n"
    "End Function\n"
    "Public Function v14_cog(m)\n"
    "    Dim c(2)\n"
    "    m.GetCOG c\n"
    "    v14_cog = c\n"
    "End Function\n"
    "Public Function v14_dir(m)\n"
    "    Dim d(2)\n"
    "    m.GetDirection d\n"
    "    v14_dir = d\n"
    "End Function\n"
    "Public Function v14_axis(m)\n"
    "    Dim a(2)\n"
    "    m.GetAxis a\n"
    "    v14_axis = a\n"
    "End Function\n"
    "Public Function v14_plane_info(m)\n"
    "    Dim p(8)\n"
    "    m.GetPlane p\n"
    "    v14_plane_info = p\n"
    "End Function\n"
    "Public Function v14_sp_pt(s, idx)\n"
    "    v14_sp_pt = s.GetPoint(idx).DisplayName\n"
    "End Function\n"
    "Public Function v14_pl_el(pl, idx)\n"
    "    Dim r, rad\n"
    "    pl.GetElement idx, r, rad\n"
    "    v14_pl_el = r.DisplayName\n"
    "End Function\n"
    "Public Function v14_ext_dir(sh)\n"
    "    Dim d(2)\n"
    "    sh.GetDirection d\n"
    "    v14_ext_dir = d\n"
    "End Function\n"
)


def _vb(app: Any, fn: str, args: list[Any]) -> Any:
    return app.SystemService.Evaluate(_VB_V14_HELPERS, 0, fn, args)


def _rm(val: float) -> float:
    out = round(float(val), 9)
    return 0.0 if out == 0.0 else out


def _rvec_m(vec_mm: list[float] | tuple[float, ...]) -> list[float]:
    return [_rm(x) for x in vec_mm_to_m(vec_mm)]


def _rdir(vec: list[float] | tuple[float, ...]) -> list[float]:
    n = _norm(vec)
    return [_rm(n[0]), _rm(n[1]), _rm(n[2])]


def _orthonormal_perp(axis: list[float] | tuple[float, ...]) -> list[float]:
    n = _norm(axis)
    ref = (1.0, 0.0, 0.0) if abs(_dot(n, (1.0, 0.0, 0.0))) < 0.9 else (0.0, 1.0, 0.0)
    return list(_norm(_cross(n, ref)))


def _non_zero_anchor(pt_m: list[float], fallback_dir: list[float]) -> list[float]:
    if math.sqrt(sum(c * c for c in pt_m)) > 1e-6:
        return [_rm(pt_m[0]), _rm(pt_m[1]), _rm(pt_m[2])]
    u = _orthonormal_perp(fallback_dir)
    return [_rm(pt_m[i] + 0.001 * u[i]) for i in range(3)]


# ── Pure offline-testable Profile 1.4.0 builders ──────────────────────────


def build_hole_thread_dict(
    *,
    drill_diameter_m: float,
    hole_depth_m: float | None,
    is_through: bool,
    thread_diameter_mm: float,
    thread_pitch_mm: float,
    thread_depth_mm: float | None,
    thread_side_code: int = 0,
    standard: str = "ISO_METRIC",
) -> dict[str, Any] | None:
    """Build a schema-valid ``hole.thread`` object from CATIA ``Hole`` COM values."""
    major_m = _rm(mm_to_m(float(thread_diameter_mm)))
    pitch_m = _rm(mm_to_m(float(thread_pitch_mm)))
    if major_m <= float(drill_diameter_m) + 1e-9 or pitch_m <= 0.0:
        return None
    out: dict[str, Any] = {
        "standard": str(standard),
        "designation": f"M{float(thread_diameter_mm):g}x{float(thread_pitch_mm):g}",
        "major_diameter": major_m,
        "pitch": pitch_m,
        "handedness": "left" if int(thread_side_code) == 1 else "right",
    }
    if is_through and (thread_depth_mm is None or float(thread_depth_mm) <= 0.0):
        out["through_thread"] = True
    elif thread_depth_mm is not None and float(thread_depth_mm) > 0.0:
        td_m = _rm(mm_to_m(float(thread_depth_mm)))
        if not is_through and hole_depth_m is not None and td_m > float(hole_depth_m):
            td_m = _rm(float(hole_depth_m))
        out["depth"] = td_m
    elif is_through:
        out["through_thread"] = True
    else:
        return None
    return out


def choose_solid_limit_face_point_mm(
    limit_pt_mm: list[float] | tuple[float, ...],
    limit_normal: list[float] | tuple[float, ...],
    cyl_cog_mm: list[float] | tuple[float, ...],
    cyl_radius_mm: float,
    cyl_axis: list[float] | tuple[float, ...],
    *,
    placement: str,
    limit_area_mm2: float | None = None,
) -> list[float]:
    """Pick an anchor point guaranteed to sit on solid material of ``start_face``.

    For annular end faces (e.g. a threaded shaft with a central tapped bore), the
    CATIA face centroid lies in the air center of the bore — safe for centroid
    matchers, but ray/point pickers in SW/Creo can miss. When ``limit_area_mm2``
    indicates an inner hole or outer flange, shift radially into the solid annulus.
    """
    n = _norm(limit_normal)
    c = [float(x) for x in cyl_cog_mm]
    l_pt = [float(x) for x in limit_pt_mm]
    r_cyl = max(0.0, float(cyl_radius_mm))
    proj_dist = _dot([l_pt[i] - c[i] for i in range(3)], n)
    p0 = [c[i] + proj_dist * n[i] for i in range(3)]
    d_raw = [l_pt[i] - p0[i] for i in range(3)]
    d_n = _dot(d_raw, n)
    d_rad = [d_raw[i] - d_n * n[i] for i in range(3)]
    r_l = math.sqrt(sum(v * v for v in d_rad))
    if r_l > 1e-4:
        u_hat = [v / r_l for v in d_rad]
    else:
        u_hat = _orthonormal_perp(n)

    area = float(limit_area_mm2) if (limit_area_mm2 is not None and float(limit_area_mm2) > 0.0) else None
    disk_area = math.pi * r_cyl * r_cyl

    if placement == "external":
        if area is not None and r_cyl > 1e-6 and area > 1.05 * disk_area:
            # Outer flange / shoulder face: solid lies at r > R
            if r_l >= r_cyl + 0.5:
                return l_pt
            r_out = math.sqrt(r_cyl * r_cyl + area / math.pi)
            r_pick = r_cyl + min(0.35 * r_cyl, max(0.5, 0.25 * (r_out - r_cyl)))
            return [p0[i] + r_pick * u_hat[i] for i in range(3)]
        # Shaft end disk or annular ring with central bore: solid lies in (r_in, R)
        r_in = 0.0
        if area is not None and r_cyl > 1e-6 and area < 0.99 * disk_area:
            r_in = math.sqrt(max(0.0, r_cyl * r_cyl - area / math.pi))
        if r_cyl > 1e-6 and (r_in + 0.2) < r_l < (r_cyl - 0.2):
            return l_pt
        if r_cyl > 1e-6:
            r_pick = 0.5 * r_cyl if r_in <= 0.01 else 0.5 * (r_in + r_cyl)
            return [p0[i] + r_pick * u_hat[i] for i in range(3)]
        return l_pt

    # internal placement (bore end face): solid lies at r > R
    if r_cyl > 1e-6 and r_l >= r_cyl + 0.5:
        return l_pt
    if r_cyl > 1e-6:
        r_pick = r_cyl + min(0.5 * r_cyl, 2.0)
        return [p0[i] + r_pick * u_hat[i] for i in range(3)]
    return l_pt


def build_cosmetic_thread_node(
    nid: str,
    *,
    major_diameter_mm: float,
    pitch_mm: float,
    depth_mm: float,
    side_code: int,
    cyl_cog_mm: list[float],
    cyl_radius_mm: float,
    cyl_axis: list[float],
    limit_pt_mm: list[float],
    limit_normal: list[float],
    limit_area_mm2: float | None = None,
    cyl_span_mm: float | None = None,
    standard: str = "ISO_METRIC",
) -> dict[str, Any]:
    """Build a schema-valid Profile 1.4 Node #40 ``cosmetic_thread`` dict."""
    u_perp = _orthonormal_perp(cyl_axis)
    wall_mm = [cyl_cog_mm[i] + float(cyl_radius_mm) * u_perp[i] for i in range(3)]
    face_near_m = _non_zero_anchor(_rvec_m(wall_mm), cyl_axis)
    lim_dir = _rdir(limit_normal)
    placement = "external" if (float(cyl_radius_mm) * 2.0 >= float(major_diameter_mm) - 0.1) else "internal"
    solid_lim_mm = choose_solid_limit_face_point_mm(
        limit_pt_mm,
        lim_dir,
        cyl_cog_mm,
        cyl_radius_mm,
        cyl_axis,
        placement=placement,
        limit_area_mm2=limit_area_mm2,
    )
    lim_near_m = _non_zero_anchor(_rvec_m(solid_lim_mm), lim_dir)
    is_through = bool(
        cyl_span_mm is not None and float(cyl_span_mm) > 0.0 and float(depth_mm) >= float(cyl_span_mm) - 0.05
    )
    node: dict[str, Any] = {
        "id": nid,
        "type": "cosmetic_thread",
        "placement": placement,
        "face": {
            "kind": "cylinder",
            "near": face_near_m,
            "radius": _rm(mm_to_m(float(cyl_radius_mm))),
        },
        "start_face": {
            "kind": "plane",
            "near": lim_near_m,
            "dir": lim_dir,
        },
        "standard": str(standard),
        "designation": f"M{float(major_diameter_mm):g}x{float(pitch_mm):g}",
        "major_diameter": _rm(mm_to_m(float(major_diameter_mm))),
        "pitch": _rm(mm_to_m(float(pitch_mm))),
        "handedness": "left" if int(side_code) == 1 else "right",
    }
    if is_through:
        node["through"] = True
    else:
        node["depth"] = _rm(mm_to_m(float(depth_mm)))
    return node


def merge_user_pattern_into_hole_points(
    nodes: list[dict[str, Any]],
    *,
    seed_id: str,
    loc_points_m: list[list[float]],
    hole_id: str | None = None,
    name_to_node_id: dict[str, str] | None = None,
    seed_catia_name: str | None = None,
    pattern_catia_name: str | None = None,
) -> bool:
    """Merge a CATIA ``UserPattern`` locating-points list into a ``hole.points[]`` node.

    Supports both native ``hole`` seed nodes and single-circle cut ``extrude`` +
    preceding ``sketch`` pairs produced by ``lower_hole``. Returns True on merge.
    """
    if not loc_points_m:
        return False

    def _dedup_pts(base: list[float], extras: list[list[float]]) -> list[list[float]]:
        out = [[_rm(c) for c in base]]
        for p in extras:
            if all(math.sqrt(sum((p[i] - q[i]) ** 2 for i in range(3))) > 1e-6 for q in out):
                out.append([_rm(c) for c in p])
        return out

    idx = next((k for k, n in enumerate(nodes) if n.get("id") == seed_id), None)
    if idx is None:
        return False
    seed = nodes[idx]

    if seed.get("type") == "hole":
        base_pt = seed.get("point") or ((seed.get("points") or [None])[0])
        if not (isinstance(base_pt, list) and len(base_pt) == 3):
            return False
        seed["points"] = _dedup_pts(base_pt, loc_points_m)
        seed.pop("point", None)
        if name_to_node_id is not None and pattern_catia_name:
            name_to_node_id[pattern_catia_name] = str(seed["id"])
        return True

    if seed.get("type") == "extrude" and str(seed.get("operation") or "").lower() == "cut":
        sk_id = str(seed.get("sketch") or "")
        sk_idx = next((k for k, n in enumerate(nodes) if n.get("id") == sk_id and n.get("type") == "sketch"), None)
        if sk_idx is None:
            return False
        sk = nodes[sk_idx]
        prof = sk.get("profile") or []
        if len(prof) != 1 or str(prof[0].get("kind") or "").lower() != "circle":
            return False
        ent = prof[0]
        frame = sk.get("frame") or {}
        if not all(k in frame for k in ("origin", "xdir", "ydir")):
            return False
        org = [float(x) for x in frame["origin"]]
        u = [float(x) for x in frame["xdir"]]
        v = [float(x) for x in frame["ydir"]]
        cx = float(ent.get("cx", 0.0))
        cy = float(ent.get("cy", 0.0))
        seed_pt = [org[i] + cx * u[i] + cy * v[i] for i in range(3)]
        normal = _norm(_cross(u, v))
        # Determine cut direction along axis relative to reversed flag
        rev = bool(seed.get("reversed", False))
        axis = [_rm(-c if rev else c) for c in normal]
        # Ensure all locating points are strictly coplanar with seed_pt orthogonal to axis
        if any(abs(sum((p[i] - seed_pt[i]) * axis[i] for i in range(3))) > 1e-5 for p in loc_points_m):
            return False
        diam_m = float(ent["diameter"]) if "diameter" in ent else 2.0 * float(ent.get("radius", 0.0))
        if diam_m <= 0.0:
            return False
        hid = hole_id or str(seed["id"])
        hnode: dict[str, Any] = {
            "id": hid,
            "type": "hole",
            "points": _dedup_pts(seed_pt, loc_points_m),
            "axis": axis,
            "diameter": _rm(diam_m),
        }
        end_cond = str(seed.get("end") or "blind").lower()
        if end_cond == "through_all":
            hnode["through"] = True
        elif seed.get("depth") is not None:
            hnode["depth"] = _rm(float(seed["depth"]))
            hnode["through"] = False
        else:
            return False
        nodes[idx] = hnode
        # Only remove the preceding sketch if nothing else references it
        if sum(1 for n in nodes if n.get("sketch") == sk_id) == 0:
            nodes.pop(sk_idx)
        if name_to_node_id is not None:
            if seed_catia_name:
                name_to_node_id[seed_catia_name] = hid
            if pattern_catia_name:
                name_to_node_id[pattern_catia_name] = hid
        return True

    return False


def build_driving_arc_sketch_node(
    nid: str,
    *,
    origin_m: list[float],
    xdir: list[float],
    ydir: list[float],
    center_2d_m: tuple[float, float],
    radius_m: float,
    start_deg: float,
    end_deg: float,
    ref: dict[str, Any],
) -> dict[str, Any]:
    """Build a Profile 1.4 driving-radius ``arc_3point`` sketch node."""
    cx, cy = float(center_2d_m[0]), float(center_2d_m[1])
    r = float(radius_m)
    a1 = math.radians(float(start_deg))
    a2 = math.radians(float(end_deg))
    am = 0.5 * (a1 + a2)
    return {
        "id": nid,
        "type": "sketch",
        "ref": ref,
        "frame": {
            "origin": [_rm(c) for c in origin_m],
            "xdir": _rdir(xdir),
            "ydir": _rdir(ydir),
        },
        "profile": [
            {
                "kind": "arc_3point",
                "x1": _rm(cx + r * math.cos(a1)),
                "y1": _rm(cy + r * math.sin(a1)),
                "xm": _rm(cx + r * math.cos(am)),
                "ym": _rm(cy + r * math.sin(am)),
                "x2": _rm(cx + r * math.cos(a2)),
                "y2": _rm(cy + r * math.sin(a2)),
                "driving_radius": True,
                "lock_center": True,
                "lock_angles": True,
            }
        ],
    }


def build_attached_sketch_node(
    nid: str,
    *,
    attach_kind: str,
    curve_id: str,
    ratio: float,
    normal_offset_m: float,
    frame_origin_m: list[float],
    frame_xdir: list[float],
    frame_ydir: list[float],
    profile: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a Profile 1.4 ``sketch.ref.attach`` node preserving exact ``step_0`` frame."""
    r = max(0.0, min(1.0, float(ratio)))
    if abs(r) <= 1e-6:
        at_val: str | float = "start"
    elif abs(r - 1.0) <= 1e-6:
        at_val = "end"
    else:
        at_val = round(r, 9)
    attach: dict[str, Any] = {
        "kind": str(attach_kind),
        "curve": str(curve_id),
        "at": at_val,
    }
    if attach_kind == "point_on_curve" and abs(float(normal_offset_m)) > 1e-9:
        attach["normal_offset"] = _rm(float(normal_offset_m))
    return {
        "id": nid,
        "type": "sketch",
        "ref": {"attach": attach},
        "frame": {
            "origin": [_rm(c) for c in frame_origin_m],
            "xdir": _rdir(frame_xdir),
            "ydir": _rdir(frame_ydir),
        },
        "profile": profile,
    }


# ── Live CATIA V5 B30 SP0 COM readers ─────────────────────────────────────


def _find_body_face_by_brp(
    app: Any,
    doc: Any,
    part: Any,
    spa: Any,
    owner_body: Any,
    target_brp_key: str,
    extract_brp_fn: Any,
    *,
    want_geom: int,
) -> dict[str, Any] | None:
    """Match a ``Face`` on ``owner_body`` by balanced ``Brp:(...)`` key and measure it."""
    sel = doc.Selection
    sel.Clear()
    sel.Add(owner_body)
    search_topology(sel, "Face")
    found = int(sel.Count)
    matches: list[Any] = []
    for idx in range(1, found + 1):
        try:
            ref = sel.Item(idx).Reference
            if extract_brp_fn(str(ref.DisplayName)) == target_brp_key:
                matches.append(ref)
        except Exception:  # noqa: BLE001
            continue
    sel.Clear()
    for ref in matches:
        try:
            m = spa.GetMeasurable(ref)
            if int(m.GeometryName) != want_geom:
                continue
            if want_geom == 4:  # cylinder
                cog = [float(x) for x in _vb(app, "v14_cog", [m])]
                rad = float(m.Radius)
                ax = [float(x) for x in _vb(app, "v14_axis", [m])]
                try:
                    area_mm2: float | None = float(m.Area) * 1e6
                except Exception:  # noqa: BLE001
                    area_mm2 = None
                span_mm = (
                    area_mm2 / (2.0 * math.pi * rad)
                    if (area_mm2 is not None and area_mm2 > 0.0 and rad > 1e-6)
                    else None
                )
                return {"cog_mm": cog, "radius_mm": rad, "axis": ax, "area_mm2": area_mm2, "span_mm": span_mm}
            if want_geom == 7:  # plane
                pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m])]
                cog = [float(x) for x in _vb(app, "v14_cog", [m])]
                n_vec = list(_norm(_cross(pinfo[3:6], pinfo[6:9])))
                try:
                    area_mm2 = float(m.Area) * 1e6
                except Exception:  # noqa: BLE001
                    area_mm2 = None
                return {"point_mm": cog, "normal": n_vec, "area_mm2": area_mm2}
        except Exception:  # noqa: BLE001
            continue
    return None


def export_thread_shape(
    app: Any,
    doc: Any,
    part: Any,
    spa: Any,
    owner_body: Any,
    sh: Any,
    nid: str,
    extract_brp_fn: Any,
) -> dict[str, Any]:
    """Read a native CATIA ``Thread`` feature into a Profile 1.4 ``cosmetic_thread`` node."""
    diam_mm = float(sh.Diameter)
    pitch_mm = float(sh.Pitch)
    depth_mm = float(sh.Depth)
    side_code = int(getattr(sh, "Side", 0))
    lat_ref = sh.LateralFaceElement
    lim_ref = sh.LimitFaceElement
    lat_key = extract_brp_fn(str(lat_ref.DisplayName))
    lim_key = extract_brp_fn(str(lim_ref.DisplayName))
    if not lat_key or not lim_key:
        raise CodedError(
            f"Could not extract BRep keys for Thread '{getattr(sh, 'Name', '')}'.",
            code="THREAD_READ_FAILED",
            stage="export",
            modified=False,
        )
    cyl_info = _find_body_face_by_brp(app, doc, part, spa, owner_body, lat_key, extract_brp_fn, want_geom=4)
    pln_info = _find_body_face_by_brp(app, doc, part, spa, owner_body, lim_key, extract_brp_fn, want_geom=7)
    if cyl_info is None or pln_info is None:
        raise CodedError(
            f"Could not measure cylindrical/limit faces for Thread '{getattr(sh, 'Name', '')}'.",
            code="THREAD_READ_FAILED",
            stage="export",
            modified=False,
        )
    return build_cosmetic_thread_node(
        nid,
        major_diameter_mm=diam_mm,
        pitch_mm=pitch_mm,
        depth_mm=depth_mm,
        side_code=side_code,
        cyl_cog_mm=cyl_info["cog_mm"],
        cyl_radius_mm=cyl_info["radius_mm"],
        cyl_axis=cyl_info["axis"],
        limit_pt_mm=pln_info["point_mm"],
        limit_normal=pln_info["normal"],
        limit_area_mm2=pln_info.get("area_mm2"),
        cyl_span_mm=cyl_info.get("span_mm"),
    )


def read_user_pattern_loc_points_m(app: Any, loc_sketch: Any) -> list[list[float]]:
    """Read all non-origin/non-construction ``Point2D`` elements from a locating sketch in world m."""
    axes_list = read_absolute_axes(app, [loc_sketch])
    if not axes_list:
        raise CodedError(
            f"Could not read absolute axes for locating sketch {getattr(loc_sketch, 'Name', '')!r}.",
            code="USER_PATTERN_READ_FAILED",
            stage="export",
            modified=False,
        )
    origin_mm, h_vec, v_vec = axes_list[0]
    pts_m: list[list[float]] = []
    elems = loc_sketch.GeometricElements
    for idx in range(1, int(elems.Count) + 1):
        el = elems.Item(idx)
        try:
            tn = str(_vb(app, "v14_typename", [el]) or "")
        except Exception:  # noqa: BLE001
            continue
        if tn != "Point2D":
            continue
        try:
            if bool(getattr(el, "Construction", False)):
                continue
        except Exception:  # noqa: BLE001
            pass
        try:
            xy = _vb(app, "v14_pt2d", [el])
            u_mm, v_mm = float(xy[0]), float(xy[1])
            w_mm = [origin_mm[i] + u_mm * h_vec[i] + v_mm * v_vec[i] for i in range(3)]
            pts_m.append(_rvec_m(w_mm))
        except Exception:  # noqa: BLE001
            continue
    return pts_m


def _read_point_3d_mm(app: Any, part: Any, spa: Any, obj: Any) -> list[float]:
    m = spa.GetMeasurable(part.CreateReferenceFromObject(obj))
    return [float(x) for x in _vb(app, "v14_pt3d", [m])]


def _find_by_ref(part: Any, ref: Any) -> Any | None:
    name = str(getattr(ref, "DisplayName", None) or getattr(ref, "Name", None) or "").strip()
    if not name:
        return None
    try:
        return part.FindObjectByName(name)
    except Exception:  # noqa: BLE001
        return None


def export_gsd_driving_circle(
    app: Any,
    part: Any,
    spa: Any,
    hs_obj: Any,
    nid: str,
    classify_ref_fn: Any,
) -> dict[str, Any]:
    """Export a GSD ``HybridShapeCircleCtrRad`` as a Profile 1.4 driving-radius sketch node."""
    ctr_obj = _find_by_ref(part, hs_obj.Center)
    sup_obj = _find_by_ref(part, hs_obj.Support)
    ctr_mm = _read_point_3d_mm(app, part, spa, ctr_obj) if ctr_obj is not None else [0.0, 0.0, 0.0]
    if sup_obj is not None:
        m_sup = spa.GetMeasurable(part.CreateReferenceFromObject(sup_obj))
        pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m_sup])]
        p_org_mm = pinfo[0:3]
        xdir = _rdir(pinfo[3:6])
        ydir = _rdir(pinfo[6:9])
    else:
        p_org_mm = [0.0, 0.0, 0.0]
        xdir = [1.0, 0.0, 0.0]
        ydir = [0.0, 1.0, 0.0]
    # Project center into plane local 2D meters
    d_mm = [ctr_mm[i] - p_org_mm[i] for i in range(3)]
    cx_m = mm_to_m(_dot(d_mm, xdir))
    cy_m = mm_to_m(_dot(d_mm, ydir))
    r_m = mm_to_m(float(hs_obj.Radius.Value))
    a1 = float(hs_obj.StartAngle.Value)
    a2 = float(hs_obj.EndAngle.Value)
    org_m = _rvec_m(p_org_mm)
    return build_driving_arc_sketch_node(
        nid,
        origin_m=org_m,
        xdir=xdir,
        ydir=ydir,
        center_2d_m=(cx_m, cy_m),
        radius_m=r_m,
        start_deg=a1,
        end_deg=a2,
        ref=classify_ref_fn(org_m, xdir, ydir),
    )


def _trace_plane_attach(
    app: Any,
    part: Any,
    spa: Any,
    pln_obj: Any,
    export_curve_fn: Any,
) -> tuple[str, str, float, float, list[float], list[float], list[float]] | None:
    """Trace a GSD plane back to ``(attach_kind, curve_id, ratio, normal_offset_m, org_mm, xdir, ydir)``."""
    tn = str(_vb(app, "v14_typename", [pln_obj]) or "")
    normal_offset_mm = 0.0
    if tn == "HybridShapePlaneOffset":
        raw_off = float(pln_obj.Offset.Value)
        orient = int(getattr(pln_obj, "Orientation", 1))
        base_obj = _find_by_ref(part, pln_obj.Plane)
        if base_obj is None:
            return None
        base_tn = str(_vb(app, "v14_typename", [base_obj]) or "")
        if base_tn != "HybridShapePlaneOffsetPt":
            return None
        pt_on_crv = _find_by_ref(part, base_obj.Point)
        orient_pln = _find_by_ref(part, base_obj.Plane)
        if pt_on_crv is None:
            return None
        curve_obj = _find_by_ref(part, pt_on_crv.Curve)
        ratio = float(pt_on_crv.Ratio.Value)
        curve_id = export_curve_fn(curve_obj) if curve_obj is not None else None
        if not curve_id:
            return None
        # Compute exact plane axes from final pln_obj and exact signed normal_offset from pt_on_crv
        m_pln = spa.GetMeasurable(part.CreateReferenceFromObject(pln_obj))
        pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m_pln])]
        if orient_pln is not None:
            m_op = spa.GetMeasurable(part.CreateReferenceFromObject(orient_pln))
            op_info = [float(x) for x in _vb(app, "v14_plane_info", [m_op])]
            xdir = _rdir(op_info[3:6])
            ydir = _rdir(op_info[6:9])
        else:
            xdir = _rdir(pinfo[3:6])
            ydir = _rdir(pinfo[6:9])
        p_norm = _norm(_cross(xdir, ydir))
        pt_mm = _read_point_3d_mm(app, part, spa, pt_on_crv)
        dist_mm = _dot([pinfo[i] - pt_mm[i] for i in range(3)], p_norm)
        if abs(dist_mm) > 1e-6:
            normal_offset_mm = dist_mm
        else:
            normal_offset_mm = raw_off if orient >= 0 else -raw_off
        proj_org_mm = [pt_mm[i] + normal_offset_mm * p_norm[i] for i in range(3)]
        return ("point_on_curve", curve_id, ratio, mm_to_m(normal_offset_mm), proj_org_mm, xdir, ydir)

    if tn == "HybridShapePlaneOffsetPt":
        pt_on_crv = _find_by_ref(part, pln_obj.Point)
        orient_pln = _find_by_ref(part, pln_obj.Plane)
        if pt_on_crv is None:
            return None
        curve_obj = _find_by_ref(part, pt_on_crv.Curve)
        ratio = float(pt_on_crv.Ratio.Value)
        curve_id = export_curve_fn(curve_obj) if curve_obj is not None else None
        if not curve_id:
            return None
        m_pln = spa.GetMeasurable(part.CreateReferenceFromObject(orient_pln or pln_obj))
        pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m_pln])]
        xdir = _rdir(pinfo[3:6])
        ydir = _rdir(pinfo[6:9])
        pt_mm = _read_point_3d_mm(app, part, spa, pt_on_crv)
        return ("point_on_curve", curve_id, ratio, 0.0, pt_mm, xdir, ydir)

    if tn == "HybridShapePlaneNormal":
        pt_on_crv = _find_by_ref(part, pln_obj.Point)
        curve_obj = _find_by_ref(part, pln_obj.Curve)
        if pt_on_crv is None or curve_obj is None:
            return None
        ratio = float(pt_on_crv.Ratio.Value)
        curve_id = export_curve_fn(curve_obj)
        if not curve_id:
            return None
        m_pln = spa.GetMeasurable(part.CreateReferenceFromObject(pln_obj))
        pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m_pln])]
        xdir = _rdir(pinfo[3:6])
        ydir = _rdir(pinfo[6:9])
        pt_mm = _read_point_3d_mm(app, part, spa, pt_on_crv)
        return ("curve_normal", curve_id, ratio, 0.0, pt_mm, xdir, ydir)

    return None


def export_gsd_attached_wire(
    app: Any,
    part: Any,
    spa: Any,
    wire_obj: Any,
    nid: str,
    export_curve_fn: Any,
) -> tuple[dict[str, Any], list[float]] | None:
    """Export a curve-attached GSD ``Circle3Points`` / ``Spline`` / ``Polyline`` to ``sketch.ref.attach``.

    Returns ``(sketch_node, plane_normal_unit)`` or ``None`` if not a supported attached wire.
    """
    tn = str(_vb(app, "v14_typename", [wire_obj]) or "")
    pt_objs: list[Any] = []
    if tn == "HybridShapeCircle3Points":
        for attr in ("Element1", "Element2", "Element3"):
            po = _find_by_ref(part, getattr(wire_obj, attr))
            if po is not None:
                pt_objs.append(po)
    elif tn == "HybridShapePolyline":
        nb = int(wire_obj.NumberOfElements)
        for idx in range(1, nb + 1):
            dn = str(_vb(app, "v14_pl_el", [wire_obj, idx]) or "").strip()
            if dn:
                po = part.FindObjectByName(dn)
                if po is not None:
                    pt_objs.append(po)
    elif tn == "HybridShapeSpline":
        nb = int(wire_obj.GetNbControlPoint())
        for idx in range(1, nb + 1):
            dn = str(_vb(app, "v14_sp_pt", [wire_obj, idx]) or "").strip()
            if dn:
                po = part.FindObjectByName(dn)
                if po is not None:
                    pt_objs.append(po)
    else:
        return None

    if not pt_objs:
        return None
    pln_obj = _find_by_ref(part, pt_objs[0].Plane)
    if pln_obj is None:
        return None
    traced = _trace_plane_attach(app, part, spa, pln_obj, export_curve_fn)
    if traced is None:
        return None
    attach_kind, curve_id, ratio, normal_offset_m, org_mm, xdir, ydir = traced
    normal = list(_norm(_cross(xdir, ydir)))

    pts_2d_m: list[tuple[float, float]] = []
    for po in pt_objs:
        pmm = _read_point_3d_mm(app, part, spa, po)
        d_mm = [pmm[i] - org_mm[i] for i in range(3)]
        pts_2d_m.append((_rm(mm_to_m(_dot(d_mm, xdir))), _rm(mm_to_m(_dot(d_mm, ydir)))))

    if tn == "HybridShapeCircle3Points" and len(pts_2d_m) == 3:
        p1, pm, p2 = pts_2d_m
        prof = [{
            "kind": "arc_3point",
            "x1": p1[0], "y1": p1[1],
            "xm": pm[0], "ym": pm[1],
            "x2": p2[0], "y2": p2[1],
        }]
    elif tn == "HybridShapeSpline" and len(pts_2d_m) >= 3:
        is_closed = int(wire_obj.GetClosure()) == 1
        flat: list[float] = []
        for ux, vy in pts_2d_m:
            flat.extend([ux, vy])
        prof = [{"kind": "spline", "closed": is_closed, "points": flat}]
    elif tn == "HybridShapePolyline" and len(pts_2d_m) >= 3:
        is_closed = bool(getattr(wire_obj, "Closure", False))
        if is_closed and len(pts_2d_m) == 4:
            us = [p[0] for p in pts_2d_m]
            vs = [p[1] for p in pts_2d_m]
            u_min, u_max = min(us), max(us)
            v_min, v_max = min(vs), max(vs)
            prof = [{
                "kind": "rectangle",
                "cx": _rm(0.5 * (u_min + u_max)),
                "cy": _rm(0.5 * (v_min + v_max)),
                "width": _rm(u_max - u_min),
                "height": _rm(v_max - v_min),
            }]
        else:
            prof = []
            cnt = len(pts_2d_m)
            for idx in range(cnt if is_closed else cnt - 1):
                a = pts_2d_m[idx]
                b = pts_2d_m[(idx + 1) % cnt]
                prof.append({"kind": "line", "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1]})
    else:
        return None

    node = build_attached_sketch_node(
        nid,
        attach_kind=attach_kind,
        curve_id=curve_id,
        ratio=ratio,
        normal_offset_m=normal_offset_m,
        frame_origin_m=_rvec_m(org_mm),
        frame_xdir=xdir,
        frame_ydir=ydir,
        profile=prof,
    )
    return node, normal


def find_closed_gsd_wire_for_extrude(
    app: Any,
    part: Any,
    spa: Any,
    ext_shape: Any,
    used_wire_names: set[str],
) -> tuple[Any, list[float]] | None:
    """Match a ``PadFromRef`` / ``PocketFromRef`` (unreadable ``.Sketch``) to a closed GSD wire."""
    try:
        d_raw = _vb(app, "v14_ext_dir", [ext_shape])
        d_unit = list(_norm([float(x) for x in d_raw]))
    except Exception:  # noqa: BLE001
        return None

    cands: list[tuple[float, Any, list[float]]] = []
    for hbi in range(1, int(part.HybridBodies.Count) + 1):
        hb = part.HybridBodies.Item(hbi)
        for j in range(1, int(hb.HybridShapes.Count) + 1):
            hs = hb.HybridShapes.Item(j)
            hname = str(getattr(hs, "Name", "") or "")
            if not hname or hname in used_wire_names:
                continue
            try:
                tn = str(_vb(app, "v14_typename", [hs]) or "")
            except Exception:  # noqa: BLE001
                continue
            if tn == "HybridShapeSpline":
                try:
                    if int(hs.GetClosure()) != 1:
                        continue
                    dn = str(_vb(app, "v14_sp_pt", [hs, 1]) or "")
                    po = part.FindObjectByName(dn) if dn else None
                except Exception:  # noqa: BLE001
                    continue
            elif tn == "HybridShapePolyline":
                try:
                    if not bool(getattr(hs, "Closure", False)):
                        continue
                    dn = str(_vb(app, "v14_pl_el", [hs, 1]) or "")
                    po = part.FindObjectByName(dn) if dn else None
                except Exception:  # noqa: BLE001
                    continue
            else:
                continue
            if po is None:
                continue
            pln_obj = _find_by_ref(part, po.Plane)
            if pln_obj is None:
                continue
            try:
                m_pln = spa.GetMeasurable(part.CreateReferenceFromObject(pln_obj))
                pinfo = [float(x) for x in _vb(app, "v14_plane_info", [m_pln])]
                p_norm = list(_norm(_cross(pinfo[3:6], pinfo[6:9])))
                align = abs(_dot(p_norm, d_unit))
                if align >= 0.99:
                    cands.append((align, hs, p_norm))
            except Exception:  # noqa: BLE001
                continue
    if not cands:
        return None
    cands.sort(key=lambda t: -t[0])
    return cands[0][1], cands[0][2]
