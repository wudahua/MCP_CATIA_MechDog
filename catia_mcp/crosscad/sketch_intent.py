# -*- coding: utf-8 -*-
"""Phase 8 sketch design-intent helpers: priority ordering, drift guard, consumer & exporter.

Governance invariants (FROZEN — never relax):
  * ``MAX_REBUILD_DISP_MM = 1e-3`` (1e-6 m single-item rollback threshold)
  * ``INTENT_LINEAR_TOL_M = 1e-5`` (1e-5 m source drift guard)
  * ``INTENT_ANGLE_TOL_RAD = 1e-4`` (1e-4 rad source drift guard)
  * Never inject synthetic ``fix`` constraints or call ``auto_dimension``.
  * Never approximate unsupported anchors (e.g. Virtual Sharp / external refs);
    explicitly drop and account in ``dropped_external_relations`` /
    ``dropped_unsupported_anchors``.
"""

from __future__ import annotations

import math
from typing import Any

MAX_REBUILD_DISP_MM = 1e-3  # Frozen: 1e-6 m
INTENT_LINEAR_TOL_M = 1e-5  # Frozen
INTENT_ANGLE_TOL_RAD = 1e-4  # Frozen

# B30 SP0 empirically verified CatConstraintType integers
CST_FIX = 0
CST_DISTANCE = 1
CST_COINCIDENT = 2
CST_CONCENTRIC = 3
CST_TANGENT = 4
CST_LENGTH = 5
CST_ANGLE = 6
CST_PARALLEL = 8
CST_HORIZONTAL = 10
CST_PERPENDICULAR = 11
CST_VERTICAL = 13
CST_RADIUS = 14
CST_SYMMETRIC = 15

# Priority tiers matching Phase 8 task card
_CONSTRAINT_PRIORITY: dict[str, int] = {
    "coincident": 1,
    "point_on": 1,
    "midpoint": 1,
    "horizontal": 2,
    "vertical": 2,
    "tangent": 3,
    "parallel": 3,
    "perpendicular": 3,
    "concentric": 4,
    "collinear": 4,
    "symmetric": 4,
    "equal": 4,
    "equal_length": 4,
    "equal_radius": 4,
    "fix": 5,
}

_VB_INTENT_HELPERS = (
    "Public Function sxi_type(o)\n"
    "    sxi_type = TypeName(o)\n"
    "End Function\n"
    "Public Function sxi_pt(p)\n"
    "    Dim a(1)\n"
    "    p.GetCoordinates a\n"
    "    sxi_pt = a\n"
    "End Function\n"
    "Public Function sxi_circ(c)\n"
    "    Dim o(1), r(2)\n"
    "    c.GetCenter o\n"
    "    r(0) = o(0): r(1) = o(1): r(2) = c.Radius\n"
    "    sxi_circ = r\n"
    "End Function\n"
    "Public Function sxi_el(cst, k)\n"
    "    On Error Resume Next\n"
    "    Dim e\n"
    "    Set e = cst.GetConstraintElement(k)\n"
    "    If Err.Number <> 0 Or e Is Nothing Then\n"
    "        sxi_el = \"\"\n"
    "    Else\n"
    "        sxi_el = e.Name\n"
    "    End If\n"
    "End Function\n"
    "Public Function sxi_el_disp(cst, k)\n"
    "    On Error Resume Next\n"
    "    Dim e\n"
    "    Set e = cst.GetConstraintElement(k)\n"
    "    If Err.Number <> 0 Or e Is Nothing Then\n"
    "        sxi_el_disp = \"\"\n"
    "    Else\n"
    "        sxi_el_disp = e.DisplayName\n"
    "    End If\n"
    "End Function\n"
    "Public Function sxi_same(cst, k, target)\n"
    "    On Error Resume Next\n"
    "    Dim e\n"
    "    Set e = cst.GetConstraintElement(k)\n"
    "    If Err.Number <> 0 Or e Is Nothing Then\n"
    "        sxi_same = False\n"
    "    ElseIf e.DisplayName = target.Name Or e.Name = target.Name Then\n"
    "        sxi_same = True\n"
    "    Else\n"
    "        sxi_same = False\n"
    "    End If\n"
    "End Function\n"
)


def _vb(app: Any, fn: str, args: list[Any]) -> Any:
    return app.SystemService.Evaluate(_VB_INTENT_HELPERS, 0, fn, args)


def order_sketch_intent_items(
    constraints: list[dict[str, Any]] | None,
    dimensions: list[dict[str, Any]] | None,
) -> list[tuple[str, dict[str, Any]]]:
    """Return ``[(kind, item), ...]`` stably sorted by Phase 8 priority tiers.

    ``kind`` is ``'constraint'`` or ``'dimension'``.
    """
    cs = [
        (idx, c)
        for idx, c in enumerate(constraints or [])
        if isinstance(c, dict)
    ]
    cs.sort(key=lambda pair: (_CONSTRAINT_PRIORITY.get(str(pair[1].get("type") or "").lower(), 6), pair[0]))
    out: list[tuple[str, dict[str, Any]]] = [("constraint", c) for _i, c in cs]
    for d in dimensions or []:
        if isinstance(d, dict):
            out.append(("dimension", d))
    return out


def _line_geom_m(prim: dict[str, Any]) -> tuple[float, float, float, float, float, float, float] | None:
    if prim.get("kind") != "line":
        return None
    vals = [prim.get(k) for k in ("x1", "y1", "x2", "y2")]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        return None
    x1, y1, x2, y2 = (float(v) for v in vals)
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 1e-12:
        return None
    return x1, y1, x2, y2, (x2 - x1) / length, (y2 - y1) / length, length


