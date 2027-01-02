# -*- coding: utf-8 -*-
"""Dress-up node lowering (fillet, chamfer, shell)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, rad_to_deg, vec_m_to_mm


def _dedup_points_mm(points: list[list[float]], tol_mm: float = 1e-6) -> list[list[float]]:
    """Drop duplicate 3D anchor coordinates closer than ``tol_mm`` (CATIA-1)."""
    out: list[list[float]] = []
    for pt in points:
        if any(
            ((pt[0] - q[0]) ** 2 + (pt[1] - q[1]) ** 2 + (pt[2] - q[2]) ** 2) ** 0.5 < tol_mm
            for q in out
        ):
            continue
        out.append(pt)
    return out


def _anchor_points_mm(raw_anchors: list[dict[str, Any]]) -> list[list[float]]:
    out: list[list[float]] = []
    for a in raw_anchors:
        if isinstance(a, dict) and isinstance(a.get("near"), (list, tuple)) and len(a["near"]) == 3:
            out.append(vec_m_to_mm(a["near"]))
        elif isinstance(a, (list, tuple)) and len(a) == 3:
            out.append(vec_m_to_mm(a))
    return _dedup_points_mm(out)


def _anchor_hints(raw_anchors: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    hints: list[dict[str, Any]] = []
    any_hint = False
    for a in raw_anchors:
        if isinstance(a, dict) and isinstance(a.get("near"), (list, tuple)) and len(a["near"]) == 3:
            h: dict[str, Any] = {}
            if a.get("full_loop") is True:
                h["full_loop"] = True
                any_hint = True
            ans = a.get("adjacent_normals")
            if isinstance(ans, list) and ans:
                h["adjacent_normals"] = [[float(c) for c in nv] for nv in ans if isinstance(nv, (list, tuple)) and len(nv) == 3]
                if h["adjacent_normals"]:
                    any_hint = True
            hints.append(h)
        elif isinstance(a, (list, tuple)) and len(a) == 3:
            hints.append({})
    return hints if any_hint else None


def lower_fillet(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {"radius": m_to_mm(float(node.get("radius", 0.001)))}
    raw_edges = node.get("edges") if isinstance(node.get("edges"), list) else []
    has_full_loop = any(isinstance(e, dict) and e.get("full_loop") is True for e in raw_edges)
    raw_prop = node.get("propagation")
    if isinstance(raw_prop, str) and raw_prop.strip():
        args["propagation"] = raw_prop.strip().lower()
    elif "propagate_tangent" in node and node.get("propagate_tangent") is not None:
        args["propagation"] = "tangency" if bool(node["propagate_tangent"]) else "minimal"
    elif has_full_loop or str(ctx.get("source_cad") or "").strip().lower() == "solidworks":
        args["propagation"] = "tangency"
    if raw_edges:
        pts = _anchor_points_mm(raw_edges)
        if pts:
            args["edge_anchors"] = pts
            args["anchor_tol"] = 1.0
            hints = _anchor_hints(raw_edges)
            if hints and len(hints) == len(pts):
                args["edge_anchor_hints"] = hints
    return [{"id": nid, "node_id": nid, "tool": "catia_fillet", "args": args, "expect": {}}]


def lower_chamfer(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    d1 = m_to_mm(float(node.get("distance", node.get("length", node.get("length1", 0.001)))))
    args: dict[str, Any] = {"length": d1}
    if node.get("distance2") is not None or node.get("length2") is not None:
        args["length2"] = m_to_mm(float(node.get("distance2", node.get("length2"))))
    if node.get("angle") is not None:
        args["angle"] = round(rad_to_deg(float(node["angle"])), 6)
    propagate_tangent = bool(node.get("propagate_tangent", False))
    if propagate_tangent:
        args["propagation"] = "tangency"
    raw_edges = node.get("edges")
    if isinstance(raw_edges, list):
        pts = _anchor_points_mm(raw_edges)
        if pts:
            if propagate_tangent and len(pts) > 1:
                z0 = pts[0][2]
                same_z = all(abs(p[2] - z0) <= 1e-3 for p in pts)
                kinds = {
                    str(e.get("kind") or "").strip().lower()
                    for e in raw_edges
                    if isinstance(e, dict)
                }
                if same_z and ("line" in kinds) and (("circle" in kinds) or ("arc" in kinds)):
                    first_line = next(
                        (
                            vec_m_to_mm(e["near"])
                            for e in raw_edges
                            if isinstance(e, dict)
                            and str(e.get("kind") or "").strip().lower() == "line"
                            and isinstance(e.get("near"), (list, tuple))
                            and len(e["near"]) == 3
                        ),
                        pts[0],
                    )
                    pts = [first_line]
            args["edge_anchors"] = pts
            args["anchor_tol"] = 1.0
    return [{"id": nid, "node_id": nid, "tool": "catia_chamfer", "args": args, "expect": {}}]


def lower_shell(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {"thickness": m_to_mm(float(node.get("thickness", 0.002)))}
    raw_faces = node.get("remove_faces")
    if raw_faces is None:
        raw_faces = node.get("faces_to_remove")
    if isinstance(raw_faces, list):
        pts = _anchor_points_mm(raw_faces)
        if pts:
            args["faces_to_remove"] = [{"near": pt, "near_tolerance": 2.0} for pt in pts]
    return [{"id": nid, "node_id": nid, "tool": "catia_shell", "args": args, "expect": {}}]


def lower_var_fillet(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.2 ``var_fillet`` (Option A) to ``catia_var_fillet``."""
    nid = str(node["id"])
    args: dict[str, Any] = {"anchor_tol": 1.0}
    if isinstance(node.get("edges"), list):
        pts = _anchor_points_mm(node["edges"])
        if pts:
            args["edge_anchors"] = pts
    if isinstance(node.get("control_points"), list) and node["control_points"]:
        cps: list[dict[str, Any]] = []
        for cp in node["control_points"]:
            if not isinstance(cp, dict):
                continue
            entry: dict[str, Any] = {"radius": m_to_mm(float(cp["radius"]))}
            if cp.get("ratio") is not None:
                entry["ratio"] = float(cp["ratio"])
            elif isinstance(cp.get("point"), (list, tuple)) and len(cp["point"]) == 3:
                entry["point"] = vec_m_to_mm(cp["point"])
            cps.append(entry)
        args["control_points"] = cps
    else:
        if node.get("start_radius") is not None:
            args["start_radius"] = m_to_mm(float(node["start_radius"]))
        if node.get("end_radius") is not None:
            args["end_radius"] = m_to_mm(float(node["end_radius"]))
    return [{"id": nid, "node_id": nid, "tool": "catia_var_fillet", "args": args, "expect": {}}]


