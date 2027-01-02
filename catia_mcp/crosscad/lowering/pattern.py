# -*- coding: utf-8 -*-
"""Pattern and mirror node lowering (rect_pattern, circ_pattern, mirror)."""

from __future__ import annotations

from typing import Any

from catia_mcp.crosscad.units import m_to_mm, vec_m_to_mm
from catia_mcp.results import ArgumentRejected

_DATUM_TO_PLANE = {
    "front": "xy",
    "top": "zx",
    "right": "yz",
    "xy": "xy",
    "yz": "yz",
    "zx": "zx",
}

_DATUM_PAIR_TO_AXIS = {
    frozenset(("front", "top")): "x",
    frozenset(("front", "right")): "y",
    frozenset(("top", "right")): "z",
}


def _vec_to_cardinal_axis(vec: list[Any] | tuple[Any, ...]) -> tuple[str, bool] | None:
    if len(vec) != 3:
        return None
    try:
        vals = [float(vec[0]), float(vec[1]), float(vec[2])]
    except (TypeError, ValueError):
        return None
    mag = (vals[0] ** 2 + vals[1] ** 2 + vals[2] ** 2) ** 0.5
    if mag <= 1e-12:
        return None
    u = [c / mag for c in vals]
    best_i = max(range(3), key=lambda i: abs(u[i]))
    if abs(u[best_i]) >= 0.99:
        return ("xyz"[best_i], u[best_i] < 0.0)
    return None


def _resolve_circ_axis(raw_axis: Any) -> tuple[str, bool]:
    """Return ``(axis_letter, is_negative)`` for string, datum pair, vector, or anchor dict."""
    if isinstance(raw_axis, str):
        val = raw_axis.strip().lower()
        if val.startswith("-") and val[1:] in ("x", "y", "z"):
            return (val[1:], True)
        if val.startswith("+") and val[1:] in ("x", "y", "z"):
            return (val[1:], False)
        if val in ("x", "y", "z"):
            return (val, False)
    elif isinstance(raw_axis, (list, tuple)):
        res = _vec_to_cardinal_axis(raw_axis)
        if res is not None:
            return res
    elif isinstance(raw_axis, dict):
        datums = raw_axis.get("datums")
        if isinstance(datums, (list, tuple)) and len(datums) >= 2:
            key = frozenset(str(d).strip().lower() for d in datums[:2])
            if key in _DATUM_PAIR_TO_AXIS:
                return (_DATUM_PAIR_TO_AXIS[key], False)
        dir_vec = raw_axis.get("dir") or raw_axis.get("direction") or raw_axis.get("axis")
        if isinstance(dir_vec, (list, tuple)):
            res = _vec_to_cardinal_axis(dir_vec)
            if res is not None:
                return res
    return ("z", False)


def _resolve_circ_center_mm(node: dict[str, Any]) -> list[float] | None:
    raw_c = node.get("center")
    if isinstance(raw_c, (list, tuple)) and len(raw_c) == 3:
        return vec_m_to_mm(raw_c)
    raw_axis = node.get("axis")
    if isinstance(raw_axis, dict):
        for key in ("point", "origin", "center", "near"):
            val = raw_axis.get(key)
            if isinstance(val, (list, tuple)) and len(val) == 3:
                return vec_m_to_mm(val)
    return None