def _circle_geom_m(prim: dict[str, Any]) -> tuple[float, float, float] | None:
    pk = prim.get("kind")
    if pk == "circle":
        cx = float(prim.get("cx", 0.0))
        cy = float(prim.get("cy", 0.0))
        rad = (0.5 * float(prim["diameter"])) if "diameter" in prim else float(prim.get("radius", 0.0))
        return (cx, cy, rad) if rad > 0.0 else None
    if pk == "arc":
        cx, cy = float(prim["cx"]), float(prim["cy"])
        r = math.hypot(float(prim["x1"]) - cx, float(prim["y1"]) - cy)
        return (cx, cy, r) if r > 1e-12 else None
    if pk == "arc_3point":
        x1, y1 = float(prim["x1"]), float(prim["y1"])
        xm, ym = float(prim["xm"]), float(prim["ym"])
        x2, y2 = float(prim["x2"]), float(prim["y2"])
        d = 2.0 * (x1 * (ym - y2) + xm * (y2 - y1) + x2 * (y1 - ym))
        if abs(d) <= 1e-15:
            return None
        s1 = x1 * x1 + y1 * y1
        sm = xm * xm + ym * ym
        s2 = x2 * x2 + y2 * y2
        cx = (s1 * (ym - y2) + sm * (y2 - y1) + s2 * (y1 - ym)) / d
        cy = (s1 * (x2 - xm) + sm * (x1 - x2) + s2 * (xm - x1)) / d
        return (cx, cy, math.hypot(x1 - cx, y1 - cy))
    return None


def _ref_point_2d_m(prim: dict[str, Any] | None, role: str, *, is_origin: bool = False) -> tuple[float, float] | None:
    if is_origin:
        return (0.0, 0.0)
    if not isinstance(prim, dict):
        return None
    pk = prim.get("kind")
    if pk == "point":
        return (float(prim["x"]), float(prim["y"])) if ("x" in prim and "y" in prim) else None
    if pk == "line":
        lg = _line_geom_m(prim)
        if lg is None:
            return None
        x1, y1, x2, y2, _ux, _uy, _l = lg
        if role == "start":
            return (x1, y1)
        if role == "end":
            return (x2, y2)
        if role in ("mid", "center", "whole"):
            return (0.5 * (x1 + x2), 0.5 * (y1 + y2))
        return None
    cg = _circle_geom_m(prim)
    if cg is not None:
        cx, cy, rad = cg
        if role in ("center", "whole"):
            return (cx, cy)
        if role == "left_tangent":
            return (cx - rad, cy)
        if role == "right_tangent":
            return (cx + rad, cy)
        if role == "top_tangent":
            return (cx, cy + rad)
        if role == "bottom_tangent":
            return (cx, cy - rad)
        if pk in ("arc", "arc_3point"):
            if role == "start" and "x1" in prim and "y1" in prim:
                return (float(prim["x1"]), float(prim["y1"]))
            if role == "end" and "x2" in prim and "y2" in prim:
                return (float(prim["x2"]), float(prim["y2"]))
            if role == "mid" and "xm" in prim and "ym" in prim:
                return (float(prim["xm"]), float(prim["ym"]))
    return None


def _resolve_ref_pair(ref: dict[str, Any], profile_by_eid: dict[str, dict[str, Any]]) -> tuple[bool, dict[str, Any] | None, str]:
    eid = str(ref.get("eid") or "")
    role = str(ref.get("point") or "whole")
    if eid == "@origin":
        return True, None, role
    return False, profile_by_eid.get(eid), role