_DATUM_FRAMES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {
    "front": ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
    "top": ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    "right": ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
}


def lower_draft(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.3 ``draft`` (RFC-001 §2) to multi-face ``catia_draft``."""
    nid = str(node["id"])
    angle_deg = round(rad_to_deg(float(node["angle"])), 6)
    pull = [float(c) for c in node["pull_direction"]]

    faces_sel: list[dict[str, Any]] = []
    for f in node.get("faces") or []:
        if not isinstance(f, dict) or not isinstance(f.get("near"), (list, tuple)) or len(f["near"]) != 3:
            continue
        sel: dict[str, Any] = {
            "near": vec_m_to_mm(f["near"]),
            "near_tolerance": 2.0,
        }
        if isinstance(f.get("dir"), (list, tuple)) and len(f["dir"]) == 3:
            sel["normal"] = [float(c) for c in f["dir"]]
        faces_sel.append(sel)

    args: dict[str, Any] = {
        "angle": angle_deg,
        "faces": faces_sel,
        "pull_direction": pull,
    }

    np = node.get("neutral_plane") or {}
    if isinstance(np, dict):
        if np.get("datum"):
            dkey = str(np["datum"]).strip().lower()
            base_o, base_n = _DATUM_FRAMES.get(dkey, _DATUM_FRAMES["front"])
            off_mm = m_to_mm(float(np.get("offset", 0.0) or 0.0))
            args["neutral_plane"] = {
                "origin_mm": [base_o[i] + base_n[i] * off_mm for i in range(3)],
                "normal": list(base_n),
            }
        elif isinstance(np.get("near"), (list, tuple)) and len(np["near"]) == 3:
            sel_n: dict[str, Any] = {
                "near": vec_m_to_mm(np["near"]),
                "near_tolerance": 2.0,
            }
            if isinstance(np.get("dir"), (list, tuple)) and len(np["dir"]) == 3:
                sel_n["normal"] = [float(c) for c in np["dir"]]
            args["neutral_face"] = sel_n

    return [{"id": nid, "node_id": nid, "tool": "catia_draft", "args": args, "expect": {}}]


def lower_cosmetic_thread(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower Profile 1.4 ``cosmetic_thread`` (Node #40, RFC-003 P0-A2) to ``_catia_cosmetic_thread``."""
    nid = str(node["id"])
    face_raw = node.get("face") or {}
    face_args: dict[str, Any] = {"kind": str(face_raw.get("kind") or "cylinder")}
    if isinstance(face_raw.get("near"), (list, tuple)) and len(face_raw["near"]) == 3:
        face_args["near_mm"] = vec_m_to_mm(face_raw["near"])
    if face_raw.get("radius") is not None:
        face_args["radius_mm"] = m_to_mm(float(face_raw["radius"]))
    if isinstance(face_raw.get("dir"), (list, tuple)) and len(face_raw["dir"]) == 3:
        face_args["dir"] = [float(c) for c in face_raw["dir"]]

    args: dict[str, Any] = {
        "placement": str(node.get("placement") or "external").strip().lower(),
        "face": face_args,
        "designation": str(node.get("designation") or ""),
        "major_diameter_mm": m_to_mm(float(node["major_diameter"])),
        "pitch_mm": m_to_mm(float(node["pitch"])),
        "through": bool(node.get("through", False)),
        "standard": str(node.get("standard") or "NoStandard"),
        "handedness": str(node.get("handedness") or "right").strip().lower(),
    }
    if node.get("minor_diameter") is not None:
        args["minor_diameter_mm"] = m_to_mm(float(node["minor_diameter"]))
    if node.get("depth") is not None:
        args["depth_mm"] = m_to_mm(float(node["depth"]))

    sf_raw = node.get("start_face")
    if isinstance(sf_raw, dict):
        sf_args: dict[str, Any] = {"kind": str(sf_raw.get("kind") or "plane")}
        if isinstance(sf_raw.get("near"), (list, tuple)) and len(sf_raw["near"]) == 3:
            sf_args["near_mm"] = vec_m_to_mm(sf_raw["near"])
        if isinstance(sf_raw.get("dir"), (list, tuple)) and len(sf_raw["dir"]) == 3:
            sf_args["dir"] = [float(c) for c in sf_raw["dir"]]
        args["start_face"] = sf_args

    return [{"id": nid, "node_id": nid, "tool": "_catia_cosmetic_thread", "args": args, "expect": {}}]
