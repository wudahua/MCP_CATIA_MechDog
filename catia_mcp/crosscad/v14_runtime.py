# -*- coding: utf-8 -*-
"""Internal runtime dispatchers for CrossCAD-IR Profile 1.4 features (RFC-003 Stage 3).

Handles ``_catia_*`` internal plan steps emitted by ``compiler.py`` without adding
new public MCP tool names (preserving the 177-tool contract):
  * ``_catia_cosmetic_thread`` -> ``ShapeFactory.AddNewThreadWithRef`` (``P0-A2``)
  * ``_catia_assoc_attached_profile`` -> pure GSD associative wireframe chain (``P0-A5-2``)
  * ``_catia_pad_from_ref`` / ``_catia_pocket_from_ref`` -> ``AddNewPadFromRef`` / ``AddNewPocketFromRef``
"""

from __future__ import annotations

import math
from typing import Any

from catia_mcp.crosscad.units import _dot, _norm, m_to_mm, vec_m_to_mm
from catia_mcp.results import (
    ArgumentRejected,
    CodedError,
    PreconditionRejected,
    success_result,
)
from catia_mcp.tools.gsd.wireframe import (
    build_associative_plane_on_curve,
    build_plane3pts,
    build_point_on_plane_ref,
)
from catia_mcp.tools.measurement.helpers import read_measurable_array
from catia_mcp.tools.part_design.holes_and_patterns import create_cosmetic_thread_feature


def _ensure_geoset(part: Any, name: str = "Geometry") -> Any:
    hbs = part.HybridBodies
    if int(hbs.Count) >= 1:
        for i in range(1, int(hbs.Count) + 1):
            hb = hbs.Item(i)
            if str(getattr(hb, "Name", "")) == name:
                return hb
        return hbs.Item(1)
    hb = hbs.Add()
    try:
        hb.Name = name
    except Exception:  # noqa: BLE001
        pass
    return hb


def _measure_body_volume_mm3(conn: Any, part: Any, body: Any) -> float | None:
    try:
        spa = part.Parent.GetWorkbench("SPAWorkbench")
    except Exception:  # noqa: BLE001
        try:
            spa = conn.app.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001
            return None
    try:
        return float(spa.GetMeasurable(part.CreateReferenceFromObject(body)).Volume) * 1e9
    except Exception:  # noqa: BLE001
        return None