def check_intent_drift_constraint(
    cst: dict[str, Any],
    profile_by_eid: dict[str, dict[str, Any]],
) -> bool:
    """Return ``True`` if geometric constraint agrees with exported ``profile`` within frozen tolerances."""
    ctype = str(cst.get("type") or "").lower()
    refs = cst.get("refs") or []
    if not isinstance(refs, list) or not refs:
        return False
    resolved = [_resolve_ref_pair(r, profile_by_eid) for r in refs]
    if any((not is_org) and (prim is None) for is_org, prim, _role in resolved):
        return False

    if ctype == "horizontal" and len(resolved) == 1:
        _o, p, _r = resolved[0]
        lg = _line_geom_m(p) if p else None
        return lg is not None and abs(lg[3] - lg[1]) <= INTENT_LINEAR_TOL_M
    if ctype == "vertical" and len(resolved) == 1:
        _o, p, _r = resolved[0]
        lg = _line_geom_m(p) if p else None
        return lg is not None and abs(lg[2] - lg[0]) <= INTENT_LINEAR_TOL_M
    if ctype == "parallel" and len(resolved) == 2:
        l1 = _line_geom_m(resolved[0][1]) if resolved[0][1] else None
        l2 = _line_geom_m(resolved[1][1]) if resolved[1][1] else None
        if l1 and l2:
            cross = abs(l1[4] * l2[5] - l1[5] * l2[4])
            return cross <= math.sin(INTENT_ANGLE_TOL_RAD) + 1e-9
        return False
    if ctype == "perpendicular" and len(resolved) == 2:
        l1 = _line_geom_m(resolved[0][1]) if resolved[0][1] else None
        l2 = _line_geom_m(resolved[1][1]) if resolved[1][1] else None
        if l1 and l2:
            dot = abs(l1[4] * l2[4] + l1[5] * l2[5])
            return dot <= math.sin(INTENT_ANGLE_TOL_RAD) + 1e-9
        return False
    if ctype == "concentric" and len(resolved) == 2:
        c1 = _circle_geom_m(resolved[0][1]) if resolved[0][1] else None
        c2 = _circle_geom_m(resolved[1][1]) if resolved[1][1] else None
        if c1 and c2:
            return math.hypot(c1[0] - c2[0], c1[1] - c2[1]) <= INTENT_LINEAR_TOL_M
        p1 = _ref_point_2d_m(resolved[0][1], resolved[0][2], is_origin=resolved[0][0])
        p2 = _ref_point_2d_m(resolved[1][1], resolved[1][2], is_origin=resolved[1][0])
        return p1 is not None and p2 is not None and math.hypot(p1[0] - p2[0], p1[1] - p2[1]) <= INTENT_LINEAR_TOL_M
    if ctype == "coincident" and len(resolved) == 2:
        p1 = _ref_point_2d_m(resolved[0][1], resolved[0][2], is_origin=resolved[0][0])
        p2 = _ref_point_2d_m(resolved[1][1], resolved[1][2], is_origin=resolved[1][0])
        return p1 is not None and p2 is not None and math.hypot(p1[0] - p2[0], p1[1] - p2[1]) <= INTENT_LINEAR_TOL_M
    if ctype == "tangent" and len(resolved) == 2:
        a, b = resolved[0][1], resolved[1][1]
        if a is None or b is None:
            return False
        la, ca = _line_geom_m(a), _circle_geom_m(a)
        lb, cb = _line_geom_m(b), _circle_geom_m(b)
        if la and cb:
            dist = abs((cb[0] - la[0]) * la[5] - (cb[1] - la[1]) * la[4])
            return abs(dist - cb[2]) <= INTENT_LINEAR_TOL_M
        if lb and ca:
            dist = abs((ca[0] - lb[0]) * lb[5] - (ca[1] - lb[1]) * lb[4])
            return abs(dist - ca[2]) <= INTENT_LINEAR_TOL_M
        if ca and cb:
            d = math.hypot(ca[0] - cb[0], ca[1] - cb[1])
            return abs(d - (ca[2] + cb[2])) <= INTENT_LINEAR_TOL_M or abs(d - abs(ca[2] - cb[2])) <= INTENT_LINEAR_TOL_M
        return False
    return True


def check_intent_drift_dimension(
    dim: dict[str, Any],
    profile_by_eid: dict[str, dict[str, Any]],
) -> bool:
    """Return ``True`` if driving/ref dimension agrees with exported ``profile`` within frozen tolerances."""
    dtype = str(dim.get("type") or "").lower()
    raw_val = dim.get("value")
    if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
        return False
    val = float(raw_val)
    refs = dim.get("refs") or []
    if not isinstance(refs, list) or not refs:
        return False
    resolved = [_resolve_ref_pair(r, profile_by_eid) for r in refs]
    if any((not is_org) and (prim is None) for is_org, prim, _role in resolved):
        return False

    if dtype == "length" and len(resolved) == 1 and resolved[0][1] is not None:
        lg = _line_geom_m(resolved[0][1])
        return lg is not None and abs(lg[6] - val) <= INTENT_LINEAR_TOL_M
    if dtype == "radius" and len(resolved) == 1 and resolved[0][1] is not None:
        cg = _circle_geom_m(resolved[0][1])
        return cg is not None and abs(cg[2] - val) <= INTENT_LINEAR_TOL_M
    if dtype == "diameter" and len(resolved) == 1 and resolved[0][1] is not None:
        cg = _circle_geom_m(resolved[0][1])
        return cg is not None and abs(2.0 * cg[2] - val) <= INTENT_LINEAR_TOL_M
    if dtype == "distance" and len(resolved) == 2:
        p1 = _ref_point_2d_m(resolved[0][1], resolved[0][2], is_origin=resolved[0][0])
        p2 = _ref_point_2d_m(resolved[1][1], resolved[1][2], is_origin=resolved[1][0])
        if p1 and p2:
            return abs(math.hypot(p2[0] - p1[0], p2[1] - p1[1]) - val) <= INTENT_LINEAR_TOL_M
        return False
    if dtype == "horizontal_distance" and len(resolved) == 2:
        p1 = _ref_point_2d_m(resolved[0][1], resolved[0][2], is_origin=resolved[0][0])
        p2 = _ref_point_2d_m(resolved[1][1], resolved[1][2], is_origin=resolved[1][0])
        return p1 is not None and p2 is not None and abs(abs(p2[0] - p1[0]) - val) <= INTENT_LINEAR_TOL_M
    if dtype == "vertical_distance" and len(resolved) == 2:
        p1 = _ref_point_2d_m(resolved[0][1], resolved[0][2], is_origin=resolved[0][0])
        p2 = _ref_point_2d_m(resolved[1][1], resolved[1][2], is_origin=resolved[1][0])
        return p1 is not None and p2 is not None and abs(abs(p2[1] - p1[1]) - val) <= INTENT_LINEAR_TOL_M
    if dtype == "angle" and len(resolved) == 2:
        l1 = _line_geom_m(resolved[0][1]) if resolved[0][1] else None
        l2 = _line_geom_m(resolved[1][1]) if resolved[1][1] else None
        if l1 and l2:
            dot = max(-1.0, min(1.0, l1[4] * l2[4] + l1[5] * l2[5]))
            ang = math.acos(dot)
            return abs(ang - val) <= INTENT_ANGLE_TOL_RAD or abs((math.pi - ang) - val) <= INTENT_ANGLE_TOL_RAD
        return False
    return True


