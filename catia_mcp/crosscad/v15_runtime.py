# -*- coding: utf-8 -*-
"""Internal runtime dispatchers for CrossCAD-IR Profile 1.5.0 features (RFC-004 Stage 3).

Handles ``_catia_*`` internal plan steps emitted by ``compiler.py`` without adding
new public MCP tool names (preserving the 177-tool contract):
  * ``_catia_extrude_v15`` -> ``P0-1a`` (draft + flip_side_to_cut) & ``P0-1b`` (two-sided + thin)
  * ``_catia_base_brep`` -> ``P1-3`` (hybrid STEP base with SHA-256 verification)
"""

from __future__ import annotations

import hashlib
import math
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from catia_mcp.crosscad.units import _dot, _norm, m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected, CodedError, PreconditionRejected, success_result
from catia_mcp.tools.measurement.helpers import read_measurable_array
from catia_mcp.topo_search import topology_cells


def _get_spa(conn: Any, part: Any) -> Any | None:
    try:
        return part.Parent.GetWorkbench("SPAWorkbench")
    except Exception:  # noqa: BLE001
        try:
            return conn.app.GetWorkbench("SPAWorkbench")
        except Exception:  # noqa: BLE001
            return None


def _measure_volume_mm3(conn: Any, part: Any, body: Any) -> float | None:
    spa = _get_spa(conn, part)
    if spa is None:
        return None
    try:
        return float(spa.GetMeasurable(part.CreateReferenceFromObject(body)).Volume) * 1e9
    except Exception:  # noqa: BLE001
        return None


def _body_bbox_mm(conn: Any, part: Any, body: Any) -> tuple[list[float], list[float]] | None:
    """Quick bounding box via inertia principal axes / STL isn't needed; use vertex sweep fallback."""
    spa = _get_spa(conn, part)
    if spa is None:
        return None
    try:
        # Use standalone measurable on body for COG as a coarse side check.
        m = spa.GetMeasurable(part.CreateReferenceFromObject(body))
        cog = [0.0, 0.0, 0.0]
        res = m.GetCOG(cog)
        if isinstance(res, (tuple, list)) and len(res) >= 3:
            c = [float(res[0]) * 1e3, float(res[1]) * 1e3, float(res[2]) * 1e3]
            return (c, c)
    except Exception:  # noqa: BLE001
        pass
    try:
        pts: list[tuple[float, float, float]] = []
        for vc in topology_cells(conn, body, "Vertex"):
            m = spa.GetMeasurable(vc.Reference)
            arr = [0.0, 0.0, 0.0]
            try:
                m.GetPoint(arr)
                pts.append((float(arr[0]), float(arr[1]), float(arr[2])))
            except Exception:  # noqa: BLE001
                continue
        if pts:
            lo = [min(p[i] for p in pts) for i in range(3)]
            hi = [max(p[i] for p in pts) for i in range(3)]
            return (lo, hi)
    except Exception:  # noqa: BLE001
        pass
    return None


def _body_cog_mm(conn: Any, part: Any, body: Any) -> list[float] | None:
    spa = _get_spa(conn, part)
    if spa is None:
        return None
    try:
        m = spa.GetMeasurable(part.CreateReferenceFromObject(body))
        vals = read_measurable_array(conn.app, m, "GetCOG", 3)
        if isinstance(vals, (list, tuple)) and len(vals) >= 3:
            # CATIA SPA GetCOG returns document units (mm) via read_measurable_array.
            return [float(vals[0]), float(vals[1]), float(vals[2])]
    except Exception:  # noqa: BLE001
        pass
    return None


def _set_axis_frame(sketch: Any, origin_mm: list[float], xdir: list[float], ydir: list[float]) -> None:
    data = [
        float(origin_mm[0]), float(origin_mm[1]), float(origin_mm[2]),
        float(xdir[0]), float(xdir[1]), float(xdir[2]),
        float(ydir[0]), float(ydir[1]), float(ydir[2]),
    ]
    sketch.SetAbsoluteAxisData(data)