def lower_linear_pattern(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    args: dict[str, Any] = {
        "dir1_count": int(node.get("count1", node.get("count", 2))),
        "dir1_spacing": m_to_mm(float(node.get("spacing1", node.get("spacing", 0.01)))),
    }
    raw_dir = str(node.get("direction", "x")).strip().lower()
    if raw_dir.startswith("-"):
        args["dir1_axis"] = raw_dir[1:] if raw_dir[1:] in ("x", "y", "z") else "x"
        args["reverse_dir1"] = True
    elif raw_dir in ("x", "y", "z"):
        args["dir1_axis"] = raw_dir
    if node.get("reverse_dir1") is not None:
        args["reverse_dir1"] = bool(node["reverse_dir1"])
    if node.get("count2") is not None:
        args["dir2_count"] = int(node["count2"])
    if node.get("spacing2") is not None:
        args["dir2_spacing"] = m_to_mm(float(node["spacing2"]))
    if node.get("direction2") is not None:
        d2 = str(node["direction2"]).strip().lower()
        if d2.startswith("-"):
            args["dir2_axis"] = d2[1:] if d2[1:] in ("x", "y", "z") else "y"
            args["reverse_dir2"] = True
        elif d2 in ("x", "y", "z"):
            args["dir2_axis"] = d2
    if node.get("feature") is not None:
        args["feature_name"] = f"$node.{node['feature']}"
    return [{"id": nid, "node_id": nid, "tool": "catia_rect_pattern", "args": args, "expect": {"check_bbox_span": True}}]


def lower_circular_pattern(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    count = int(node.get("count", 2))
    angle_deg = float(node.get("angle_deg", 360.0))
    equal_spacing = True if node.get("equal_spacing") is None else bool(node.get("equal_spacing"))
    axis_letter, neg_axis = _resolve_circ_axis(node.get("axis"))
    rev_flag = True
    if node.get("reversed") is not None:
        rev_flag = not bool(node["reversed"])
    if neg_axis:
        rev_flag = not rev_flag
    args: dict[str, Any] = {
        "count": count,
        "axis": axis_letter,
        "reverse": rev_flag,
    }
    if not equal_spacing:
        args["angular_spacing"] = angle_deg
    elif abs(angle_deg - 360.0) <= 1e-6:
        args["angular_spacing"] = angle_deg / max(1, count)
    else:
        args["angular_spacing"] = angle_deg / max(1, count - 1)
    ctr_mm = _resolve_circ_center_mm(node)
    if ctr_mm is not None:
        args["center"] = ctr_mm
    raw_feats = node.get("features")
    if isinstance(raw_feats, list) and raw_feats:
        feat_refs = [f"$node.{f}" for f in raw_feats if f is not None and str(f).strip()]
        if len(feat_refs) == 1:
            args["feature_name"] = feat_refs[0]
        elif feat_refs:
            args["feature_names"] = feat_refs
    elif node.get("feature") is not None:
        args["feature_name"] = f"$node.{node['feature']}"
    return [{"id": nid, "node_id": nid, "tool": "catia_circ_pattern", "args": args, "expect": {}}]


def lower_mirror(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    nid = str(node["id"])
    raw_plane = node.get("plane", "right")
    if isinstance(raw_plane, dict):
        plane_key = str(raw_plane.get("datum") or "right").strip().lower()
    else:
        plane_key = str(raw_plane).strip().lower()
    plane = _DATUM_TO_PLANE.get(plane_key, "yz")
    # catia_mirror mirrors the whole body (refuses feature_name with MIRROR_SEED_UNSUPPORTED).
    return [{"id": nid, "node_id": nid, "tool": "catia_mirror", "args": {"plane": plane}, "expect": {}}]


def lower_mirror_body(node: dict[str, Any], ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """Lower CrossCAD-IR ``mirror_body`` to whole-body ``catia_mirror(allow_body_mirror=True)``."""
    nid = str(node["id"])
    if node.get("merge_solids") is False:
        raise ArgumentRejected(
            f"mirror_body node {nid!r} with merge_solids=false is not yet supported in CATIA lowering.",
            code="GAP_MIRROR_BODY_UNMERGED_UNSUPPORTED",
            stage="validate",
        )
    raw_plane = node.get("plane", "right")
    if isinstance(raw_plane, dict):
        offset_m = float(raw_plane.get("offset", 0.0) or 0.0)
        if abs(offset_m) > 1e-9:
            raise ArgumentRejected(
                f"mirror_body node {nid!r} with non-zero plane offset ({offset_m} m) "
                "is not supported by canonical-datum catia_mirror.",
                code="GAP_MIRROR_BODY_OFFSET_PLANE_UNSUPPORTED",
                stage="validate",
            )
        plane_key = str(raw_plane.get("datum") or "right").strip().lower()
    else:
        plane_key = str(raw_plane).strip().lower()
    plane = _DATUM_TO_PLANE.get(plane_key)
    if plane is None:
        raise ArgumentRejected(
            f"mirror_body node {nid!r} uses unsupported plane {raw_plane!r}.",
            code="GAP_MIRROR_BODY_OFFSET_PLANE_UNSUPPORTED",
            stage="validate",
        )
    return [
        {
            "id": nid,
            "node_id": nid,
            "tool": "catia_mirror",
            "args": {"plane": plane, "allow_body_mirror": True},
            "expect": {},
        }
    ]