def build_intent_summary(
    *,
    source_is_fully_defined: bool,
    source_constraint_count: int,
    source_dimension_count: int,
    exported_constraint_count: int,
    exported_dimension_count: int,
    dropped_external_relations: int = 0,
    dropped_unsupported_anchors: int = 0,
    dropped_drift_constraints: int = 0,
    dropped_drift_dimensions: int = 0,
) -> dict[str, Any]:
    """Build a schema-valid ``sketch.intent_summary`` dict."""
    out: dict[str, Any] = {
        "source_is_fully_defined": bool(source_is_fully_defined),
        "source_constraint_count": int(source_constraint_count),
        "source_dimension_count": int(source_dimension_count),
        "exported_constraint_count": int(exported_constraint_count),
        "exported_dimension_count": int(exported_dimension_count),
        "dropped_external_relations": int(dropped_external_relations),
        "dropped_drift_constraints": int(dropped_drift_constraints),
        "dropped_drift_dimensions": int(dropped_drift_dimensions),
    }
    if dropped_unsupported_anchors > 0:
        out["dropped_unsupported_anchors"] = int(dropped_unsupported_anchors)
    return out


def aggregate_design_intent_metrics(per_sketch: list[dict[str, Any]]) -> dict[str, int]:
    """Aggregate per-sketch ``design_intent_metrics`` dicts into one part-level summary."""
    keys = (
        "sketches_total",
        "fully_defined_sketches",
        "constraints_source",
        "constraints_exported",
        "constraints_retained",
        "constraints_rolled_back",
        "dimensions_source",
        "dimensions_exported",
        "dimensions_retained",
        "dimensions_rolled_back",
        "dropped_external_relations",
    )
    out = {k: 0 for k in keys}
    for row in per_sketch:
        if not isinstance(row, dict):
            continue
        for k in keys:
            out[k] += int(row.get(k) or 0)
    return out


def _snapshot_sketch_curves(app: Any, curves: list[tuple[str, Any]]) -> dict[str, dict[str, Any]]:
    snap: dict[str, dict[str, Any]] = {}
    for gtn, obj in curves:
        name = str(getattr(obj, "Name", "") or "")
        if not name:
            continue
        try:
            if gtn == "Line2D":
                sp = [float(x) for x in _vb(app, "sxi_pt", [obj.StartPoint])]
                ep = [float(x) for x in _vb(app, "sxi_pt", [obj.EndPoint])]
                snap[name] = {"kind": "Line2D", "obj": obj, "sp": sp, "ep": ep}
            elif gtn == "Circle2D":
                cx, cy, rad = [float(x) for x in _vb(app, "sxi_circ", [obj])]
                entry: dict[str, Any] = {"kind": "Circle2D", "obj": obj, "cx": cx, "cy": cy, "r": rad}
                try:
                    entry["sp"] = [float(x) for x in _vb(app, "sxi_pt", [obj.StartPoint])]
                    entry["ep"] = [float(x) for x in _vb(app, "sxi_pt", [obj.EndPoint])]
                except Exception:  # noqa: BLE001
                    pass
                snap[name] = entry
        except Exception:  # noqa: BLE001
            continue
    return snap


def _max_disp_mm(before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]) -> float:
    worst = 0.0
    for name, b in before.items():
        a = after.get(name)
        if not a:
            continue
        if b["kind"] == "Line2D":
            for k in ("sp", "ep"):
                worst = max(worst, math.hypot(a[k][0] - b[k][0], a[k][1] - b[k][1]))
        elif b["kind"] == "Circle2D":
            worst = max(worst, math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]))
            worst = max(worst, abs(a["r"] - b["r"]))
            for k in ("sp", "ep"):
                if k in b and k in a:
                    worst = max(worst, math.hypot(a[k][0] - b[k][0], a[k][1] - b[k][1]))
    return worst


def _restore_curve_coords(snap: dict[str, dict[str, Any]]) -> None:
    """Best-effort restore of pre-constraint 2D coordinates after a conflicting constraint rollback."""
    for s in snap.values():
        obj = s["obj"]
        try:
            if s["kind"] == "Line2D":
                obj.SetData(s["sp"][0], s["sp"][1], s["ep"][0] - s["sp"][0], s["ep"][1] - s["sp"][1])
                try:
                    obj.StartPoint.SetData(s["sp"][0], s["sp"][1])
                    obj.EndPoint.SetData(s["ep"][0], s["ep"][1])
                except Exception:  # noqa: BLE001
                    pass
            elif s["kind"] == "Circle2D":
                try:
                    obj.CenterPoint.SetData(s["cx"], s["cy"])
                except Exception:  # noqa: BLE001
                    pass
                try:
                    obj.SetData(s["cx"], s["cy"], s["r"])
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            continue


def _collect_live_curves(app: Any, sketch: Any) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    ge = sketch.GeometricElements
    for i in range(1, int(ge.Count) + 1):
        el = ge.Item(i)
        try:
            gtn = str(_vb(app, "sxi_type", [el]) or "")
        except Exception:  # noqa: BLE001
            continue
        if gtn in ("Axis2D", "Point2D"):
            continue
        out.append((gtn, el))
    return out