def _draw_profile_in_sketch(factory2d: Any, entities: list[dict[str, Any]]) -> int:
    """Draw CrossCAD-IR 2D profile entities (SI meters -> mm) into an open CATIA sketch."""
    drawn = 0
    for ent in entities:
        if not isinstance(ent, dict) or bool(ent.get("construction", False)):
            continue
        kind = str(ent.get("kind") or ent.get("type") or "").strip().lower()
        if kind == "circle":
            if "cx" in ent or "cy" in ent:
                cx = m_to_mm(float(ent.get("cx", 0.0)))
                cy = m_to_mm(float(ent.get("cy", 0.0)))
            else:
                c = ent.get("center") or [0.0, 0.0]
                cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
            r = m_to_mm(float(ent["diameter"])) * 0.5 if "diameter" in ent else m_to_mm(float(ent.get("radius", 0.0)))
            factory2d.CreateClosedCircle(cx, cy, r)
            drawn += 1
        elif kind == "rectangle":
            if "width" in ent and "height" in ent:
                if "cx" in ent or "cy" in ent:
                    cx = m_to_mm(float(ent.get("cx", 0.0)))
                    cy = m_to_mm(float(ent.get("cy", 0.0)))
                else:
                    c = ent.get("center") or [0.0, 0.0]
                    cx, cy = m_to_mm(float(c[0])), m_to_mm(float(c[1]))
                hw = m_to_mm(float(ent["width"])) * 0.5
                hh = m_to_mm(float(ent["height"])) * 0.5
                x1, y1, x2, y2 = cx - hw, cy - hh, cx + hw, cy + hh
            else:
                p1 = ent.get("corner1") or ent.get("p1") or [0.0, 0.0]
                p2 = ent.get("corner2") or ent.get("p2") or [0.0, 0.0]
                x1, y1 = m_to_mm(float(p1[0])), m_to_mm(float(p1[1]))
                x2, y2 = m_to_mm(float(p2[0])), m_to_mm(float(p2[1]))
            corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
            for i in range(4):
                ax, ay = corners[i]
                bx, by = corners[(i + 1) % 4]
                factory2d.CreateLine(ax, ay, bx, by)
            drawn += 1
        elif kind == "line":
            x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
            x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
            factory2d.CreateLine(x1, y1, x2, y2)
            drawn += 1
        elif kind == "arc":
            cx, cy = m_to_mm(float(ent["cx"])), m_to_mm(float(ent["cy"]))
            x1, y1 = m_to_mm(float(ent["x1"])), m_to_mm(float(ent["y1"]))
            x2, y2 = m_to_mm(float(ent["x2"])), m_to_mm(float(ent["y2"]))
            r = math.hypot(x1 - cx, y1 - cy)
            a1 = math.atan2(y1 - cy, x1 - cx)
            a2 = math.atan2(y2 - cy, x2 - cx)
            dir_val = int(ent.get("dir", 1))
            if dir_val >= 0:
                end_a = a1 + ((a2 - a1) % (2.0 * math.pi))
                factory2d.CreateCircle(cx, cy, r, a1, end_a)
            else:
                end_a = a2 + ((a1 - a2) % (2.0 * math.pi))
                factory2d.CreateCircle(cx, cy, r, a2, end_a)
            drawn += 1
        else:
            raise CodedError(
                f"Unsupported profile entity kind {kind!r} inside _catia_extrude_v15.",
                code="GAP_UNSUPPORTED_SUBMODE",
                stage="execute",
                modified=False,
            )
    return drawn


def _ensure_geoset(part: Any, name: str = "Geometry") -> Any:
    hbs = part.HybridBodies
    for i in range(1, int(hbs.Count) + 1):
        hb = hbs.Item(i)
        if str(getattr(hb, "Name", "")) == name:
            return hb
    hb = hbs.Add()
    try:
        hb.Name = name
    except Exception:  # noqa: BLE001
        pass
    return hb


def _create_sketch_on_frame(part: Any, body: Any, frame: dict[str, Any]) -> Any:
    origin_mm = vec_m_to_mm(frame["origin"]) if "origin" in frame else [0.0, 0.0, 0.0]
    if frame.get("units") == "mm" or "origin_mm" in frame:
        origin_mm = [float(c) for c in (frame.get("origin_mm") or origin_mm)]
    xdir = _norm(frame.get("xdir") or [1.0, 0.0, 0.0])
    ydir = _norm(frame.get("ydir") or [0.0, 1.0, 0.0])
    n_sk = _norm((
        xdir[1] * ydir[2] - xdir[2] * ydir[1],
        xdir[2] * ydir[0] - xdir[0] * ydir[2],
        xdir[0] * ydir[1] - xdir[1] * ydir[0],
    ))
    if abs(origin_mm[2]) <= 1e-6 and abs(n_sk[2]) > 0.9999:
        support_ref = part.CreateReferenceFromObject(part.OriginElements.PlaneXY)
    else:
        hb = _ensure_geoset(part, "Geometry")
        hsf = part.HybridShapeFactory
        p0 = hsf.AddNewPointCoord(origin_mm[0], origin_mm[1], origin_mm[2])
        p1 = hsf.AddNewPointCoord(origin_mm[0] + xdir[0] * 10.0, origin_mm[1] + xdir[1] * 10.0, origin_mm[2] + xdir[2] * 10.0)
        p2 = hsf.AddNewPointCoord(origin_mm[0] + ydir[0] * 10.0, origin_mm[1] + ydir[1] * 10.0, origin_mm[2] + ydir[2] * 10.0)
        hb.AppendHybridShape(p0)
        hb.AppendHybridShape(p1)
        hb.AppendHybridShape(p2)
        plane = hsf.AddNewPlane3Points(
            part.CreateReferenceFromObject(p0),
            part.CreateReferenceFromObject(p1),
            part.CreateReferenceFromObject(p2),
        )
        hb.AppendHybridShape(plane)
        part.UpdateObject(plane)
        support_ref = part.CreateReferenceFromObject(plane)
        part.InWorkObject = body
    sk = body.Sketches.Add(support_ref)
    _set_axis_frame(sk, origin_mm, list(xdir), list(ydir))
    return sk