def _dist3(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def _delete_objs(part: Any, objs: list[Any]) -> None:
    try:
        sel = part.Parent.Selection
        for obj in objs:
            try:
                sel.Clear()
                sel.Add(obj)
                sel.Delete()
            except Exception:  # noqa: BLE001
                continue
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _find_part_design_tool(tool_router: dict[str, Any]) -> Any:
    pd = tool_router.get("catia_draft") or tool_router.get("catia_fillet")
    if pd is None:
        raise CodedError(
            "PartDesign tools are not available in this server profile.",
            code="TOOL_NOT_FOUND",
            stage="execute",
        )
    return pd


def _select_face_ref_by_anchor(
    pd: Any,
    part: Any,
    body: Any,
    anchor: dict[str, Any],
    *,
    expect_kind: str,
) -> tuple[str, Any, dict[str, Any]]:
    """Resolve a BRep ``Face.N`` reference matching an SI-converted ``near_mm`` anchor."""
    near_mm = anchor.get("near_mm")
    if not (isinstance(near_mm, (list, tuple)) and len(near_mm) == 3):
        raise PreconditionRejected(
            f"cosmetic_thread requires valid {expect_kind} anchor 'near_mm'.",
            code="GAP_EXT_PRECONDITION_FAILED",
            stage="validate",
        )
    faces_raw = pd._list_faces()
    faces_payload = (
        faces_raw["data"]
        if isinstance(faces_raw, dict) and "ok" in faces_raw and isinstance(faces_raw.get("data"), dict)
        else faces_raw
    )
    faces = faces_payload.get("faces") if isinstance(faces_payload, dict) else faces_payload
    if not isinstance(faces, list) or not faces:
        raise PreconditionRejected(
            "Active body exposes no BRep faces for cosmetic_thread.",
            code="GAP_EXT_PRECONDITION_FAILED",
            stage="validate",
        )

    want_dir = anchor.get("dir")
    want_r = anchor.get("radius_mm")
    cands: list[tuple[float, dict[str, Any]]] = []
    for f in faces:
        ftype = str(f.get("type") or f.get("kind") or "").lower()
        if expect_kind == "cylinder" and ("cyl" not in ftype and "圆柱" not in ftype and f.get("radius_mm") is None):
            # Still allow if type unknown and radius matches later
            pass
        if expect_kind == "plane" and ("plane" not in ftype and "平面" not in ftype and f.get("normal") is None):
            continue
        if expect_kind == "plane" and isinstance(want_dir, (list, tuple)) and len(want_dir) == 3:
            fn = f.get("normal")
            if isinstance(fn, (list, tuple)) and len(fn) == 3:
                fmag = math.sqrt(sum(float(x) ** 2 for x in fn))
                wmag = math.sqrt(sum(float(x) ** 2 for x in want_dir))
                if fmag > 1e-9 and wmag > 1e-9:
                    dot_n = abs(sum(float(fn[i]) * float(want_dir[i]) for i in range(3)) / (fmag * wmag))
                    if dot_n < 0.99:
                        continue
        if expect_kind == "cylinder" and want_r is not None and f.get("radius_mm") is not None:
            if abs(float(f["radius_mm"]) - float(want_r)) > 0.25:
                continue
        c_pt = f.get("centroid") or f.get("point")
        if isinstance(c_pt, (list, tuple)) and len(c_pt) == 3:
            d = _dist3(c_pt, near_mm)
        else:
            d = 1e9
        cands.append((d, f))

    # Also try CATIA's native SPA distance selector when available (accurate on cylinder faces).
    selected_name: str | None = None
    selected_meta: dict[str, Any] = {}
    try:
        spa = pd._topo_measure(part)
        cells, _ = pd._topology_cells("Face", body)
        sel_spec: dict[str, Any] = {"near": [float(x) for x in near_mm], "near_tolerance": 2.0}
        if expect_kind == "plane" and isinstance(want_dir, (list, tuple)) and len(want_dir) == 3:
            sel_spec["normal"] = [float(x) for x in want_dir]
        hits = pd._select_faces(spa, cells, [sel_spec])
        if hits:
            hit_name = str(hits[0][0])
            selected_name = hit_name
            selected_meta = next((f for f in faces if str(f.get("name")) == hit_name), {})
    except Exception:  # noqa: BLE001 - fall back to list_faces distance ranking
        selected_name = None

    if selected_name is None:
        if not cands:
            raise PreconditionRejected(
                f"No {expect_kind} face matched anchor near {near_mm} mm for cosmetic_thread.",
                code="GAP_EXT_PRECONDITION_FAILED",
                stage="validate",
            )
        cands.sort(key=lambda pair: pair[0])
        selected_meta = cands[0][1]
        selected_name = str(selected_meta["name"])

    idx = pd._topo_index(selected_name, "Face")
    face_ref = pd._topo_reference("Face", idx)
    return selected_name, face_ref, selected_meta


def resolve_through_thread_bounds(
    faces: list[dict[str, Any]],
    cyl_meta: dict[str, Any],
    anchor_near_mm: list[float] | tuple[float, ...],
) -> tuple[dict[str, Any], float] | None:
    """Resolve a planar end-cap ``start_face`` and axial ``depth_mm`` for ``through: true`` threads.

    Pure/offline-testable helper over ``catia_list_faces`` face dicts.
    """
    cyl_axis = cyl_meta.get("axis") or cyl_meta.get("normal") or cyl_meta.get("direction")
    cyl_ctr = cyl_meta.get("centroid") or anchor_near_mm
    if not (isinstance(cyl_ctr, (list, tuple)) and len(cyl_ctr) == 3):
        return None
    if isinstance(cyl_axis, (list, tuple)) and len(cyl_axis) == 3:
        ax_mag = math.sqrt(sum(float(x) ** 2 for x in cyl_axis))
        ax_vec = [float(x) / ax_mag for x in cyl_axis] if ax_mag > 1e-9 else None
    else:
        ax_vec = None

    planes: list[tuple[float, float, dict[str, Any]]] = []
    for f in faces:
        ftype = str(f.get("type") or f.get("kind") or "").lower()
        if "plane" not in ftype and "平面" not in ftype and f.get("normal") is None:
            continue
        fn = f.get("normal")
        fc = f.get("centroid") or f.get("point")
        if not (
            isinstance(fn, (list, tuple))
            and len(fn) == 3
            and isinstance(fc, (list, tuple))
            and len(fc) == 3
        ):
            continue
        fmag = math.sqrt(sum(float(x) ** 2 for x in fn))
        if fmag <= 1e-9:
            continue
        n_unit = [float(x) / fmag for x in fn]
        if ax_vec is not None:
            if abs(sum(n_unit[i] * ax_vec[i] for i in range(3))) < 0.99:
                continue
        else:
            # Without explicit cylinder axis, require planar normal to be roughly cardinal
            if max(abs(c) for c in n_unit) < 0.99:
                continue
        # Signed projection along plane normal relative to anchor_near_mm
        dist_plane = sum((float(fc[i]) - float(cyl_ctr[i])) * n_unit[i] for i in range(3))
        planes.append((dist_plane, _dist3(fc, cyl_ctr), f))

    if not planes:
        return None
    # Group by compatible normal direction (prefer planes parallel to cyl_axis or nearest face's axis)
    planes.sort(key=lambda t: t[1])
    best_f = planes[0][2]
    ref_n_raw = best_f["normal"]
    rmag = math.sqrt(sum(float(x) ** 2 for x in ref_n_raw))
    ref_n = [float(x) / rmag for x in ref_n_raw]

    # Collect axial positions of all planes parallel to ref_n that overlap laterally near the cylinder
    cyl_r = float(cyl_meta.get("radius_mm") or 0.0)
    axial_entries: list[tuple[float, dict[str, Any]]] = []
    for _, _, pf in planes:
        pn = pf["normal"]
        pmag = math.sqrt(sum(float(x) ** 2 for x in pn))
        if pmag <= 1e-9:
            continue
        p_unit = [float(x) / pmag for x in pn]
        if abs(sum(p_unit[i] * ref_n[i] for i in range(3))) < 0.99:
            continue
        pc = pf.get("centroid") or pf.get("point")
        diff = [float(pc[i]) - float(cyl_ctr[i]) for i in range(3)]
        s = sum(diff[i] * ref_n[i] for i in range(3))
        perp = math.sqrt(max(0.0, sum(d * d for d in diff) - s * s))
        if cyl_r > 0.0 and perp > max(cyl_r * 3.0, 20.0):
            continue
        axial_entries.append((s, pf))

    if not axial_entries:
        return None
    axial_entries.sort(key=lambda item: item[0])
    # Pick the closest negative and positive bounding planes relative to cyl_ctr (s=0)
    neg = [e for e in axial_entries if e[0] <= 1e-3]
    pos = [e for e in axial_entries if e[0] >= -1e-3]
    if neg and pos and (pos[0][0] - neg[-1][0]) > 1e-3:
        cap_face = pos[0][1]
        depth_mm = float(pos[0][0] - neg[-1][0])
    elif len(axial_entries) >= 2 and (axial_entries[-1][0] - axial_entries[0][0]) > 1e-3:
        cap_face = axial_entries[-1][1]
        depth_mm = float(axial_entries[-1][0] - axial_entries[0][0])
    elif cyl_meta.get("length_mm"):
        cap_face = best_f
        depth_mm = float(cyl_meta["length_mm"])
    else:
        return None
    return cap_face, round(depth_mm, 6)


def exec_cosmetic_thread(
    conn: Any,
    part: Any,
    tool_router: dict[str, Any],
    args: dict[str, Any],
) -> dict[str, Any]:
    """Execute RFC-003 Node #40 ``cosmetic_thread`` via ``ShapeFactory.AddNewThreadWithRef``."""
    pd = _find_part_design_tool(tool_router)
    body = conn.get_active_part_body()
    part.InWorkObject = body

    face_anchor = args.get("face") or {}
    lat_name, lat_ref, lat_meta = _select_face_ref_by_anchor(
        pd, part, body, face_anchor, expect_kind="cylinder"
    )

    depth_mm = args.get("depth_mm")
    sf_anchor = args.get("start_face")
    if isinstance(sf_anchor, dict) and sf_anchor.get("near_mm"):
        lim_name, lim_ref, _ = _select_face_ref_by_anchor(
            pd, part, body, sf_anchor, expect_kind="plane"
        )
    elif bool(args.get("through", False)):
        faces_raw = pd._list_faces()
        faces_payload = (
            faces_raw["data"]
            if isinstance(faces_raw, dict) and "ok" in faces_raw and isinstance(faces_raw.get("data"), dict)
            else faces_raw
        )
        faces = faces_payload.get("faces") if isinstance(faces_payload, dict) else faces_payload
        bounds = resolve_through_thread_bounds(
            faces if isinstance(faces, list) else [],
            lat_meta,
            face_anchor.get("near_mm") or [0.0, 0.0, 0.0],
        )
        if bounds is None:
            raise PreconditionRejected(
                "Could not resolve planar end-cap face & span for through cosmetic_thread on CATIA B30.",
                code="GAP_EXT_PRECONDITION_FAILED",
                stage="validate",
            )
        cap_meta, inferred_depth = bounds
        lim_name = str(cap_meta["name"])
        lim_ref = pd._topo_reference("Face", pd._topo_index(lim_name, "Face"))
        if depth_mm is None:
            depth_mm = inferred_depth
    else:
        raise PreconditionRejected(
            "cosmetic_thread without start_face is only supported when through=true on CATIA B30.",
            code="GAP_EXT_PRECONDITION_FAILED",
            stage="validate",
        )

    if depth_mm is None and bool(args.get("through", False)):
        faces_raw = pd._list_faces()
        faces_payload = (
            faces_raw["data"]
            if isinstance(faces_raw, dict) and "ok" in faces_raw and isinstance(faces_raw.get("data"), dict)
            else faces_raw
        )
        faces = faces_payload.get("faces") if isinstance(faces_payload, dict) else faces_payload
        bounds = resolve_through_thread_bounds(
            faces if isinstance(faces, list) else [],
            lat_meta,
            face_anchor.get("near_mm") or [0.0, 0.0, 0.0],
        )
        if bounds is not None:
            depth_mm = bounds[1]

    if depth_mm is None:
        if lat_meta.get("length_mm"):
            depth_mm = float(lat_meta["length_mm"])
        else:
            raise PreconditionRejected(
                "cosmetic_thread requires explicit depth_mm when cylinder length cannot be read.",
                code="GAP_EXT_PRECONDITION_FAILED",
                stage="validate",
            )

    res = create_cosmetic_thread_feature(
        part,
        lat_ref,
        lim_ref,
        thread_diameter_mm=float(args["major_diameter_mm"]),
        thread_pitch_mm=float(args["pitch_mm"]),
        thread_depth_mm=float(depth_mm),
        thread_side=str(args.get("handedness") or "right"),
        standard=str(args.get("standard") or "NoStandard"),
        measure_volume_mm3=lambda: _measure_body_volume_mm3(conn, part, body) or 0.0,
    )
    dv = float(res.get("volume_delta_mm3", 0.0))
    if abs(dv) > 1e-3:
        raise CodedError(
            f"Cosmetic thread '{res.get('feature_name')}' violated ΔV=0 invariant (ΔV={dv} mm3).",
            code="COSMETIC_THREAD_VOLUME_CHANGED",
            stage="verify",
            modified=True,
        )
    return success_result(
        "catia_execute_ir",
        (
            f"Cosmetic thread created via AddNewThreadWithRef: '{res['feature_name']}' "
            f"({args.get('designation')}, ΔV={dv} mm3)."
        ),
        data={
            **res,
            "lateral_face": lat_name,
            "limit_face": lim_name,
        },
        modified=True,
    )


def _read_point_coords_mm(conn: Any, part: Any, pt_obj: Any) -> list[float]:
    spa = part.Parent.GetWorkbench("SPAWorkbench")
    m = spa.GetMeasurable(part.CreateReferenceFromObject(pt_obj))
    return [float(c) for c in read_measurable_array(conn.app, m, "GetPoint", 3)]


def _map_ir_2d_to_plane_uv(
    u_ir_mm: float,
    v_ir_mm: float,
    u_vec: list[float],
    v_vec: list[float],
    h_catia: list[float],
    v_catia: list[float],
) -> tuple[float, float]:
    uc = u_ir_mm * _dot(u_vec, h_catia) + v_ir_mm * _dot(v_vec, h_catia)
    vc = u_ir_mm * _dot(u_vec, v_catia) + v_ir_mm * _dot(v_vec, v_catia)
    return uc, vc


def _extract_spline_pts_mm(ent: dict[str, Any]) -> tuple[list[tuple[float, float]], bool]:
    is_closed = bool(ent.get("closed", False))
    raw = ent.get("points") or ent.get("through_points") or []
    pts: list[tuple[float, float]] = []
    if raw and isinstance(raw[0], (list, tuple)):
        pts = [(m_to_mm(float(p[0])), m_to_mm(float(p[1]))) for p in raw]
    elif len(raw) >= 4 and len(raw) % 2 == 0:
        pts = [
            (m_to_mm(float(raw[i])), m_to_mm(float(raw[i + 1])))
            for i in range(0, len(raw), 2)
        ]
    if is_closed and len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= 1e-4:
        pts = pts[:-1]
    return pts, is_closed


def exec_assoc_attached_profile(
    conn: Any,
    part: Any,
    tool_router: dict[str, Any],
    args: dict[str, Any],
) -> dict[str, Any]:
    """Build an associative GSD wireframe profile anchored to an earlier curve (``P0-A5-2``)."""
    del tool_router
    nid = str(args["name"])
    attach = args["attach"]
    frame = args["frame"]
    profile = args.get("profile") or []
    if len(profile) != 1 or not isinstance(profile[0], dict):
        raise ArgumentRejected(
            f"Associative attached sketch '{nid}' requires exactly 1 profile entity.",
            code="BAD_ARGUMENT",
            stage="validate",
        )
    ent = profile[0]
    ekind = str(ent.get("kind") or "").lower()
    if ekind not in ("arc_3point", "rectangle", "spline", "circle"):
        raise ArgumentRejected(
            f"Unsupported associative profile entity kind {ekind!r} in '{nid}'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    geoset = _ensure_geoset(part)
    hsf = part.HybridShapeFactory

    curve_id = str(attach["curve"])
    curve_obj = part.FindObjectByName(curve_id)
    if curve_obj is None:
        raise CodedError(
            f"Referenced curve '{curve_id}' not found for attached sketch '{nid}'.",
            code="FEATURE_NOT_FOUND",
            stage="execute",
        )
    curve_ref = part.CreateReferenceFromObject(curve_obj)

    raw_at = attach.get("at", "start")
    if isinstance(raw_at, str):
        ratio = 0.0 if raw_at.lower() == "start" else 1.0
    else:
        ratio = float(raw_at)
    if args.get("curve_reversed"):
        ratio = 1.0 - ratio

    frame_origin_mm = vec_m_to_mm(frame["origin"])
    u_vec = list(_norm([float(x) for x in frame["xdir"]]))
    v_vec = list(_norm([float(x) for x in frame["ydir"]]))

    kind = str(attach["kind"]).strip().lower()
    normal_offset_mm = m_to_mm(float(attach.get("normal_offset", 0.0) or 0.0))

    if kind == "curve_normal":
        built = build_associative_plane_on_curve(
            part,
            geoset,
            curve_ref,
            ratio,
            mode="curve_normal",
            name=f"{nid}_pln",
        )
        origin_pt = built["point"]
        final_pln = built["plane"]
    elif kind == "point_on_curve":
        orient_pln = build_plane3pts(
            part,
            geoset,
            [0.0, 0.0, 0.0],
            u_vec,
            v_vec,
            name=f"{nid}_orient",
        )
        built = build_associative_plane_on_curve(
            part,
            geoset,
            curve_ref,
            ratio,
            mode="point_on_curve",
            ref_plane=orient_pln,
            normal_offset_mm=normal_offset_mm,
            name=f"{nid}_pln",
        )
        final_pln = built["plane"]
        if abs(normal_offset_mm) > 1e-9:
            pt_ref = part.CreateReferenceFromObject(built["point"])
            pln_ref_tmp = part.CreateReferenceFromObject(final_pln)
            proj_pt = hsf.AddNewProject(pt_ref, pln_ref_tmp)
            proj_pt.Name = f"{nid}_org"
            geoset.AppendHybridShape(proj_pt)
            part.UpdateObject(proj_pt)
            got_mm = _read_point_coords_mm(conn, part, proj_pt)
            if _dist3(got_mm, frame_origin_mm) > 0.1:
                # Offset sign was opposite to +normal; flip via fresh plane with negated offset.
                _delete_objs(part, [proj_pt, final_pln])
                base_ref = part.CreateReferenceFromObject(built["base_plane"])
                final_pln = hsf.AddNewPlaneOffset(
                    base_ref, abs(normal_offset_mm), not (normal_offset_mm < 0.0)
                )
                final_pln.Name = f"{nid}_pln"
                geoset.AppendHybridShape(final_pln)
                part.UpdateObject(final_pln)
                proj_pt = hsf.AddNewProject(pt_ref, part.CreateReferenceFromObject(final_pln))
                proj_pt.Name = f"{nid}_org"
                geoset.AppendHybridShape(proj_pt)
                part.UpdateObject(proj_pt)
                got_mm = _read_point_coords_mm(conn, part, proj_pt)
            origin_pt = proj_pt
            if _dist3(got_mm, frame_origin_mm) > 0.2:
                raise CodedError(
                    f"Associative plane origin mismatch for '{nid}': got {got_mm}, expected {frame_origin_mm}.",
                    code="ASSOC_ORIGIN_MISMATCH",
                    stage="verify",
                    modified=True,
                )
        else:
            origin_pt = built["point"]
    else:
        raise ArgumentRejected(
            f"Unsupported attach kind {kind!r} in '{nid}'.",
            code="BAD_ARGUMENT",
            stage="validate",
        )

    pln_ref = part.CreateReferenceFromObject(final_pln)
    org_ref = part.CreateReferenceFromObject(origin_pt)
    org_coords = _read_point_coords_mm(conn, part, origin_pt)

    # Probe exact CATIA internal (H, V) axes on final_pln so IR (xdir, ydir) maps losslessly.
    probe_h = build_point_on_plane_ref(part, geoset, pln_ref, org_ref, 10.0, 0.0, name=f"{nid}_ph")
    probe_v = build_point_on_plane_ref(part, geoset, pln_ref, org_ref, 0.0, 10.0, name=f"{nid}_pv")
    ph_coords = _read_point_coords_mm(conn, part, probe_h)
    pv_coords = _read_point_coords_mm(conn, part, probe_v)
    h_catia = list(_norm([ph_coords[i] - org_coords[i] for i in range(3)]))
    v_catia = list(_norm([pv_coords[i] - org_coords[i] for i in range(3)]))
    _delete_objs(part, [probe_h, probe_v])

    def _mk_pt(tag: str, u_ir_mm: float, v_ir_mm: float) -> Any:
        uc, vc = _map_ir_2d_to_plane_uv(u_ir_mm, v_ir_mm, u_vec, v_vec, h_catia, v_catia)
        pt = build_point_on_plane_ref(
            part, geoset, pln_ref, org_ref, uc, vc, name=f"{nid}_{tag}"
        )
        return part.CreateReferenceFromObject(pt)

    if ekind == "arc_3point":
        if all(k in ent for k in ("x1", "y1", "xm", "ym", "x2", "y2")):
            p1 = (m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"])))
            pm = (m_to_mm(float(ent["xm"])), m_to_mm(float(ent["ym"])))
            p2 = (m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"])))
        else:
            p1 = (m_to_mm(float(ent["start"][0])), m_to_mm(float(ent["start"][1])))
            pm = (m_to_mm(float(ent["mid"][0])), m_to_mm(float(ent["mid"][1])))
            p2 = (m_to_mm(float(ent["end"][0])), m_to_mm(float(ent["end"][1])))
        r1 = _mk_pt("p1", p1[0], p1[1])
        rm = _mk_pt("pm", pm[0], pm[1])
        r2 = _mk_pt("p2", p2[0], p2[1])
        wire = hsf.AddNewCircle3Points(r1, rm, r2)
    elif ekind == "rectangle":
        cx = m_to_mm(float(ent.get("cx", 0.0)))
        cy = m_to_mm(float(ent.get("cy", 0.0)))
        hw = m_to_mm(float(ent["width"])) * 0.5
        hh = m_to_mm(float(ent["height"])) * 0.5
        corners = [
            (cx - hw, cy - hh),
            (cx + hw, cy - hh),
            (cx + hw, cy + hh),
            (cx - hw, cy + hh),
        ]
        wire = hsf.AddNewPolyline()
        for idx, (cu, cv) in enumerate(corners, start=1):
            wire.InsertElement(_mk_pt(f"c{idx}", cu, cv), idx)
        wire.Closure = True
    elif ekind == "spline":
        pts_mm, is_closed = _extract_spline_pts_mm(ent)
        if len(pts_mm) < 3:
            raise ArgumentRejected(
                f"Spline in '{nid}' requires at least 3 control/through points.",
                code="BAD_ARGUMENT",
                stage="validate",
            )
        wire = hsf.AddNewSpline()
        for idx, (su, sv) in enumerate(pts_mm, start=1):
            wire.AddPoint(_mk_pt(f"s{idx}", su, sv))
        if is_closed:
            wire.SetClosing(1)
        try:
            wire.SetSupport(pln_ref)
        except Exception:  # noqa: BLE001 - optional on some spline types
            pass
    else:  # circle
        cx = m_to_mm(float(ent.get("cx", 0.0)))
        cy = m_to_mm(float(ent.get("cy", 0.0)))
        r_mm = (
            m_to_mm(float(ent["diameter"])) * 0.5
            if "diameter" in ent
            else m_to_mm(float(ent.get("radius", 0.0)))
        )
        rc = _mk_pt("ctr", cx, cy)
        wire = hsf.AddNewCircleCtrRad(rc, pln_ref, False, r_mm)
        wire.SetLimitation(1)

    wire.Name = nid
    geoset.AppendHybridShape(wire)
    part.UpdateObject(wire)

    return success_result(
        "catia_execute_ir",
        f"Associative attached profile '{nid}' ({ekind}, {kind}) created on '{curve_id}'.",
        data={"feature_name": str(wire.Name), "sketch_name": str(wire.Name)},
        modified=True,
    )


def exec_pad_or_pocket_from_ref(
    conn: Any,
    part: Any,
    tool_router: dict[str, Any],
    args: dict[str, Any],
    *,
    is_cut: bool,
) -> dict[str, Any]:
    """Create ``AddNewPadFromRef`` or ``AddNewPocketFromRef`` driven by a GSD associative wire."""
    del tool_router
    body = conn.get_active_part_body()
    part.InWorkObject = body
    prof_name = str(args["profile_name"])
    prof_obj = part.FindObjectByName(prof_name)
    if prof_obj is None:
        raise CodedError(
            f"Associative profile '{prof_name}' not found for {'pocket' if is_cut else 'pad'}.",
            code="FEATURE_NOT_FOUND",
            stage="execute",
        )
    prof_ref = part.CreateReferenceFromObject(prof_obj)
    world_dir = [float(x) for x in (args.get("world_dir") or [0.0, 0.0, 1.0])]
    through_all = bool(args.get("through_all", False))
    symmetric = bool(args.get("symmetric", False))
    dist_mm = float(args.get("depth" if is_cut else "height", 0.0) or 0.0)
    if symmetric and not is_cut:
        dist_mm *= 0.5

    v_before = _measure_body_volume_mm3(conn, part, body) or 0.0
    sf = part.ShapeFactory
    hsf = part.HybridShapeFactory

    if is_cut:
        feat = sf.AddNewPocketFromRef(prof_ref, 0.0 if through_all else dist_mm)
        if through_all:
            feat.FirstLimit.LimitMode = 2
    else:
        feat = sf.AddNewPadFromRef(prof_ref, dist_mm)
        if symmetric:
            feat.IsSymmetric = True

    dir_vec = list(_norm(world_dir))
    geoset = _ensure_geoset(part)
    dp1 = hsf.AddNewPointCoord(0.0, 0.0, 0.0)
    dp1.Name = f"{prof_name}_dir_p1"
    geoset.AppendHybridShape(dp1)
    part.UpdateObject(dp1)
    dp2 = hsf.AddNewPointCoord(dir_vec[0] * 10.0, dir_vec[1] * 10.0, dir_vec[2] * 10.0)
    dp2.Name = f"{prof_name}_dir_p2"
    geoset.AppendHybridShape(dp2)
    part.UpdateObject(dp2)
    dline = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(dp1), part.CreateReferenceFromObject(dp2))
    dline.Name = f"{prof_name}_dir_ln"
    geoset.AppendHybridShape(dline)
    part.UpdateObject(dline)
    feat.SetDirection(part.CreateReferenceFromObject(dline))
    feat.DirectionOrientation = 0
    try:
        part.Update()
    except Exception:  # noqa: BLE001 - retry opposite orientation for pocket hitting air
        feat.DirectionOrientation = 1
        part.Update()

    v_after = _measure_body_volume_mm3(conn, part, body) or 0.0
    dv = v_after - v_before
    # For pocket cuts, if the first orientation pointed into air, flip once and re-verify.
    if is_cut and dv >= -1e-6:
        feat.DirectionOrientation = 1 - int(feat.DirectionOrientation)
        part.Update()
        v_after = _measure_body_volume_mm3(conn, part, body) or 0.0
        dv = v_after - v_before
    # For non-symmetric pads on a fresh body, ensure extrusion runs along +world_dir.
    elif (not is_cut) and (not symmetric) and v_before <= 1e-6 and v_after > 1e-6:
        try:
            org_obj = part.FindObjectByName(f"{prof_name}_org") or part.FindObjectByName(f"{prof_name}_pln_pt")
            if org_obj is not None:
                org_mm = _read_point_coords_mm(conn, part, org_obj)
                spa = part.Parent.GetWorkbench("SPAWorkbench")
                m_body = spa.GetMeasurable(part.CreateReferenceFromObject(body))
                cog_mm = [float(c) for c in read_measurable_array(conn.app, m_body, "GetCOG", 3)]
                proj = sum((cog_mm[i] - org_mm[i]) * dir_vec[i] for i in range(3))
                if proj < -1e-3:
                    feat.DirectionOrientation = 1 - int(feat.DirectionOrientation)
                    part.Update()
                    v_after = _measure_body_volume_mm3(conn, part, body) or 0.0
                    dv = v_after - v_before
        except Exception:  # noqa: BLE001 - keep valid pad if COG probe fails
            pass

    return success_result(
        "catia_execute_ir",
        f"Associative {'pocket' if is_cut else 'pad'} '{feat.Name}' from '{prof_name}' (ΔV={dv:+.3f} mm3).",
        data={
            "feature_name": str(feat.Name),
            "delta_volume_mm3": round(dv, 6),
        },
        modified=True,
    )


def dispatch_internal_step(
    conn: Any,
    part: Any,
    tool_router: dict[str, Any],
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Dispatch internal ``_catia_*`` runtime steps created by ``compiler.py``."""
    if tool_name == "_catia_cosmetic_thread":
        return exec_cosmetic_thread(conn, part, tool_router, args)
    if tool_name == "_catia_assoc_attached_profile":
        return exec_assoc_attached_profile(conn, part, tool_router, args)
    if tool_name == "_catia_pad_from_ref":
        return exec_pad_or_pocket_from_ref(conn, part, tool_router, args, is_cut=False)
    if tool_name == "_catia_pocket_from_ref":
        return exec_pad_or_pocket_from_ref(conn, part, tool_router, args, is_cut=True)
    if tool_name == "_catia_extrude_v15":
        from catia_mcp.crosscad.v15_runtime import exec_extrude_v15

        return exec_extrude_v15(conn, part, tool_router, args)
    if tool_name == "_catia_base_brep":
        from catia_mcp.crosscad.v15_runtime import exec_base_brep

        return exec_base_brep(conn, args)
    if tool_name == "_catia_apply_sketch_intent":
        from catia_mcp.crosscad.sketch_intent import apply_sketch_design_intent

        sk_mod = tool_router.get("catia_close_sketch")
        sketch = getattr(sk_mod, "_active_sketch", None) if sk_mod is not None else None
        if sketch is None and args.get("sketch_id"):
            try:
                sketch = part.FindObjectByName(str(args["sketch_id"]))
            except Exception:  # noqa: BLE001
                sketch = None
        if sketch is None:
            raise CodedError(
                f"No active open sketch found for design-intent step '{args.get('sketch_id')}'.",
                code="PRECONDITION_FAILED",
                stage="validate",
            )
        res = apply_sketch_design_intent(conn, part, sketch, args)
        return success_result(
            "catia_execute_ir",
            f"Applied sketch design intent on '{args.get('sketch_id')}'.",
            data=res,
            modified=True,
        )
    raise CodedError(
        f"Unknown internal CrossCAD runtime step: {tool_name!r}",
        code="TOOL_NOT_FOUND",
        stage="execute",
    )