def _resolve_live_ref(
    app: Any,
    part: Any,
    sketch: Any,
    factory2d: Any,
    ref_spec: dict[str, Any],
    eid_to_curve: dict[str, tuple[str, Any]],
) -> Any | None:
    eid = str(ref_spec.get("eid") or "")
    role = str(ref_spec.get("point") or "whole").lower()
    if eid == "@origin":
        return part.CreateReferenceFromObject(sketch.AbsoluteAxis.Origin)
    pair = eid_to_curve.get(eid)
    if pair is None:
        return None
    gtn, obj = pair
    if role == "whole":
        return part.CreateReferenceFromObject(obj)
    if gtn == "Point2D":
        return part.CreateReferenceFromObject(obj)
    if role == "start":
        return part.CreateReferenceFromObject(obj.StartPoint)
    if role == "end":
        return part.CreateReferenceFromObject(obj.EndPoint)
    if role == "center" and gtn == "Circle2D":
        try:
            cp = obj.CenterPoint
            return part.CreateReferenceFromObject(cp)
        except Exception:  # noqa: BLE001
            try:
                cx, cy, _r = [float(x) for x in _vb(app, "sxi_circ", [obj])]
                cp = factory2d.CreatePoint(cx, cy)
                obj.CenterPoint = cp
                return part.CreateReferenceFromObject(cp)
            except Exception:  # noqa: BLE001
                return None
    # Unsupported point roles (e.g. left_tangent/right_tangent/top_tangent/bottom_tangent/mid)
    # fail closed rather than approximating to a nearby endpoint.
    return None