def _offset_rect_entities_m(ent: dict[str, Any], delta_m: float) -> dict[str, Any]:
    cp = dict(ent)
    cp["width"] = float(ent["width"]) + 2.0 * delta_m
    cp["height"] = float(ent["height"]) + 2.0 * delta_m
    return cp


def _offset_circle_entity_m(ent: dict[str, Any], delta_m: float) -> dict[str, Any]:
    cp = dict(ent)
    if "diameter" in cp:
        cp["diameter"] = float(cp["diameter"]) + 2.0 * delta_m
    elif "radius" in cp:
        cp["radius"] = float(cp["radius"]) + delta_m
    return cp


def _try_native_thin_pad(
    conn: Any,
    part: Any,
    body: Any,
    sketch: Any,
    *,
    is_cut: bool,
    depth_mm: float,
    depth2_mm: float,
    thin_type: str,
    t1_mm: float,
    t2_mm: float,
) -> tuple[Any, str] | None:
    """Attempt native CATIA ``IsThin`` pad/pocket with explicit thickness properties.

    Returns ``(feature, mode_note)`` on success, or ``None`` if COM lacks writable
    unequal thickness members so the caller can fall back cleanly to declarative
    two-offset closed-profile extrusion.
    """
    sf = part.ShapeFactory
    part.InWorkObject = body
    feat = sf.AddNewPocket(sketch, depth_mm) if is_cut else sf.AddNewPad(sketch, depth_mm)
    try:
        feat.IsSymmetric = False
        if depth2_mm > 0.0:
            feat.SecondLimit.Dimension.Value = depth2_mm
        feat.IsThin = True
    except Exception:  # noqa: BLE001
        return None

    # Probe exact B30/B32 COM property names for thin wall thickness.
    def _set_param(obj: Any, names: tuple[str, ...], val: float) -> str | None:
        for nm in names:
            try:
                p = getattr(obj, nm)
                if hasattr(p, "Value"):
                    p.Value = float(val)
                    return nm
            except Exception:  # noqa: BLE001
                continue
        return None

    try:
        if thin_type == "mid_plane":
            feat.NeutralFiber = True
            p1 = _set_param(feat, ("FirstThickness", "Thickness1"), t1_mm)
            if p1 is None:
                return None
            return (feat, f"native_thin:mid_plane:{p1}")
        feat.NeutralFiber = False
        if thin_type == "two_direction":
            p1 = _set_param(feat, ("FirstThickness", "Thickness1"), t1_mm)
            p2 = _set_param(feat, ("SecondThickness", "Thickness2"), t2_mm)
            if p1 is None or p2 is None:
                return None
            return (feat, f"native_thin:two_direction:{p1}/{p2}")
        if thin_type == "opposite_direction":
            p1 = _set_param(feat, ("FirstThickness", "Thickness1"), 0.0)
            p2 = _set_param(feat, ("SecondThickness", "Thickness2"), t1_mm)
            if p1 is None or p2 is None:
                return None
            return (feat, f"native_thin:opposite_direction:{p1}/{p2}")
        p1 = _set_param(feat, ("FirstThickness", "Thickness1"), t1_mm)
        p2 = _set_param(feat, ("SecondThickness", "Thickness2"), 0.0)
        if p1 is None or p2 is None:
            return None
        return (feat, f"native_thin:one_direction:{p1}/{p2}")
    except Exception:  # noqa: BLE001
        return None


def _remove_feature_safe(part: Any, obj: Any) -> None:
    try:
        sel = part.Parent.Selection
        sel.Clear()
        sel.Add(obj)
        sel.Delete()
        sel.Clear()
    except Exception:  # noqa: BLE001
        pass


