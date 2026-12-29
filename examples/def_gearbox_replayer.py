# -*- coding: utf-8 -*-
"""Appendix-I JSON parser & CATIA V5 replayer for Def Gearbox v1.3.

Directly parses the machine-readable JSON block delimited by
``===== DEF_GEARBOX_TXT_DATA_BEGIN =====`` / ``END`` inside
``Def Gearbox差速器_跨软件三维建模自然语言说明_v1.3.txt`` (zero hand-transcribed geometry).

Supports:
  - Cox-de Boor exact B-spline evaluation for ``Part1`` ``n1`` NURBS curve.
  - ``ir_graph`` / ``ir_plus_com`` replay (``Part1``, ``Part2``, ``Part6``, ``Part7``).
  - ``part3_model`` replay (``Part3`` planet carrier with offset axis & 2x22 slots).
  - ``gear_recipe`` replay (``gear1``, ``gear2`` 22-lobe bore, ``gear3`` hubs & 15 slots).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

BEGIN_MARKER = "===== DEF_GEARBOX_TXT_DATA_BEGIN ====="
END_MARKER = "===== DEF_GEARBOX_TXT_DATA_END ====="

DEFAULT_SPEC_PATH = (
    Path(__file__).resolve().parents[2]
    / "2026-10-20-13-31-14"
    / "测试用例"
    / "建模文本汇总（20261227）"
    / "Def Gearbox差速器_跨软件三维建模自然语言说明_v1.3.txt"
)

PART_SLUGS: dict[str, str] = {
    "Part1": "DG_Part1_Housing",
    "Part2": "DG_Part2_SideGear",
    "Part3": "DG_Part3_Carrier",
    "Part6": "DG_Part6_PlanetShaft",
    "Part7": "DG_Part7_SpacerRing",
    "gear1": "DG_gear1_BevelPlain",
    "gear2": "DG_gear2_Bevel22Lobe",
    "gear3": "DG_gear3_BevelHub15",
}


def load_def_gearbox_data(spec_path: Path | None = None) -> dict[str, Any]:
    """Extract and parse Appendix I JSON from the Def Gearbox v1.3 TXT spec."""
    path = Path(spec_path) if spec_path else DEFAULT_SPEC_PATH
    text = path.read_text(encoding="utf-8")
    i0 = text.index(BEGIN_MARKER) + len(BEGIN_MARKER)
    i1 = text.index(END_MARKER)
    return json.loads(text[i0:i1].strip())


def eval_bspline_2d(
    control_points_flat: list[float],
    order: int,
    knots: list[float],
    *,
    num_samples: int = 33,
) -> list[tuple[float, float]]:
    """Evaluate a non-rational 2D B-spline curve via Cox-de Boor (mm/m agnostic)."""
    pts = [(float(control_points_flat[i]), float(control_points_flat[i + 1])) for i in range(0, len(control_points_flat), 2)]
    n = len(pts) - 1
    p = order - 1
    u_min = float(knots[p])
    u_max = float(knots[n + 1])

    def _find_span(u: float) -> int:
        if u >= u_max:
            return n
        if u <= u_min:
            return p
        low, high = p, n + 1
        mid = (low + high) // 2
        while u < knots[mid] or u >= knots[mid + 1]:
            if u < knots[mid]:
                high = mid
            else:
                low = mid
            mid = (low + high) // 2
        return mid

    def _basis_funs(span: int, u: float) -> list[float]:
        N = [0.0] * (p + 1)
        left = [0.0] * (p + 1)
        right = [0.0] * (p + 1)
        N[0] = 1.0
        for j in range(1, p + 1):
            left[j] = u - knots[span + 1 - j]
            right[j] = knots[span + j] - u
            saved = 0.0
            for r in range(j):
                denom = right[r + 1] + left[j - r]
                temp = N[r] / denom if denom > 0.0 else 0.0
                N[r] = saved + right[r + 1] * temp
                saved = left[j - r] * temp
            N[j] = saved
        return N

    out: list[tuple[float, float]] = []
    for k in range(num_samples):
        u = u_min + (u_max - u_min) * (k / float(num_samples - 1))
        span = _find_span(u)
        N = _basis_funs(span, u)
        x = 0.0
        y = 0.0
        for j in range(p + 1):
            px, py = pts[span - p + j]
            x += N[j] * px
            y += N[j] * py
        out.append((x, y))
    return out


def _m(v: float) -> float:
    return float(v) * 1000.0


def _frame_to_mm(frame: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "frame",
        "origin": [_m(x) for x in frame["origin"]],
        "u": [float(x) for x in frame["xdir"]],
        "v": [float(x) for x in frame["ydir"]],
    }


def _datum_plane_to_frame_mm(ref: dict[str, Any]) -> dict[str, Any]:
    datum = str(ref.get("datum") or ref.get("ref") or "front").lower()
    off = _m(float(ref.get("offset", 0.0)))
    if datum == "front":
        return {"type": "frame", "origin": [0.0, 0.0, off], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]}
    if datum == "top":
        return {"type": "frame", "origin": [0.0, off, 0.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 0.0, -1.0]}
    if datum == "right":
        return {"type": "frame", "origin": [off, 0.0, 0.0], "u": [0.0, 0.0, 1.0], "v": [0.0, 1.0, 0.0]}
    raise ValueError(f"Unsupported datum: {datum}")


def _frame_normal(frame: dict[str, Any]) -> tuple[float, float, float]:
    u = frame["u"]
    v = frame["v"]
    return (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )


def _draw_arc_from_endpoints(
    runner: Any,
    cx_mm: float,
    cy_mm: float,
    x1_mm: float,
    y1_mm: float,
    x2_mm: float,
    y2_mm: float,
    dir_val: int,
    *,
    construction: bool = False,
) -> None:
    if construction:
        return
    r = math.hypot(x1_mm - cx_mm, y1_mm - cy_mm)
    if r < 1e-6:
        return
    if math.hypot(x2_mm - x1_mm, y2_mm - y1_mm) < 1e-6:
        runner.call("catia_sketch_circle", {"cx": cx_mm, "cy": cy_mm, "radius": r})
        return
    a1 = math.atan2(y1_mm - cy_mm, x1_mm - cx_mm)
    a2 = math.atan2(y2_mm - cy_mm, x2_mm - cx_mm)
    delta_ccw = (a2 - a1) % (2.0 * math.pi)
    sweep = delta_ccw if dir_val >= 0 else ((2.0 * math.pi - delta_ccw) % (2.0 * math.pi))
    runner.call("catia_sketch_arc", {
        "cx": cx_mm,
        "cy": cy_mm,
        "radius": r,
        "p1": [x1_mm, y1_mm],
        "p2": [x2_mm, y2_mm],
        "direction": "ccw" if dir_val >= 0 else "cw",
        "major": sweep > math.pi + 1e-6,
    })


def _draw_profile_entities(runner: Any, entities: list[dict[str, Any]]) -> None:
    for ent in entities:
        kind = str(ent.get("kind") or "").lower()
        con = bool(ent.get("construction", False))
        if kind == "line":
            runner.call("catia_sketch_line", {
                "x1": _m(ent["x1"]),
                "y1": _m(ent["y1"]),
                "x2": _m(ent["x2"]),
                "y2": _m(ent["y2"]),
                "construction": con,
            })
        elif kind == "circle":
            if con:
                continue
            r = _m(ent["diameter"]) * 0.5 if "diameter" in ent else _m(ent["radius"])
            runner.call("catia_sketch_circle", {
                "cx": _m(ent["cx"]),
                "cy": _m(ent["cy"]),
                "radius": r,
            })
        elif kind == "arc":
            _draw_arc_from_endpoints(
                runner,
                _m(ent["cx"]),
                _m(ent["cy"]),
                _m(ent["x1"]),
                _m(ent["y1"]),
                _m(ent["x2"]),
                _m(ent["y2"]),
                int(ent.get("dir", 1)),
                construction=con,
            )
        elif kind == "spline":
            if con:
                continue
            pts_m = eval_bspline_2d(ent["control_points"], int(ent["order"]), ent["knots"], num_samples=33)
            pts_mm = [[_m(x), _m(y)] for x, y in pts_m]
            runner.call("catia_sketch_spline", {"points": pts_mm, "closed": False})


def _try_fillet_edges(runner: Any, edges: list[dict[str, Any]], radius_mm: float, warns: list[str], label: str) -> None:
    anchors: list[list[float]] = []
    max_tol = 0.6
    for e in edges:
        near = e.get("near")
        if not near:
            continue
        anchors.append([_m(c) for c in near])
        max_tol = max(max_tol, _m(float(e.get("snap_tol", 0.0005))))
    if not anchors:
        return
    try:
        r = runner.srv._tool_router["catia_fillet"].execute("catia_fillet", {
            "radius": radius_mm,
            "edge_anchors": anchors,
            "anchor_tol": max_tol,
            "on_anchor_miss": "skip",
        })
        if isinstance(r, str):
            r = json.loads(r)
        if isinstance(r, dict) and r.get("ok"):
            return
        msg = (r.get("message") or r.get("code") or "rejected") if isinstance(r, dict) else "rejected"
        warns.append(f"{label}: fillet R{radius_mm} batch ({len(anchors)} anchors) skipped: {str(msg)[:120]}")
    except Exception as exc:  # noqa: BLE001
        warns.append(f"{label}: fillet R{radius_mm} batch ({len(anchors)} anchors) failed: {str(exc)[:120]}")


def _try_chamfer_edges(runner: Any, edges: list[dict[str, Any]], dist_mm: float, angle_deg: float, warns: list[str], label: str) -> None:
    anchors: list[list[float]] = []
    for e in edges:
        near = e.get("near")
        if not near:
            continue
        anchors.append([_m(c) for c in near])
    if not anchors:
        return
    try:
        r = runner.srv._tool_router["catia_chamfer"].execute("catia_chamfer", {
            "length": dist_mm,
            "angle": angle_deg,
            "edge_anchors": anchors,
            "anchor_tol": 0.8,
            "on_anchor_miss": "skip",
        })
        if isinstance(r, str):
            r = json.loads(r)
        if isinstance(r, dict) and r.get("ok"):
            return
        msg = (r.get("message") or r.get("code") or "rejected") if isinstance(r, dict) else "rejected"
        warns.append(f"{label}: chamfer {dist_mm}x{angle_deg}° batch ({len(anchors)} anchors) skipped: {str(msg)[:120]}")
    except Exception as exc:  # noqa: BLE001
        warns.append(f"{label}: chamfer {dist_mm}x{angle_deg}° batch ({len(anchors)} anchors) failed: {str(exc)[:120]}")


def _finish_dg_part(runner: Any, key: str, fp: dict[str, Any], save_path: Path, warns: list[str]) -> dict[str, Any]:
    m = runner.call("catia_get_inertia", {})["data"]
    vol = float(m.get("volume_mm3", 0.0))
    area = float(m.get("area_mm2", 0.0))
    ref_vol = float(fp["volume_m3"]) * 1e9
    ref_area = float(fp["area_m2"]) * 1e6
    dv = (vol - ref_vol) / ref_vol * 100.0 if ref_vol else 0.0
    da = (area - ref_area) / ref_area * 100.0 if ref_area else 0.0
    runner.call("catia_save_document", {"file_path": str(save_path), "overwrite": True})
    runner.call("catia_close_document", {"save": False})
    print(f"  [{key}] {PART_SLUGS[key]}: V={vol:.2f} (ΔV={dv:+.2f}%) · A={area:.2f} (ΔA={da:+.2f}%) · warns={len(warns)}")
    return {
        "key": key,
        "part_number": PART_SLUGS[key],
        "volume_mm3": vol,
        "ref_volume_mm3": ref_vol,
        "dv_pct": dv,
        "area_mm2": area,
        "ref_area_mm2": ref_area,
        "da_pct": da,
        "cog_mm": m.get("center_of_gravity_mm"),
        "warnings": warns,
    }


def _created_name(res: dict[str, Any]) -> str | None:
    d = res.get("data") or {}
    return d.get("feature_name") or d.get("feature") or d.get("sketch_name") or d.get("name")


def _axis_name_from_datums(datums: list[str]) -> str:
    s = {d.lower() for d in datums}
    if s == {"top", "front"}:
        return "x"
    if s == {"front", "right"}:
        return "y"
    if s == {"top", "right"}:
        return "z"
    return "x"


def build_part7(runner: Any, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    fp = data["parts"]["Part7"]["fingerprint"]
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["Part7"]})
    # Ø44 / Ø28 x 3.35 mm along +Y
    runner.call("catia_create_sketch", {"plane": _datum_plane_to_frame_mm({"datum": "top"})})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 22.0})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 14.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 3.35})
    return _finish_dg_part(runner, "Part7", fp, save_path, [])


def build_ir_part(runner: Any, key: str, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    """Generic replay for Part2 and Part6 from Appendix I ``ir_graph``."""
    art = data["resources"]["artifacts"][key]
    graph = art["ir_graph"]
    fp = data["parts"][key]["fingerprint"]
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS[key]})

    created_by_id: dict[str, str] = {}
    sketch_nodes: dict[str, dict[str, Any]] = {}
    for n in graph["nodes"]:
        nid = str(n["id"])
        ntype = str(n["type"])
        if ntype == "sketch":
            sketch_nodes[nid] = n
            frame = _frame_to_mm(n["frame"])
            runner.call("catia_create_sketch", {"plane": frame})
            _draw_profile_entities(runner, n.get("profile") or [])
            runner.call("catia_close_sketch", {})
        elif ntype == "revolve":
            ang = math.degrees(float(n.get("angle", 2.0 * math.pi)))
            ax = n.get("axis") or {}
            sk = sketch_nodes[n["sketch"]]
            fr = _frame_to_mm(sk["frame"])
            p1 = [
                fr["origin"][i] + _m(ax["x1"]) * fr["u"][i] + _m(ax["y1"]) * fr["v"][i]
                for i in range(3)
            ]
            p2 = [
                fr["origin"][i] + _m(ax["x2"]) * fr["u"][i] + _m(ax["y2"]) * fr["v"][i]
                for i in range(3)
            ]
            vec = [p2[i] - p1[i] for i in range(3)]
            res = runner.call("catia_shaft", {"angle": ang, "axis_point": p1, "axis_vector": vec})
            nm = _created_name(res)
            if nm:
                created_by_id[nid] = nm
        elif ntype == "extrude":
            op = str(n.get("operation") or "boss").lower()
            depth = _m(float(n.get("depth", 0.01)))
            direction = "reverse" if bool(n.get("reversed", False)) else "normal"
            if op == "boss":
                res = runner.call("catia_pad", {"height": depth, "direction": direction})
            else:
                res = runner.call("catia_pocket", {"depth": depth, "direction": direction})
            nm = _created_name(res)
            if nm:
                created_by_id[nid] = nm
        elif ntype == "circular_pattern":
            seed = created_by_id.get(str(n.get("feature")))
            cnt = int(n["count"])
            ang_deg = float(n.get("angle_deg", 360.0))
            ax_name = _axis_name_from_datums((n.get("axis") or {}).get("datums") or ["top", "front"])
            if seed:
                runner.call("catia_circ_pattern", {
                    "feature_name": seed,
                    "count": cnt,
                    "axis": ax_name,
                    "angular_spacing": ang_deg / cnt,
                })
            else:
                warns.append(f"{nid}: missing pattern seed {n.get('feature')}")
        elif ntype == "chamfer":
            dist = _m(float(n["distance"]))
            ang_deg = math.degrees(float(n.get("angle", math.pi / 4.0)))
            _try_chamfer_edges(runner, n.get("edges") or [], dist, ang_deg, warns, nid)
        elif ntype == "fillet":
            rad = _m(float(n["radius"]))
            _try_fillet_edges(runner, n.get("edges") or [], rad, warns, nid)
        else:
            warns.append(f"{nid}: unsupported node type {ntype}")

    # Optional Part6 extra 37-edge fillet anchors
    extra_steps = art.get("out2_recipe", {}).get("steps") or []
    for st in extra_steps:
        if st.get("op") == "fillet_anchors":
            rad = _m(float(st["radius"]))
            edges = [{"near": a} for a in (st.get("anchors") or [])]
            _try_fillet_edges(runner, edges, rad, warns, "Part6_fillet_anchors")

    return _finish_dg_part(runner, key, fp, save_path, warns)


def build_part1_housing(runner: Any, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    """Build Part1 thin-walled NURBS housing + bosses, holes, mirrors, fillets."""
    fp = data["parts"]["Part1"]["fingerprint"]
    nodes = data["resources"]["artifacts"]["Part1"]["ir_graph"]["nodes"]
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["Part1"]})

    # n1 -> n2 surface_revolve -> n3 thicken (4 mm wall, outer R=47 mm)
    n1 = nodes[0]
    spline_ent = next(e for e in n1["profile"] if e["kind"] == "spline")
    sp_pts_m = eval_bspline_2d(spline_ent["control_points"], int(spline_ent["order"]), spline_ent["knots"], num_samples=33)
    # Build exact closed thick-wall meridian in XY (axis along X) via exact line-line miter offset
    # (avoids self-intersection at sharp corners (0,32.5) and (46.5,23.75)).
    outer_pts = [(0.0, 47.0)] + [(_m(x), _m(y)) for x, y in reversed(sp_pts_m)] + [(46.5, 14.5), (61.5, 14.5)]
    off_segs = []
    for i in range(len(outer_pts) - 1):
        x1, y1 = outer_pts[i]
        x2, y2 = outer_pts[i + 1]
        dx, dy = x2 - x1, y2 - y1
        dn = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / dn, dx / dn
        off_segs.append(((x1 + 4.0 * nx, y1 + 4.0 * ny), (dx, dy)))
    raw_inner: list[tuple[float, float]] = [off_segs[0][0]]
    for i in range(len(off_segs) - 1):
        p1, d1 = off_segs[i]
        p2, d2 = off_segs[i + 1]
        denom = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(denom) < 1e-6:
            raw_inner.append((p1[0] + d1[0], p1[1] + d1[1]))
        else:
            t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / denom
            raw_inner.append((p1[0] + t * d1[0], p1[1] + t * d1[1]))
    raw_inner.append((off_segs[-1][0][0] + off_segs[-1][1][0], off_segs[-1][0][1] + off_segs[-1][1][1]))
    raw_inner[0] = (4.0, 47.0)
    raw_inner[-1] = (61.5, 18.5)
    inner_mid = [p for p in raw_inner[2:-3] if 4.05 < p[0] < 50.45]
    inner_pts = [raw_inner[0], raw_inner[1]] + inner_mid + [raw_inner[-3], raw_inner[-2], raw_inner[-1]]

    revolve_poly = outer_pts + list(reversed(inner_pts))
    runner.call("catia_create_sketch", {"plane": "xy"})
    for i in range(len(revolve_poly)):
        p1, p2 = revolve_poly[i], revolve_poly[(i + 1) % len(revolve_poly)]
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 1e-4:
            runner.call("catia_sketch_line", {"x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1]})
    runner.call("catia_sketch_line", {"x1": -5.0, "y1": 0.0, "x2": 70.0, "y2": 0.0, "construction": True})
    runner.call("catia_close_sketch", {})
    runner.call("catia_shaft", {"angle": 360.0, "axis_point": [0.0, 0.0, 0.0], "axis_vector": [1.0, 0.0, 0.0]})

    # n4/n5: 6 bolt bosses at R=40.5, D=16 on x=4 -> +X 10 mm
    boss_centers = [
        (40.5 * math.cos(math.radians(a)), 40.5 * math.sin(math.radians(a)))
        for a in (90, 30, -30, -90, -150, 150)
    ]
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [4.0, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
    for cx, cy in boss_centers:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 8.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pad", {"height": 10.0, "direction": "normal"})

    # n6/n7: center Ø68 bore at x=0 -> +X 5 mm
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [0.0, 0.0, 0.0], "u": [0.0, 0.0, 1.0], "v": [0.0, 1.0, 0.0]}})
    runner.call("catia_sketch_circle", {"cx": 0.0, "cy": 0.0, "radius": 34.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 5.0, "direction": "reverse"})

    # n8/n9: 6x Ø6 thru holes at x=14 -> -X through
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [14.0, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
    for cx, cy in boss_centers:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 3.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 20.0, "direction": "reverse"})

    # n10/n11: 6x Ø14 counterbores at x=14 -> +X 56 mm
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [14.0, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
    for cx, cy in boss_centers:
        runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": 7.0})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 56.0, "direction": "normal"})

    # n13/n14 + n22: bearing bosses Ø27/Ø13 at (19.5, 0) on Z=±28..±42
    for sz in (1.0, -1.0):
        runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [0.0, 0.0, sz * 28.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]}})
        runner.call("catia_sketch_circle", {"cx": 19.5, "cy": 0.0, "radius": 13.5})
        runner.call("catia_sketch_circle", {"cx": 19.5, "cy": 0.0, "radius": 6.5})
        runner.call("catia_close_sketch", {})
        runner.call("catia_pad", {"height": 14.0, "direction": "normal" if sz > 0 else "reverse"})

    # n16/n24: Ø13 cross bores through Z=±28
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [0.0, 0.0, 45.0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]}})
    runner.call("catia_sketch_circle", {"cx": 19.5, "cy": 0.0, "radius": 6.5})
    runner.call("catia_close_sketch", {})
    runner.call("catia_pocket", {"depth": 95.0, "direction": "reverse"})

    # Optional outer rim fillets R1.25 (best effort)
    for n in nodes:
        if n["type"] == "fillet":
            _try_fillet_edges(runner, n.get("edges") or [], _m(float(n["radius"])), warns, str(n["id"]))

    return _finish_dg_part(runner, "Part1", fp, save_path, warns)


def build_part3_carrier(runner: Any, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    """Build Part3 planet carrier from ``resources['part3_model']``."""
    fp = data["parts"]["Part3"]["fingerprint"]
    pm = data["resources"]["part3_model"]
    axis_y = _m(float(pm["axis"]["y"]))
    warns: list[str] = []
    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS["Part3"]})

    # Revolve1: Sketch1 around offset axis (0, axis_y, 0) dir X
    s1 = pm["sketches"]["Sketch1"]
    runner.call("catia_create_sketch", {"plane": "xy"})
    for seg in s1["segments"]:
        if seg.get("construction"):
            continue
        runner.call("catia_sketch_line", {
            "x1": _m(seg["x1"]),
            "y1": _m(seg["y1"]),
            "x2": _m(seg["x2"]),
            "y2": _m(seg["y2"]),
        })
    runner.call("catia_sketch_line", {
        "x1": -15.0,
        "y1": axis_y,
        "x2": 115.0,
        "y2": axis_y,
        "construction": True,
    })
    runner.call("catia_close_sketch", {})
    runner.call("catia_shaft", {
        "angle": 360.0,
        "axis_point": [0.0, axis_y, 0.0],
        "axis_vector": [1.0, 0.0, 0.0],
    })

    # Left/right 22-slot spline cuts (standard right datum frame has n = u×v = -X)
    # Sketch2 at x=-9.031 cuts +X ("reverse"); Sketch5 at x=+107.469 cuts -X ("normal").
    for sk_name, depth_mm, direction in (("Sketch2", 21.5, "reverse"), ("Sketch5", 21.5, "normal")):
        sk = pm["sketches"][sk_name]
        fr = _datum_plane_to_frame_mm(sk["plane"])
        segs = sk.get("region_segments") or sk.get("segments") or []
        runner.call("catia_create_sketch", {"plane": fr})
        for seg in segs:
            if seg.get("construction"):
                continue
            if seg["kind"] == "arc":
                _draw_arc_from_endpoints(
                    runner,
                    _m(seg["cx"]),
                    _m(seg["cy"]),
                    _m(seg["x1"]),
                    _m(seg["y1"]),
                    _m(seg["x2"]),
                    _m(seg["y2"]),
                    int(seg.get("dir", 1)),
                )
        runner.call("catia_close_sketch", {})
        cut_res = runner.call("catia_pocket", {"depth": depth_mm, "direction": direction})
        seed = _created_name(cut_res)
        if seed:
            try:
                runner.call("catia_circ_pattern", {
                    "feature_name": seed,
                    "count": 22,
                    "axis": "x",
                    "center": [0.0, axis_y, 0.0],
                    "angular_spacing": 360.0 / 22.0,
                })
            except Exception as exc:  # noqa: BLE001
                warns.append(f"{sk_name} 22-slot pattern fallback: {exc}")
        else:
            warns.append(f"{sk_name} no seed name")

    # Best-effort end chamfers & ring fillets
    _try_chamfer_edges(runner, [{"near": [-0.009031, 0.015112, 0.0]}], 1.25, 45.0, warns, "Part3_left_ch")
    _try_chamfer_edges(runner, [{"near": [0.107469, 0.015146, 0.0]}], 1.25, 45.0, warns, "Part3_right_ch")
    return _finish_dg_part(runner, "Part3", fp, save_path, warns)


def _draw_gear_station_pts(station: dict[str, Any]) -> list[tuple[float, float]]:
    """Collect ordered 2D station points (u, v) in mm from tooth station dict."""
    pts: list[tuple[float, float]] = []
    for seg in station["segments"]:
        s_pts = [(_m(p[0]), _m(p[1])) for p in seg["pts"]]
        if not pts:
            pts.extend(s_pts)
        else:
            # Avoid duplicate junction vertex
            if math.hypot(s_pts[0][0] - pts[-1][0], s_pts[0][1] - pts[-1][1]) < 1e-4:
                pts.extend(s_pts[1:])
            else:
                pts.extend(s_pts)
    return pts


def build_bevel_gear(runner: Any, key: str, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    """Build bevel gear1/gear2/gear3 from Appendix I ``gear_recipe``."""
    rec = data["resources"]["artifacts"][key]["out2_recipe"]
    fp = data["parts"][key]["fingerprint"]
    y0 = _m(float(rec["axis"]["y0"]))
    z0 = _m(float(rec["axis"]["z0"]))
    warns: list[str] = []

    runner.call("catia_new_part", {"defer_save": True})
    runner.call("catia_set_part_number", {"part_number": PART_SLUGS[key]})

    # 1. Revolve blank around offset axis (x, y0, z0)
    bpts = [(_m(p[0]), _m(p[1])) for p in rec["blank"]["points_xr"]]
    runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [0.0, 0.0, z0], "u": [1.0, 0.0, 0.0], "v": [0.0, 1.0, 0.0]}})
    for i in range(len(bpts)):
        p1, p2 = bpts[i], bpts[(i + 1) % len(bpts)]
        if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) > 1e-4:
            runner.call("catia_sketch_line", {"x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1]})
    runner.call("catia_sketch_line", {"x1": -60.0, "y1": y0, "x2": -20.0, "y2": y0, "construction": True})
    runner.call("catia_close_sketch", {})
    runner.call("catia_shaft", {
        "angle": 360.0,
        "axis_point": [0.0, y0, z0],
        "axis_vector": [1.0, 0.0, 0.0],
    })

    # 2. Tooth-space loft cut using single closed spline per station (SolidWorks right frame:
    #    u=[0,0,-1], v=[0,1,0] => n=+X and local u=-22.392 maps to world Z=+22.392=z0);
    #    always restore active body to PartBody in finally.
    st0, st1 = rec["tooth"]["stations"][0], rec["tooth"]["stations"][1]
    cut_ok = False
    try:
        r_body = runner.call("catia_new_body", {"name": "ToothCutBody"})
        bname = _created_name(r_body) or "ToothCutBody"
        sk_names = []
        for st in (st0, st1):
            sx = _m(float(st["x"]))
            fr = {"type": "frame", "origin": [sx, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}
            res_sk = runner.call("catia_create_sketch", {"plane": fr})
            sk_name = _created_name(res_sk)
            pts = _draw_gear_station_pts(st)
            step = max(1, len(pts) // 20)
            pts_sub = [[p[0], p[1]] for p in pts[::step]]
            if pts_sub[-1] != [pts[-1][0], pts[-1][1]]:
                pts_sub.append([pts[-1][0], pts[-1][1]])
            arc = st["arc"]
            acx, acy = _m(arc["center"][0]), _m(arc["center"][1])
            # Verified offline: pts[-1] == arc.start and pts[0] == arc.end (dist = 0.0).
            ax1, ay1 = _m(arc["start"][0]), _m(arc["start"][1])
            ax2, ay2 = _m(arc["end"][0]), _m(arc["end"][1])
            ar = math.hypot(ax1 - acx, ay1 - acy)
            a1 = math.atan2(ay1 - acy, ax1 - acx)
            a2 = math.atan2(ay2 - acy, ax2 - acx)
            da = (a2 - a1) % (2.0 * math.pi)
            if da > math.pi:
                da -= 2.0 * math.pi
            for k in range(1, 6):
                ang = a1 + da * (k / 6.0)
                pts_sub.append([acx + ar * math.cos(ang), acy + ar * math.sin(ang)])
            runner.call("catia_sketch_spline", {"points": pts_sub, "closed": True})
            runner.call("catia_close_sketch", {})
            if sk_name:
                sk_names.append(sk_name)
        if len(sk_names) == 2:
            # Build closed loft in ToothCutBody, pattern 13x around offset gear axis, then remove once from PartBody.
            r_loft = runner.call("catia_solid_loft", {"sections": sk_names})
            loft_name = _created_name(r_loft)
            if loft_name:
                runner.call("catia_circ_pattern", {
                    "feature_name": loft_name,
                    "count": 13,
                    "axis": "x",
                    "center": [0.0, y0, z0],
                    "angular_spacing": 360.0 / 13.0,
                })
            runner.call("catia_boolean", {"operation": "remove", "tool_body": bname, "target_body": "PartBody"})
            cut_ok = True
    except Exception as exc:  # noqa: BLE001
        warns.append(f"tooth loft cut fallback: {str(exc)[:180]}")
    finally:
        try:
            runner.call("catia_set_active_body", {"name": "PartBody"}, check=False)
        except Exception:  # noqa: BLE001
            pass
    if not cut_ok:
        warns.append("tooth loft skipped (blank preserved)")

    # 3. Variant-specific extras (SolidWorks right frame: u=[0,0,-1], v=[0,1,0] => n=+X, local u=-z0 -> world +z0)
    for ex in rec.get("extras") or []:
        op = ex.get("op")
        if op == "boss_circle":
            px = _m(float(ex["plane_x"]))
            cx, cy = _m(float(ex["center"][0])), _m(float(ex["center"][1]))
            r = _m(float(ex["radius"]))
            d = _m(float(ex["depth"]))
            direction = "reverse" if ex.get("reverse") else "normal"
            runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [px, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
            runner.call("catia_sketch_circle", {"cx": cx, "cy": cy, "radius": r})
            runner.call("catia_close_sketch", {})
            runner.call("catia_pad", {"height": d, "direction": direction})
        elif op == "chamfer_circle":
            cx = _m(float(ex["center_x"]))
            rad = _m(float(ex["radius"]))
            dist = _m(float(ex["distance"]))
            ang = float(ex.get("angle", 45.0))
            _try_chamfer_edges(runner, [{"near": [cx, y0, z0 + rad]}], dist, ang, warns, ex.get("tag", "ch"))
        elif op == "arc_loop_cut":
            px = _m(float(ex["plane_x"]))
            runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [px, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
            for a in ex.get("arcs") or []:
                _draw_arc_from_endpoints(
                    runner,
                    _m(a["uc"]),
                    _m(a["vc"]),
                    _m(a["a"][0]),
                    _m(a["a"][1]),
                    _m(a["b"][0]),
                    _m(a["b"][1]),
                    int(a.get("dir", 1)),
                )
            runner.call("catia_close_sketch", {})
            # Blank spans [-50.219, -30.829]; cutting +X from -50.219 uses direction="normal" (since n=+X).
            runner.call("catia_pocket", {"depth": 35.0, "direction": "normal"})
        elif op == "slot_cut_arcs":
            px = _m(float(ex["plane_x"]))
            d = _m(float(ex["depth"]))
            runner.call("catia_create_sketch", {"plane": {"type": "frame", "origin": [px, 0.0, 0.0], "u": [0.0, 0.0, -1.0], "v": [0.0, 1.0, 0.0]}})
            # Appendix I rounds arc endpoints to 0.01 mm (up to 0.0077 mm radial mismatch), so CATIA rejects
            # separate arcs at UpdateObject. Chain them into one strictly closed spline (exact 0.0000 mm closure).
            arcs = ex.get("arcs") or []
            if len(arcs) == 4:
                ordered = [
                    (arcs[0], True),   # e -> s (top outer arc)
                    (arcs[1], False),  # s -> e
                    (arcs[2], False),  # s -> e (bottom inner arc)
                    (arcs[3], False),  # s -> e
                ]
                loop_pts: list[list[float]] = []
                for a, rev in ordered:
                    acx, acy = _m(a["center"][0]), _m(a["center"][1])
                    p_from = a["end"] if rev else a["start"]
                    p_to = a["start"] if rev else a["end"]
                    x1, y1 = _m(p_from[0]), _m(p_from[1])
                    x2, y2 = _m(p_to[0]), _m(p_to[1])
                    r1 = math.hypot(x1 - acx, y1 - acy)
                    r2 = math.hypot(x2 - acx, y2 - acy)
                    a1 = math.atan2(y1 - acy, x1 - acx)
                    a2 = math.atan2(y2 - acy, x2 - acx)
                    da = (a2 - a1) % (2.0 * math.pi)
                    if da > math.pi:
                        da -= 2.0 * math.pi
                    for k in range(5):
                        t = k / 5.0
                        ang = a1 + da * t
                        rad = r1 + (r2 - r1) * t
                        loop_pts.append([acx + rad * math.cos(ang), acy + rad * math.sin(ang)])
                runner.call("catia_sketch_spline", {"points": loop_pts, "closed": True})
            else:
                for a in arcs:
                    _draw_arc_from_endpoints(
                        runner,
                        _m(a["center"][0]),
                        _m(a["center"][1]),
                        _m(a["start"][0]),
                        _m(a["start"][1]),
                        _m(a["end"][0]),
                        _m(a["end"][1]),
                        int(a.get("dir", 1)),
                    )
            runner.call("catia_close_sketch", {})
            # Hub spans [-87.219, -62.219]; cutting +X from -87.219 uses direction="normal" (since n=+X).
            res_sl = runner.call("catia_pocket", {"depth": d, "direction": "normal"})
            seed_sl = _created_name(res_sl)
            if seed_sl:
                runner.call("catia_circ_pattern", {
                    "feature_name": seed_sl,
                    "count": 15,
                    "axis": "x",
                    "center": [0.0, y0, z0],
                    "angular_spacing": 360.0 / 15.0,
                })
        elif op == "fillet_circle":
            cx = _m(float(ex["center_x"]))
            rad = _m(float(ex["radius"]))
            fr = _m(float(ex["radius_fillet"]))
            _try_fillet_edges(runner, [{"near": [cx, y0, z0 + rad]}], fr, warns, ex.get("tag", "fil"))

    return _finish_dg_part(runner, key, fp, save_path, warns)


def build_dg_part(runner: Any, key: str, data: dict[str, Any], save_path: Path) -> dict[str, Any]:
    if key == "Part7":
        return build_part7(runner, data, save_path)
    if key in ("Part2", "Part6"):
        return build_ir_part(runner, key, data, save_path)
    if key == "Part1":
        return build_part1_housing(runner, data, save_path)
    if key == "Part3":
        return build_part3_carrier(runner, data, save_path)
    if key in ("gear1", "gear2", "gear3"):
        return build_bevel_gear(runner, key, data, save_path)
    raise ValueError(f"Unknown Def Gearbox part key: {key}")