def apply_sketch_design_intent(
    conn: Any,
    part: Any,
    sketch: Any,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Apply Phase 8 ``constraints[]`` and ``dimensions[]`` onto an open CATIA sketch with rollback."""
    app = conn.app
    profile = args.get("profile") or []
    constraints_spec = args.get("constraints") or []
    dimensions_spec = args.get("dimensions") or []
    summary = args.get("intent_summary") if isinstance(args.get("intent_summary"), dict) else {}
    sketch_id = str(args.get("sketch_id") or getattr(sketch, "Name", "sketch"))

    live_curves = _collect_live_curves(app, sketch)
    profile_by_eid: dict[str, dict[str, Any]] = {}
    eid_to_curve: dict[str, tuple[str, Any]] = {}
    curve_idx = 0
    for prim in profile:
        if not isinstance(prim, dict):
            continue
        eid = prim.get("eid")
        if isinstance(eid, str) and eid:
            profile_by_eid[eid] = prim
        if str(prim.get("kind") or "").lower() == "rectangle":
            # A rectangle creates 4 lines in CATIA; map only if no constraint targets it directly
            curve_idx += 4
            continue
        if curve_idx < len(live_curves):
            if isinstance(eid, str) and eid:
                eid_to_curve[eid] = live_curves[curve_idx]
            curve_idx += 1

    csts = sketch.Constraints
    factory2d = sketch.Factory2D
    ordered = order_sketch_intent_items(constraints_spec, dimensions_spec)

    c_retained = 0
    c_rolled = 0
    d_retained = 0
    d_rolled = 0
    warnings: list[dict[str, Any]] = []

    for kind, item in ordered:
        refs_raw = item.get("refs") or []
        if not isinstance(refs_raw, list) or not refs_raw:
            if kind == "constraint":
                c_rolled += 1
            else:
                d_rolled += 1
            warnings.append({"code": "SKETCH_INTENT_UNRESOLVED", "node_id": sketch_id, "message": f"{kind} missing refs: {item.get('type')}"})
            continue

        resolved_refs = [_resolve_live_ref(app, part, sketch, factory2d, r, eid_to_curve) for r in refs_raw]
        if any(rr is None for rr in resolved_refs):
            if kind == "constraint":
                c_rolled += 1
            else:
                d_rolled += 1
            warnings.append({
                "code": "SKETCH_INTENT_ANCHOR_UNSUPPORTED",
                "node_id": sketch_id,
                "message": f"Skipped {kind} '{item.get('type')}' (unsupported anchor or unmapped eid; never approximated).",
            })
            continue

        # Pre-check geometric agreement before invoking CATIA's solver so contradictory
        # constraints (e.g. vertical on a horizontal line) never dirty prior valid locks.
        geom_ok = (
            check_intent_drift_constraint(item, profile_by_eid)
            if kind == "constraint"
            else check_intent_drift_dimension(item, profile_by_eid)
        )
        if not geom_ok:
            if kind == "constraint":
                c_rolled += 1
            else:
                d_rolled += 1
            warnings.append({
                "code": "SKETCH_INTENT_ROLLED_BACK",
                "node_id": sketch_id,
                "message": f"Rejected contradictory {kind} '{item.get('type')}' in geometric pre-check before polluting solver.",
            })
            continue

        before_snap = _snapshot_sketch_curves(app, live_curves)
        cst_obj = None
        try:
            if kind == "constraint":
                ctype = str(item.get("type") or "").lower()
                if ctype == "horizontal" and len(resolved_refs) == 1:
                    cst_obj = csts.AddMonoEltCst(CST_HORIZONTAL, resolved_refs[0])
                elif ctype == "vertical" and len(resolved_refs) == 1:
                    cst_obj = csts.AddMonoEltCst(CST_VERTICAL, resolved_refs[0])
                elif ctype == "fix" and len(resolved_refs) == 1:
                    cst_obj = csts.AddMonoEltCst(CST_FIX, resolved_refs[0])
                elif ctype in ("coincident", "point_on") and len(resolved_refs) == 2:
                    cst_obj = csts.AddBiEltCst(CST_COINCIDENT, resolved_refs[0], resolved_refs[1])
                elif ctype == "concentric" and len(resolved_refs) == 2:
                    both_pts = all(str(r.get("point") or "whole").lower() == "center" for r in refs_raw)
                    cst_obj = csts.AddBiEltCst(CST_COINCIDENT if both_pts else CST_CONCENTRIC, resolved_refs[0], resolved_refs[1])
                elif ctype == "tangent" and len(resolved_refs) == 2:
                    cst_obj = csts.AddBiEltCst(CST_TANGENT, resolved_refs[0], resolved_refs[1])
                elif ctype == "parallel" and len(resolved_refs) == 2:
                    cst_obj = csts.AddBiEltCst(CST_PARALLEL, resolved_refs[0], resolved_refs[1])
                elif ctype == "perpendicular" and len(resolved_refs) == 2:
                    cst_obj = csts.AddBiEltCst(CST_PERPENDICULAR, resolved_refs[0], resolved_refs[1])
                elif ctype == "symmetric" and len(resolved_refs) == 3:
                    cst_obj = csts.AddTriEltCst(CST_SYMMETRIC, resolved_refs[0], resolved_refs[1], resolved_refs[2])
                else:
                    c_rolled += 1
                    warnings.append({
                        "code": "SKETCH_INTENT_CONSTRAINT_UNSUPPORTED",
                        "node_id": sketch_id,
                        "message": f"Constraint type '{ctype}' ({len(resolved_refs)} refs) not mapped on CATIA; skipped safely.",
                    })
                    continue
            else:
                dtype = str(item.get("type") or "").lower()
                val_si = float(item["value"])
                if dtype in ("radius", "diameter") and len(resolved_refs) == 1:
                    target_r_mm = val_si * (0.5 if dtype == "diameter" else 1.0) * 1e3
                    tgt_eid = str(refs_raw[0].get("eid") or "")
                    tgt_pair = eid_to_curve.get(tgt_eid)
                    tgt_obj = tgt_pair[1] if tgt_pair else None
                    reused = None
                    if tgt_obj is not None:
                        for ci in range(1, int(csts.Count) + 1):
                            ec = csts.Item(ci)
                            try:
                                if int(ec.Type) != CST_RADIUS:
                                    continue
                                if not bool(_vb(app, "sxi_same", [ec, 1, tgt_obj])):
                                    continue
                                if abs(float(ec.Dimension.Value) - target_r_mm) <= MAX_REBUILD_DISP_MM:
                                    reused = ec
                                    break
                            except Exception:  # noqa: BLE001
                                continue
                    if reused is not None:
                        dim_name = str(item.get("name") or "").strip()
                        if dim_name:
                            try:
                                reused.Name = dim_name
                            except Exception:  # noqa: BLE001
                                pass
                        if item.get("driving") is False:
                            try:
                                reused.Mode = 1
                            except Exception:  # noqa: BLE001
                                pass
                        d_retained += 1
                        continue
                    cst_obj = csts.AddMonoEltCst(CST_RADIUS, resolved_refs[0])
                    cst_obj.Dimension.Value = target_r_mm
                elif dtype == "length" and len(resolved_refs) == 1:
                    cst_obj = csts.AddMonoEltCst(CST_LENGTH, resolved_refs[0])
                    cst_obj.Dimension.Value = val_si * 1e3
                elif dtype in ("distance", "horizontal_distance", "vertical_distance") and len(resolved_refs) == 2:
                    if dtype == "distance":
                        aligned_ok = True
                    else:
                        o1, pr1, r1 = _resolve_ref_pair(refs_raw[0], profile_by_eid)
                        o2, pr2, r2 = _resolve_ref_pair(refs_raw[1], profile_by_eid)
                        pt1 = _ref_point_2d_m(pr1, r1, is_origin=o1)
                        pt2 = _ref_point_2d_m(pr2, r2, is_origin=o2)
                        if dtype == "horizontal_distance":
                            aligned_ok = pt1 is not None and pt2 is not None and abs(pt2[1] - pt1[1]) <= INTENT_LINEAR_TOL_M
                        else:
                            aligned_ok = pt1 is not None and pt2 is not None and abs(pt2[0] - pt1[0]) <= INTENT_LINEAR_TOL_M
                    if not aligned_ok:
                        d_rolled += 1
                        warnings.append({
                            "code": "SKETCH_INTENT_DIMENSION_UNSUPPORTED",
                            "node_id": sketch_id,
                            "message": f"Dimension '{dtype}' refs are not axis-aligned; skipped safely without approximation.",
                        })
                        continue
                    cst_obj = csts.AddBiEltCst(CST_DISTANCE, resolved_refs[0], resolved_refs[1])
                    cst_obj.Dimension.Value = val_si * 1e3
                elif dtype == "angle" and len(resolved_refs) == 2:
                    cst_obj = csts.AddBiEltCst(CST_ANGLE, resolved_refs[0], resolved_refs[1])
                    cst_obj.Dimension.Value = math.degrees(val_si)
                else:
                    d_rolled += 1
                    warnings.append({
                        "code": "SKETCH_INTENT_DIMENSION_UNSUPPORTED",
                        "node_id": sketch_id,
                        "message": f"Dimension type '{dtype}' ({len(resolved_refs)} refs) not mapped on CATIA; skipped safely.",
                    })
                    continue
                if item.get("driving") is False:
                    cst_obj.Mode = 1
                dim_name = str(item.get("name") or "").strip()
                if dim_name:
                    try:
                        cst_obj.Name = dim_name
                    except Exception:  # noqa: BLE001
                        pass

            part.UpdateObject(sketch)
            status = int(cst_obj.Status)
            after_snap = _snapshot_sketch_curves(app, live_curves)
            disp_mm = _max_disp_mm(before_snap, after_snap)
            if status != 0 or disp_mm > MAX_REBUILD_DISP_MM:
                bad_name = str(cst_obj.Name)
                csts.Remove(bad_name)
                _restore_curve_coords(before_snap)
                try:
                    part.UpdateObject(sketch)
                except Exception:  # noqa: BLE001
                    pass
                if kind == "constraint":
                    c_rolled += 1
                else:
                    d_rolled += 1
                warnings.append({
                    "code": "SKETCH_INTENT_ROLLED_BACK",
                    "node_id": sketch_id,
                    "message": (
                        f"Rolled back single {kind} '{item.get('type')}' "
                        f"(status={status}, max_disp_mm={disp_mm:.6f} > {MAX_REBUILD_DISP_MM})."
                    ),
                })
                continue

            if kind == "constraint":
                c_retained += 1
            else:
                d_retained += 1
        except Exception as exc:  # noqa: BLE001
            if cst_obj is not None:
                try:
                    csts.Remove(str(cst_obj.Name))
                except Exception:  # noqa: BLE001
                    pass
            _restore_curve_coords(before_snap)
            try:
                part.UpdateObject(sketch)
            except Exception:  # noqa: BLE001
                pass
            if kind == "constraint":
                c_rolled += 1
            else:
                d_rolled += 1
            warnings.append({
                "code": "SKETCH_INTENT_ROLLED_BACK",
                "node_id": sketch_id,
                "message": f"Rolled back single {kind} '{item.get('type')}' on COM error: {exc}",
            })

    fully_defined = (c_rolled == 0 and d_rolled == 0 and bool(summary.get("source_is_fully_defined", False)))
    metrics = {
        "sketches_total": 1,
        "fully_defined_sketches": 1 if fully_defined else 0,
        "constraints_source": int(summary.get("source_constraint_count") or len(constraints_spec)),
        "constraints_exported": len(constraints_spec),
        "constraints_retained": c_retained,
        "constraints_rolled_back": c_rolled,
        "dimensions_source": int(summary.get("source_dimension_count") or len(dimensions_spec)),
        "dimensions_exported": len(dimensions_spec),
        "dimensions_retained": d_retained,
        "dimensions_rolled_back": d_rolled,
        "dropped_external_relations": int(summary.get("dropped_external_relations") or 0),
    }
    return {
        "design_intent_metrics": metrics,
        "warnings": warnings,
    }


def extract_sketch_intent_from_catia(
    app: Any,
    sketch: Any,
    entities: list[dict[str, Any]],
    entity_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """Reverse-extract CATIA ``sketch.Constraints`` into Phase 8 Layer 1 fields."""
    csts = getattr(sketch, "Constraints", None)
    if csts is None or int(csts.Count) == 0 or not entity_records:
        return {}

    # Assign stable eids to exported profile entities
    profile_by_eid: dict[str, dict[str, Any]] = {}
    name_to_ref: dict[str, dict[str, str]] = {}
    for idx, ent in enumerate(entities):
        eid = f"e{idx + 1}"
        ent["eid"] = eid
        profile_by_eid[eid] = ent

    for rec in entity_records:
        eid = entities[rec["profile_idx"]]["eid"]
        for key, pt_role in (
            ("curve_name", None),
            ("start_name", "start"),
            ("end_name", "end"),
            ("center_name", "center"),
        ):
            nm = rec.get(key)
            if nm:
                name_to_ref[nm] = {"eid": eid} if pt_role is None else {"eid": eid, "point": pt_role}
        for key, pt_role in (
            ("curve_obj", None),
            ("start_obj", "start"),
            ("end_obj", "end"),
            ("center_obj", "center"),
        ):
            obj = rec.get(key)
            if obj is not None:
                try:
                    nm = str(_vb(app, "sxi_type", [obj]) and "")  # no-op guard
                    del nm
                    disp_nm = str(getattr(obj, "Name", "") or "")
                    if disp_nm:
                        name_to_ref.setdefault(disp_nm, {"eid": eid} if pt_role is None else {"eid": eid, "point": pt_role})
                except Exception:  # noqa: BLE001
                    pass

    abs_origin_names: set[str] = set()
    abs_h_names: set[str] = set()
    abs_v_names: set[str] = set()
    try:
        ax = sketch.AbsoluteAxis
        for attr, bucket in (
            ("Origin", abs_origin_names),
            ("HorizontalReference", abs_h_names),
            ("VerticalReference", abs_v_names),
        ):
            ao = getattr(ax, attr, None)
            if ao is not None:
                n1 = str(getattr(ao, "Name", "") or "")
                n2 = str(getattr(ao, "DisplayName", "") or "")
                if n1:
                    bucket.add(n1)
                if n2:
                    bucket.add(n2)
    except Exception:  # noqa: BLE001
        pass

    constraints_out: list[dict[str, Any]] = []
    dimensions_out: list[dict[str, Any]] = []
    src_c = 0
    src_d = 0
    dropped_ext = 0
    dropped_unsup = 0
    dropped_dc = 0
    dropped_dd = 0
    all_ok = True

    def _map_name(el_name: str, disp_name: str = "") -> dict[str, str] | None:
        for cand in (el_name, disp_name):
            if not cand:
                continue
            if cand in abs_origin_names:
                return {"eid": "@origin", "point": "center"}
            hit = name_to_ref.get(cand)
            if hit is not None:
                return hit
        return None

    for i in range(1, int(csts.Count) + 1):
        cst = csts.Item(i)
        try:
            tcode = int(cst.Type)
        except Exception:  # noqa: BLE001
            continue
        try:
            if int(cst.Status) != 0:
                all_ok = False
        except Exception:  # noqa: BLE001
            all_ok = False
        try:
            driving = int(cst.Mode) == 0
        except Exception:  # noqa: BLE001
            driving = True

        el_pairs = [
            (str(_vb(app, "sxi_el", [cst, k]) or ""), str(_vb(app, "sxi_el_disp", [cst, k]) or ""))
            for k in (1, 2, 3)
        ]
        el_pairs = [(n, d) for n, d in el_pairs if n or d]
        el_names = [n or d for n, d in el_pairs]

        # Dimensional constraints
        if tcode in (CST_DISTANCE, CST_LENGTH, CST_ANGLE, CST_RADIUS):
            src_d += 1
            try:
                raw_val = float(cst.Dimension.Value)
            except Exception:  # noqa: BLE001
                dropped_dd += 1
                continue
            refs: list[dict[str, str]] = []
            unmapped = False
            for en, ed in el_pairs:
                r = _map_name(en, ed)
                if r is None:
                    unmapped = True
                    break
                refs.append(r)
            if unmapped or not refs:
                dropped_ext += 1
                dropped_unsup += 1
                continue
            if tcode == CST_LENGTH:
                dim_item: dict[str, Any] = {
                    "type": "length",
                    "value": round(raw_val * 1e-3, 9),
                    "unit": "m",
                    "driving": driving,
                    "refs": refs[:1],
                }
            elif tcode == CST_RADIUS:
                dim_item = {
                    "type": "radius",
                    "value": round(raw_val * 1e-3, 9),
                    "unit": "m",
                    "driving": driving,
                    "refs": refs[:1],
                }
            elif tcode == CST_DISTANCE:
                dim_item = {
                    "type": "distance",
                    "value": round(raw_val * 1e-3, 9),
                    "unit": "m",
                    "driving": driving,
                    "refs": refs[:2],
                }
            else:
                dim_item = {
                    "type": "angle",
                    "value": round(math.radians(raw_val), 9),
                    "unit": "rad",
                    "driving": driving,
                    "refs": refs[:2],
                }
            dim_name = str(getattr(cst, "Name", "") or "").strip()
            if dim_name:
                dim_item["name"] = dim_name
            if check_intent_drift_dimension(dim_item, profile_by_eid):
                dimensions_out.append(dim_item)
            else:
                dropped_dd += 1
            continue

        # Geometric constraints
        src_c += 1
        if tcode == CST_PARALLEL and len(el_pairs) == 2 and (el_pairs[1][0] in abs_h_names or el_pairs[1][1] in abs_h_names or el_pairs[1][0] in abs_v_names or el_pairs[1][1] in abs_v_names):
            r1 = _map_name(el_pairs[0][0], el_pairs[0][1])
            if r1 is None:
                dropped_ext += 1
                dropped_unsup += 1
                continue
            is_h = (el_pairs[1][0] in abs_h_names or el_pairs[1][1] in abs_h_names)
            ctype = "horizontal" if is_h else "vertical"
            cst_item = {"type": ctype, "refs": [r1]}
        elif tcode == CST_FIX and len(el_pairs) >= 1:
            r1 = _map_name(el_pairs[0][0], el_pairs[0][1])
            if r1 is None:
                dropped_ext += 1
                dropped_unsup += 1
                continue
            # Rule 2: only real source catCstTypeReference (0) is exported as fix.
            cst_item = {"type": "fix", "refs": [r1]}
        elif tcode in (CST_COINCIDENT, CST_CONCENTRIC, CST_TANGENT, CST_PARALLEL, CST_PERPENDICULAR) and len(el_pairs) >= 2:
            r1 = _map_name(el_pairs[0][0], el_pairs[0][1])
            r2 = _map_name(el_pairs[1][0], el_pairs[1][1])
            if r1 is None or r2 is None:
                dropped_ext += 1
                dropped_unsup += 1
                continue
            cmap = {
                CST_COINCIDENT: "coincident",
                CST_CONCENTRIC: "concentric",
                CST_TANGENT: "tangent",
                CST_PARALLEL: "parallel",
                CST_PERPENDICULAR: "perpendicular",
            }
            cst_item = {"type": cmap[tcode], "refs": [r1, r2]}
        elif tcode == CST_SYMMETRIC and len(el_pairs) >= 3:
            rs = [_map_name(en, ed) for en, ed in el_pairs[:3]]
            if any(r is None for r in rs):
                dropped_ext += 1
                dropped_unsup += 1
                continue
            cst_item = {"type": "symmetric", "refs": rs}
        else:
            dropped_ext += 1
            dropped_unsup += 1
            continue

        if check_intent_drift_constraint(cst_item, profile_by_eid):
            constraints_out.append(cst_item)
        else:
            dropped_dc += 1

    return {
        "sketch_mode": "hybrid",
        "constraints": constraints_out,
        "dimensions": dimensions_out,
        "intent_summary": build_intent_summary(
            source_is_fully_defined=all_ok and dropped_ext == 0,
            source_constraint_count=src_c,
            source_dimension_count=src_d,
            exported_constraint_count=len(constraints_out),
            exported_dimension_count=len(dimensions_out),
            dropped_external_relations=dropped_ext,
            dropped_unsupported_anchors=dropped_unsup,
            dropped_drift_constraints=dropped_dc,
            dropped_drift_dimensions=dropped_dd,
        ),
    }