def _exec_thin_extrude(conn: Any, part: Any, tool_router: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    body = conn.get_active_part_body()
    is_cut = str(args.get("operation", "boss")).lower() == "cut"
    depth_mm = float(args.get("depth_mm") or 0.0)
    depth2_mm = float(args.get("depth2_mm") or 0.0)
    thin_type = str(args.get("thin_type") or "one_direction").strip().lower()
    t1_mm = float(args.get("thin_thickness_mm") or 0.0)
    t2_mm = float(args.get("thin_thickness2_mm") or 0.0)
    frame = args.get("sketch_frame") or {"origin_mm": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    profile = args.get("sketch_profile") or []
    reversed_flag = bool(args.get("reversed", False))

    sk_mod = tool_router.get("catia_close_sketch")
    active_sk = getattr(sk_mod, "_active_sketch", None) if sk_mod is not None else None
    if active_sk is None:
        sk_count = int(body.Sketches.Count)
        if sk_count >= 1:
            active_sk = body.Sketches.Item(sk_count)

    # First try native CATIA IsThin (two-offset closed profile fallback if needed or wrong orientation).
    out_off_mm = 0.0
    in_off_mm = 0.0
    if thin_type == "two_direction":
        out_off_mm, in_off_mm = t1_mm, t2_mm
    elif thin_type == "mid_plane":
        out_off_mm, in_off_mm = t1_mm * 0.5, t1_mm * 0.5
    elif thin_type == "one_direction":
        out_off_mm, in_off_mm = t1_mm, 0.0
    elif thin_type == "opposite_direction":
        out_off_mm, in_off_mm = 0.0, t1_mm

    vol_before = _measure_volume_mm3(conn, part, body) or 0.0
    native_feat = None
    native_note = ""

    # Compute analytical expected delta volume for single closed rectangle/circle calibration check.
    expected_dv_mm3: float | None = None
    if len(profile) == 1 and isinstance(profile[0], dict):
        e0 = profile[0]
        ek = str(e0.get("kind") or "").lower()
        total_h = depth_mm + depth2_mm
        if ek == "rectangle" and "width" in e0 and "height" in e0:
            w = m_to_mm(float(e0["width"]))
            h = m_to_mm(float(e0["height"]))
            outer_a = (w + 2.0 * out_off_mm) * (h + 2.0 * out_off_mm)
            inner_a = max(0.0, w - 2.0 * in_off_mm) * max(0.0, h - 2.0 * in_off_mm)
            expected_dv_mm3 = (outer_a - inner_a) * total_h
        elif ek == "circle":
            r = m_to_mm(float(e0["diameter"])) * 0.5 if "diameter" in e0 else m_to_mm(float(e0.get("radius", 0.0)))
            outer_a = math.pi * (r + out_off_mm) ** 2
            inner_a = math.pi * max(0.0, r - in_off_mm) ** 2
            expected_dv_mm3 = (outer_a - inner_a) * total_h

    if active_sk is not None and not is_cut:
        attempt = _try_native_thin_pad(
            conn,
            part,
            body,
            active_sk,
            is_cut=is_cut,
            depth_mm=depth_mm,
            depth2_mm=depth2_mm,
            thin_type=thin_type,
            t1_mm=t1_mm,
            t2_mm=t2_mm,
        )
        if attempt is not None:
            cand, note = attempt
            try:
                if reversed_flag:
                    cand.DirectionOrientation = 1
                part.UpdateObject(cand)
                part.Update()
                vol_after = _measure_volume_mm3(conn, part, body) or 0.0
                dv = abs(vol_after - vol_before)
                if expected_dv_mm3 is None or abs(dv - expected_dv_mm3) <= max(1e-2, 1e-4 * expected_dv_mm3):
                    native_feat = cand
                    native_note = note
                else:
                    # Try swapped Thickness1/Thickness2 if CATIA maps first=inner, second=outer.
                    _remove_feature_safe(part, cand)
                    part.Update()
                    attempt_swapped = _try_native_thin_pad(
                        conn,
                        part,
                        body,
                        active_sk,
                        is_cut=is_cut,
                        depth_mm=depth_mm,
                        depth2_mm=depth2_mm,
                        thin_type=thin_type,
                        t1_mm=t2_mm if thin_type == "two_direction" else t1_mm,
                        t2_mm=t1_mm if thin_type == "two_direction" else t2_mm,
                    )
                    if attempt_swapped is not None:
                        cand2, note2 = attempt_swapped
                        if reversed_flag:
                            cand2.DirectionOrientation = 1
                        part.UpdateObject(cand2)
                        part.Update()
                        vol_after2 = _measure_volume_mm3(conn, part, body) or 0.0
                        dv2 = abs(vol_after2 - vol_before)
                        if abs(dv2 - expected_dv_mm3) <= max(1e-2, 1e-4 * expected_dv_mm3):
                            native_feat = cand2
                            native_note = note2 + ":swapped"
                        else:
                            _remove_feature_safe(part, cand2)
                            part.Update()
            except Exception:  # noqa: BLE001
                _remove_feature_safe(part, cand)
                try:
                    part.Update()
                except Exception:  # noqa: BLE001
                    pass

    if native_feat is not None:
        vol_after = _measure_volume_mm3(conn, part, body) or 0.0
        return success_result(
            "catia_execute_ir",
            f"Created thin extrude '{native_feat.Name}' ({native_note}).",
            data={
                "feature_name": str(native_feat.Name),
                "delta_volume_mm3": round(vol_after - vol_before, 6),
                "thin_mode": native_note,
            },
            modified=True,
        )

    # Declarative two-offset closed-profile fallback (fully L4 editable Knowledge params).
    if len(profile) == 1 and isinstance(profile[0], dict):
        e0 = profile[0]
        ek = str(e0.get("kind") or "").lower()
        offset_entities: list[dict[str, Any]] = []
        if ek == "rectangle" and "width" in e0 and "height" in e0:
            offset_entities.append(_offset_rect_entities_m(e0, out_off_mm * 1e-3))
            if m_to_mm(float(e0["width"])) - 2.0 * in_off_mm > 1e-6 and m_to_mm(float(e0["height"])) - 2.0 * in_off_mm > 1e-6:
                offset_entities.append(_offset_rect_entities_m(e0, -in_off_mm * 1e-3))
        elif ek == "circle":
            offset_entities.append(_offset_circle_entity_m(e0, out_off_mm * 1e-3))
            r_mm = m_to_mm(float(e0["diameter"])) * 0.5 if "diameter" in e0 else m_to_mm(float(e0.get("radius", 0.0)))
            if r_mm - in_off_mm > 1e-6:
                offset_entities.append(_offset_circle_entity_m(e0, -in_off_mm * 1e-3))
        if offset_entities:
            sk = _create_sketch_on_frame(part, body, frame)
            f2d = sk.OpenEdition()
            _draw_profile_in_sketch(f2d, offset_entities)
            sk.CloseEdition()
            part.UpdateObject(sk)
            sf = part.ShapeFactory
            part.InWorkObject = body
            feat = sf.AddNewPocket(sk, depth_mm) if is_cut else sf.AddNewPad(sk, depth_mm)
            feat.IsSymmetric = False
            if depth2_mm > 0.0:
                feat.SecondLimit.Dimension.Value = depth2_mm
            if reversed_flag:
                feat.DirectionOrientation = 1
            part.UpdateObject(feat)
            part.Update()
            vol_after = _measure_volume_mm3(conn, part, body) or 0.0
            return success_result(
                "catia_execute_ir",
                f"Created two-offset thin extrude '{feat.Name}' (declarative fallback).",
                data={
                    "feature_name": str(feat.Name),
                    "delta_volume_mm3": round(vol_after - vol_before, 6),
                    "thin_mode": "two_offset_closed_profile",
                },
                modified=True,
            )

    raise CodedError(
        "Thin extrude failed both native IsThin and declarative two-offset closed-profile fallback.",
        code="GAP_UNSUPPORTED_SUBMODE",
        stage="execute",
        modified=False,
    )


def _exec_draft_or_outer_cut(conn: Any, part: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Execute ``P0-1a`` (drafted boss/cut and/or ``flip_side_to_cut=True``) via Body + AddNewDraft + Boolean."""
    main_body = conn.get_active_part_body()
    is_cut = str(args.get("operation", "boss")).lower() == "cut"
    flip_outer = bool(args.get("flip_side_to_cut", False))
    draft_deg = float(args.get("draft_angle_deg") or 0.0)
    draft_outward = bool(args.get("draft_outward", False))
    depth_mm = float(args.get("depth_mm") or 0.0)
    reversed_flag = bool(args.get("reversed", False))
    frame = args.get("sketch_frame") or {"origin_mm": [0.0, 0.0, 0.0], "xdir": [1.0, 0.0, 0.0], "ydir": [0.0, 1.0, 0.0]}
    origin_mm = [float(c) for c in (frame.get("origin_mm") or vec_m_to_mm(frame.get("origin") or [0.0, 0.0, 0.0]))]
    xdir = _norm(frame.get("xdir") or [1.0, 0.0, 0.0])
    ydir = _norm(frame.get("ydir") or [0.0, 1.0, 0.0])
    n_sk = _norm((
        xdir[1] * ydir[2] - xdir[2] * ydir[1],
        xdir[2] * ydir[0] - xdir[0] * ydir[2],
        xdir[0] * ydir[1] - xdir[1] * ydir[0],
    ))
    profile = args.get("sketch_profile") or []
    if not profile:
        raise CodedError(
            "_catia_extrude_v15 requires sketch_profile for draft/outer-cut lowering.",
            code="GAP_UNSUPPORTED_SUBMODE",
            stage="validate",
            modified=False,
        )

    # Determine sweep direction v_ext (relative to sketch normal n_sk).
    # Per RFC-004 §3.1: on cut with reversed=False, check if solid body sits on -n_sk side.
    raw_world_dir = args.get("world_dir")
    if isinstance(raw_world_dir, (list, tuple)) and len(raw_world_dir) == 3:
        v_ext = _norm(raw_world_dir)
    else:
        sign = -1.0 if reversed_flag else 1.0
        v_ext = (n_sk[0] * sign, n_sk[1] * sign, n_sk[2] * sign)

    if is_cut:
        cog = _body_cog_mm(conn, part, main_body)
        if cog is not None:
            proj = _dot((cog[0] - origin_mm[0], cog[1] - origin_mm[1], cog[2] - origin_mm[2]), v_ext)
            if proj < -1e-3:
                v_ext = (-v_ext[0], -v_ext[1], -v_ext[2])

    dir_ori = 0 if _dot(v_ext, n_sk) >= 0.0 else 1
    vol_before = _measure_volume_mm3(conn, part, main_body) or 0.0
    sf = part.ShapeFactory
    spa = _get_spa(conn, part)

    def _build_drafted_solid_body(name: str) -> Any:
        tb = part.Bodies.Add()
        try:
            tb.Name = name
        except Exception:  # noqa: BLE001
            pass
        part.InWorkObject = tb
        sk = _create_sketch_on_frame(part, tb, {"origin_mm": origin_mm, "xdir": list(xdir), "ydir": list(ydir)})
        f2d = sk.OpenEdition()
        _draw_profile_in_sketch(f2d, profile)
        sk.CloseEdition()
        part.UpdateObject(sk)
        pad = sf.AddNewPad(sk, depth_mm)
        pad.IsSymmetric = False
        pad.DirectionOrientation = dir_ori
        part.UpdateObject(pad)
        part.Update()

        if draft_deg > 1e-6:
            # Verify base direction using COG along v_ext; flip DirectionOrientation if needed.
            tb_cog = _body_cog_mm(conn, part, tb)
            if tb_cog is not None:
                p_cog = _dot((tb_cog[0] - origin_mm[0], tb_cog[1] - origin_mm[1], tb_cog[2] - origin_mm[2]), v_ext)
                if p_cog < -1e-3:
                    pad.DirectionOrientation = 1 - int(pad.DirectionOrientation)
                    part.UpdateObject(pad)
                    part.Update()

            base_vol = _measure_volume_mm3(conn, part, tb) or 0.0
            faces = topology_cells(conn, tb, "Face")
            neutral_ref = None
            lateral_refs: list[Any] = []
            for fc in faces:
                try:
                    m = spa.GetMeasurable(fc.Reference) if spa is not None else None
                    if m is None:
                        continue
                    gname = ""
                    try:
                        gname = str(m.GeometryName)
                    except Exception:  # noqa: BLE001
                        pass
                    if "Plane" in gname or int(getattr(m, "GeometryName", 0) or 0) == 3:
                        pt_buf = [0.0, 0.0, 0.0]
                        dir_buf = [0.0, 0.0, 0.0]
                        try:
                            res_p = m.GetPlane(pt_buf)
                            if isinstance(res_p, (tuple, list)) and len(res_p) >= 6:
                                p0 = [float(res_p[0]), float(res_p[1]), float(res_p[2])]
                                fn = _norm([float(res_p[3]), float(res_p[4]), float(res_p[5])])
                            else:
                                m.GetPoint(pt_buf)
                                m.GetDirection(dir_buf)
                                p0 = pt_buf
                                fn = _norm(dir_buf)
                        except Exception:  # noqa: BLE001
                            continue
                        if abs(_dot(fn, v_ext)) > 0.99:
                            plane_dist = abs(_dot((p0[0] - origin_mm[0], p0[1] - origin_mm[1], p0[2] - origin_mm[2]), v_ext))
                            if plane_dist <= 0.05:
                                neutral_ref = fc.Reference
                    else:
                        lateral_refs.append(fc.Reference)
                except Exception:  # noqa: BLE001
                    continue

            if neutral_ref is None or not lateral_refs:
                # Try analytical conical frustum fallback for a single circle profile!
                if len(profile) == 1 and str(profile[0].get("kind") or "").lower() == "circle":
                    _remove_feature_safe(part, tb)
                    return _build_frustum_circle_body(conn, part, name, origin_mm, xdir, ydir, v_ext, profile[0], depth_mm, draft_deg, draft_outward)
                raise CodedError(
                    "Could not resolve neutral cap face or lateral faces for drafted extrude.",
                    code="GAP_EXT_PRECONDITION_FAILED",
                    stage="execute",
                    modified=True,
                )

            draft_ok = False
            for sign_angle in (1.0, -1.0):
                d_feat = sf.AddNewDraft(
                    lateral_refs[0],
                    neutral_ref,
                    0,
                    None,
                    float(v_ext[0]),
                    float(v_ext[1]),
                    float(v_ext[2]),
                    0,
                    sign_angle * draft_deg,
                    0,
                )
                if len(lateral_refs) > 1:
                    dom = d_feat.DraftDomains.Item(1)
                    for extra in lateral_refs[1:]:
                        dom.AddFaceToDraft(extra)
                try:
                    part.UpdateObject(d_feat)
                    part.Update()
                except Exception:  # noqa: BLE001
                    _remove_feature_safe(part, d_feat)
                    continue
                new_vol = _measure_volume_mm3(conn, part, tb) or 0.0
                if (draft_outward and new_vol > base_vol + 1e-4) or ((not draft_outward) and new_vol < base_vol - 1e-4):
                    draft_ok = True
                    break
                _remove_feature_safe(part, d_feat)
                part.Update()

            if not draft_ok:
                # Analytical conical frustum fallback for single circle (Shaft is exact!).
                if len(profile) == 1 and str(profile[0].get("kind") or "").lower() == "circle":
                    _remove_feature_safe(part, tb)
                    return _build_frustum_circle_body(conn, part, name, origin_mm, xdir, ydir, v_ext, profile[0], depth_mm, draft_deg, draft_outward)
                raise CodedError(
                    f"AddNewDraft failed to achieve draft_outward={draft_outward} at {draft_deg} deg.",
                    code="UPDATE_FAILED",
                    stage="execute",
                    modified=True,
                )
        return tb

    def _build_frustum_circle_body(
        _conn: Any,
        _part: Any,
        name: str,
        org: list[float],
        xd: tuple[float, float, float],
        yd: tuple[float, float, float],
        ve: tuple[float, float, float],
        ent: dict[str, Any],
        h_mm: float,
        ang_deg: float,
        outward: bool,
    ) -> Any:
        cx_m = float(ent.get("cx", (ent.get("center") or [0.0, 0.0])[0]))
        cy_m = float(ent.get("cy", (ent.get("center") or [0.0, 0.0])[1]))
        cx = m_to_mm(cx_m)
        cy = m_to_mm(cy_m)
        r0 = m_to_mm(float(ent["diameter"])) * 0.5 if "diameter" in ent else m_to_mm(float(ent.get("radius", 0.0)))
        delta_r = h_mm * math.tan(math.radians(ang_deg))
        r1 = r0 + delta_r if outward else max(1e-3, r0 - delta_r)

        tb = _part.Bodies.Add()
        try:
            tb.Name = name
        except Exception:  # noqa: BLE001
            pass
        _part.InWorkObject = tb
        # Sketch lies in the plane containing center & v_ext (local u = xd, local v = ve).
        center_world = [org[i] + cx * xd[i] + cy * yd[i] for i in range(3)]
        sk = _create_sketch_on_frame(_part, tb, {"origin_mm": center_world, "xdir": list(xd), "ydir": list(ve)})
        f2d = sk.OpenEdition()
        f2d.CreateLine(0.0, 0.0, r0, 0.0)
        f2d.CreateLine(r0, 0.0, r1, h_mm)
        f2d.CreateLine(r1, h_mm, 0.0, h_mm)
        f2d.CreateLine(0.0, h_mm, 0.0, 0.0)
        axis = f2d.CreateLine(0.0, 0.0, 0.0, h_mm)
        sk.CenterLine = axis
        sk.CloseEdition()
        _part.UpdateObject(sk)
        shaft = _part.ShapeFactory.AddNewShaft(sk)
        shaft.FirstAngle.Value = 360.0
        shaft.SecondAngle.Value = 0.0
        _part.UpdateObject(shaft)
        _part.Update()
        return tb

    draft_body = _build_drafted_solid_body("V15DraftToolBody")
    if flip_outer:
        if not is_cut:
            raise ArgumentRejected(
                "flip_side_to_cut=true is only valid when operation='cut'.",
                code="CROSSCAD_PROFILE_INVALID",
                stage="validate",
            )
        # Create oversized outer slab on the same plane spanning depth_mm along v_ext.
        # Measure conservative extent from existing main body vertices + draft profile.
        extent_mm = 200.0
        for ent in profile:
            if isinstance(ent, dict):
                for key in ("diameter", "radius", "width", "height"):
                    if key in ent:
                        extent_mm = max(extent_mm, abs(m_to_mm(float(ent[key]))) * 4.0 + 100.0)
        slab_body = part.Bodies.Add()
        try:
            slab_body.Name = "V15OuterSlabBody"
        except Exception:  # noqa: BLE001
            pass
        part.InWorkObject = slab_body
        sk_slab = _create_sketch_on_frame(part, slab_body, {"origin_mm": origin_mm, "xdir": list(xdir), "ydir": list(ydir)})
        f_slab = sk_slab.OpenEdition()
        corners = [(-extent_mm, -extent_mm), (extent_mm, -extent_mm), (extent_mm, extent_mm), (-extent_mm, extent_mm)]
        for i in range(4):
            f_slab.CreateLine(corners[i][0], corners[i][1], corners[(i + 1) % 4][0], corners[(i + 1) % 4][1])
        sk_slab.CloseEdition()
        part.UpdateObject(sk_slab)
        slab_pad = sf.AddNewPad(sk_slab, depth_mm)
        slab_pad.IsSymmetric = False
        slab_pad.DirectionOrientation = dir_ori
        part.UpdateObject(slab_pad)
        part.Update()
        s_cog = _body_cog_mm(conn, part, slab_body)
        if s_cog is not None:
            sp = _dot((s_cog[0] - origin_mm[0], s_cog[1] - origin_mm[1], s_cog[2] - origin_mm[2]), v_ext)
            if sp < -1e-3:
                slab_pad.DirectionOrientation = 1 - int(slab_pad.DirectionOrientation)
                part.UpdateObject(slab_pad)
                part.Update()

        # Outer cutter = Slab - DraftBody
        part.InWorkObject = slab_body
        sub_tool = sf.AddNewRemove(draft_body)
        part.UpdateObject(sub_tool)
        part.Update()

        # MainBody = MainBody - OuterCutter
        part.InWorkObject = main_body
        op_feat = sf.AddNewRemove(slab_body)
        part.UpdateObject(op_feat)
        part.Update()
    elif is_cut:
        part.InWorkObject = main_body
        op_feat = sf.AddNewRemove(draft_body)
        part.UpdateObject(op_feat)
        part.Update()
    else:
        part.InWorkObject = main_body
        op_feat = sf.AddNewAdd(draft_body)
        part.UpdateObject(op_feat)
        part.Update()

    vol_after = _measure_volume_mm3(conn, part, main_body) or 0.0
    return success_result(
        "catia_execute_ir",
        f"Created v1.5 drafted/outer-cut extrude '{op_feat.Name}' (flip_outer={flip_outer}, draft={draft_deg} deg, outward={draft_outward}).",
        data={
            "feature_name": str(op_feat.Name),
            "delta_volume_mm3": round(vol_after - vol_before, 6),
        },
        modified=True,
    )


def exec_extrude_v15(
    conn: Any,
    part: Any,
    tool_router: dict[str, Any],
    args: dict[str, Any],
) -> dict[str, Any]:
    """Dispatch Profile 1.5 ``extrude`` submodes (thin / draft / flip_side_to_cut)."""
    if bool(args.get("thin", False)):
        return _exec_thin_extrude(conn, part, tool_router, args)
    return _exec_draft_or_outer_cut(conn, part, args)


def exec_base_brep(
    conn: Any,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Import a read-only STEP base solid for Profile 1.5 ``base_brep`` (``P1-3``)."""
    step_file = str(args.get("step_file") or "").strip()
    expected_sha = str(args.get("step_sha256") or "").strip().lower()
    base_dir_raw = args.get("base_dir")
    if not step_file:
        raise ArgumentRejected(
            "base_brep requires step_file.",
            code="CROSSCAD_PROFILE_INVALID",
            stage="validate",
            modified=False,
        )
    step_path = Path(step_file)
    if not step_path.is_absolute():
        if not base_dir_raw:
            raise PreconditionRejected(
                f"base_brep relative step_file {step_file!r} requires ir_file/base_dir context.",
                code="PRECONDITION_FAILED",
                stage="validate",
                modified=False,
            )
        step_path = (Path(str(base_dir_raw)) / step_path).resolve()
    if not step_path.is_file():
        raise PreconditionRejected(
            f"base_brep STEP file not found: {step_path}",
            code="FILE_NOT_FOUND",
            stage="validate",
            modified=False,
        )
    actual_sha = hashlib.sha256(step_path.read_bytes()).hexdigest().lower()
    if expected_sha and actual_sha != expected_sha:
        raise ArgumentRejected(
            f"base_brep STEP SHA-256 mismatch: expected={expected_sha} actual={actual_sha}",
            code="BASE_BREP_SHA256_MISMATCH",
            stage="validate",
            modified=False,
        )

    # Copy to an ASCII temp directory so CATIA Documents.Open never trips on non-ASCII paths.
    tmp_dir = Path(tempfile.mkdtemp(prefix="catia_brep_"))
    ascii_step = tmp_dir / "base_part.stp"
    shutil.copy2(step_path, ascii_step)
    norm_path = os.path.normpath(str(ascii_step))
    ret_doc = conn.app.Documents.Open(norm_path)
    candidates: list[Any] = []
    try:
        candidates.append(conn.app.ActiveDocument)
    except Exception:  # noqa: BLE001
        pass
    candidates.append(ret_doc)
    try:
        cnt = int(conn.app.Documents.Count)
        if cnt >= 1:
            candidates.append(conn.app.Documents.Item(cnt))
    except Exception:  # noqa: BLE001
        pass
    doc = None
    part = None
    doc_name = ""
    for cand in candidates:
        if cand is None:
            continue
        try:
            cp = cand.Part
            if cp is not None and getattr(cp, "MainBody", None) is not None:
                doc = cand
                part = cp
                doc_name = str(getattr(cand, "Name", ""))
                break
        except Exception:  # noqa: BLE001
            continue
    if doc is None or part is None:
        raw_name = str(getattr(ret_doc, "Name", "")) if ret_doc is not None else ""
        try:
            if ret_doc is not None:
                ret_doc.Close()
        except Exception:  # noqa: BLE001
            pass
        raise CodedError(
            f"base_brep STEP opened as {raw_name!r}, not a single-part PartDocument.",
            code="BASE_BREP_NOT_SINGLE_PART",
            stage="execute",
            modified=False,
        )
    body = part.MainBody
    part.InWorkObject = body
    part.Update()
    vol_mm3 = _measure_volume_mm3(conn, part, body)
    return success_result(
        "catia_execute_ir",
        f"Imported hybrid base_brep STEP '{step_file}' (sha256={actual_sha[:12]}..., doc={doc_name}).",
        data={
            "feature_name": str(getattr(body, "Name", "PartBody")),
            "step_sha256": actual_sha,
            "doc_name": doc_name,
            "volume_mm3": None if vol_mm3 is None else round(vol_mm3, 6),
            "transfer_tier": "hybrid_brep",
        },
        modified=True,
    )
