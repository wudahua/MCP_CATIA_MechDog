# -*- coding: utf-8 -*-
"""Full Sport_Glasses_v0161 (v1.4 spec) native CATIA V5 multi-body builder.

Scope: **automated native modeling only** (single ``.CATPart`` containing 3
solid bodies: ``P01_Frame``, ``P02_Right_Lens``, ``P03_Left_Lens`` + volume,
area & COG verification against v1.4 spec targets). Uses exact Cox-de Boor
evaluation of the spec's B-spline control points & knot vectors (B03, B04,
B06, B08, B10) to feed native CATIA GSD splines, explicit sweeps, trims,
symmetric thick surfaces, boolean intersect/add, and mirroring. No audit,
no kinematics/L4 sweep, and no rendered screenshots are produced.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Spec v1.4 authoritative source targets (mm^3, mm^2, mm)
SPEC_TARGETS: dict[str, Any] = {
    "total_vol_mm3": 30817.2578,
    "total_area_mm2": 25271.1577,
    "total_cog_mm": (0.053230, -19.391190, -27.047995),
    "bodies": {
        "P01_Frame": {"vol": 23819.472837, "area": 17647.467925, "cog": (0.068573, -18.524784, -38.322616)},
        "P02_Right_Lens": {"vol": 3499.357099, "area": 3811.852415, "cog": (38.850519, -22.339483, 11.330374)},
        "P03_Left_Lens": {"vol": 3498.428078, "area": 3811.837337, "cog": (-38.858822, -22.341143, 11.328074)},
    },
}

# Exact NURBS definitions from Appendix B (mm)
N01_CTRL = [
    (0.0, -24.0), (2.922359, -24.693790), (10.777636, -26.558693), (15.484384, -43.860702),
    (39.122197, -51.121737), (63.548255, -41.139781), (69.700567, -25.923660), (72.5, -19.0),
]
N01_KNOTS = [0.0, 0.0, 0.0, 0.0, 0.090466127, 0.243172173, 0.494852222, 0.770146962, 1.0, 1.0, 1.0, 1.0]

N02_CTRL = [
    (72.5, -5.0), (64.347190, -3.321711), (48.260816, -0.010265),
    (24.011329, -3.986174), (7.999744, -4.662228), (0.0, -5.0),
]
N02_KNOTS = [0.0, 0.0, 0.0, 0.0, 0.339587814, 0.670043361, 1.0, 1.0, 1.0, 1.0]

# Periodic closed cubic B-spline (7 control pts, 8 break knots in [0, 1])
N03_CTRL = [
    (15.880840, -36.043947), (4.275444, -8.402778), (29.813746, -6.804325),
    (44.471714, -5.524610), (69.939753, -6.966225), (60.996698, -34.772718),
    (38.537689, -45.499365),
]
N03_BREAK_KNOTS = [0.0, 0.107363109, 0.259669255, 0.373728636, 0.514785175, 0.688096275, 0.848955211, 1.0]

N04_CTRL = [
    (69.0, 8.0), (70.332372, 14.640538), (73.640348, 31.127487), (70.936110, 59.709999),
    (65.900822, 90.995036), (60.020329, 120.472985), (43.864780, 131.491844),
    (39.422854, 137.935837), (38.0, 140.0),
]
N04_KNOTS = [0.0, 0.0, 0.0, 0.0, 0.143469221, 0.356201492, 0.599944459, 0.834151248, 0.946874748, 1.0, 1.0, 1.0, 1.0]

N05_CTRL = [
    (14.0, -19.0), (20.000030, -18.620576), (34.738446, -17.688561), (59.453908, -12.465330),
    (82.957059, -11.921360), (109.936313, -12.025872), (112.730464, -32.505251),
    (128.450954, -37.916552), (137.358075, -25.720031), (126.897621, -11.968018),
    (109.061043, -0.172833), (79.542825, -4.558962), (47.445125, -4.340819),
    (24.701424, -4.789082), (14.0, -5.0),
]
N05_KNOTS = [
    0.0, 0.0, 0.0, 0.0, 0.067966864, 0.166953148, 0.279980985, 0.348981625,
    0.428826829, 0.467613851, 0.503755267, 0.564342533, 0.631153771, 0.744056265,
    0.879572698, 1.0, 1.0, 1.0, 1.0,
]


def _eval_bspline_open(ctrl: list[tuple[float, float]], knots: list[float], n_samples: int, degree: int = 3) -> list[tuple[float, float]]:
    """Evaluate clamped open B-spline via De Boor's algorithm."""
    n = len(ctrl) - 1
    out: list[tuple[float, float]] = []
    for s in range(n_samples):
        u = knots[degree] + (knots[n + 1] - knots[degree]) * (s / (n_samples - 1))
        if s == n_samples - 1:
            out.append(ctrl[-1])
            continue
        k = degree
        while k < n and u >= knots[k + 1]:
            k += 1
        d = [[ctrl[j + k - degree][0], ctrl[j + k - degree][1]] for j in range(degree + 1)]
        for r in range(1, degree + 1):
            for j in range(degree, r - 1, -1):
                denom = knots[j + 1 + k - r] - knots[j + k - degree]
                alpha = 0.0 if abs(denom) < 1e-15 else (u - knots[j + k - degree]) / denom
                d[j][0] = (1.0 - alpha) * d[j - 1][0] + alpha * d[j][0]
                d[j][1] = (1.0 - alpha) * d[j - 1][1] + alpha * d[j][1]
        out.append((d[degree][0], d[degree][1]))
    return out


def _eval_bspline_periodic(ctrl: list[tuple[float, float]], break_knots: list[float], n_samples: int, degree: int = 3) -> list[tuple[float, float]]:
    """Evaluate closed periodic cubic B-spline by wrapping control points & knot spans."""
    p = degree
    m = len(ctrl)
    # Periodic extension: wrap first p points & prepend/append p knot intervals
    d_knots = [break_knots[i + 1] - break_knots[i] for i in range(m)]
    knots = (
        [break_knots[0] - sum(d_knots[m - p + j:]) for j in range(p)]
        + list(break_knots)
        + [break_knots[-1] + sum(d_knots[:j + 1]) for j in range(p)]
    )
    ext_ctrl = list(ctrl) + list(ctrl[:p])
    out: list[tuple[float, float]] = []
    for s in range(n_samples):
        u = s / n_samples
        k = p
        while k < m + p - 1 and u >= knots[k + 1]:
            k += 1
        d = [[ext_ctrl[j + k - p][0], ext_ctrl[j + k - p][1]] for j in range(p + 1)]
        for r in range(1, p + 1):
            for j in range(p, r - 1, -1):
                denom = knots[j + 1 + k - r] - knots[j + k - p]
                alpha = 0.0 if abs(denom) < 1e-15 else (u - knots[j + k - p]) / denom
                d[j][0] = (1.0 - alpha) * d[j - 1][0] + alpha * d[j][0]
                d[j][1] = (1.0 - alpha) * d[j - 1][1] + alpha * d[j][1]
        out.append((d[p][0], d[p][1]))
    return out


def _close_all(app: Any) -> None:
    for _ in range(max(int(app.Documents.Count), 0) + 4):
        if int(app.Documents.Count) == 0:
            break
        app.Documents.Item(int(app.Documents.Count)).Close()


def _measure_body(doc: Any, part: Any, body: Any) -> dict[str, Any]:
    spa = doc.GetWorkbench("SPAWorkbench")
    ref = part.CreateReferenceFromObject(body)
    m = spa.GetMeasurable(ref)
    vol_mm3 = float(m.Volume) * 1e9
    area_mm2 = float(m.Area) * 1e6
    vb = "Public Function sg_cog(m)\nDim c(2)\nm.GetCOG c\nsg_cog = c\nEnd Function\n"
    cg = doc.Application.SystemService.Evaluate(vb, 0, "sg_cog", [m])
    return {
        "volume_mm3": round(vol_mm3, 4),
        "area_mm2": round(area_mm2, 4),
        "cog_mm": [round(float(cg[i]), 4) for i in range(3)],
    }


def _gsd_spline_3d(part: Any, hsf: Any, hb: Any, pts_3d: list[tuple[float, float, float]], name: str, closed: bool = False) -> Any:
    spl = hsf.AddNewSpline()
    spl.Name = name
    for x, y, z in pts_3d:
        pt = hsf.AddNewPointCoord(float(x), float(y), float(z))
        hb.AppendHybridShape(pt)
        part.UpdateObject(pt)
        spl.AddPointWithConstraintExplicit(part.CreateReferenceFromObject(pt), None, -1.0, 1, None, 0.0)
    if closed:
        spl.SetClosing(1)
    hb.AppendHybridShape(spl)
    part.UpdateObject(spl)
    return spl


def _gsd_arc_3pt(part: Any, hsf: Any, hb: Any, p1: tuple[float, float, float], pm: tuple[float, float, float], p2: tuple[float, float, float], name: str) -> Any:
    pts = []
    for p in (p1, pm, p2):
        pt = hsf.AddNewPointCoord(float(p[0]), float(p[1]), float(p[2]))
        hb.AppendHybridShape(pt)
        part.UpdateObject(pt)
        pts.append(part.CreateReferenceFromObject(pt))
    arc = hsf.AddNewCircle3Points(pts[0], pts[1], pts[2])
    arc.SetLimitation(0)
    arc.Name = name
    hb.AppendHybridShape(arc)
    part.UpdateObject(arc)
    return arc


def _gsd_line_3d(part: Any, hsf: Any, hb: Any, p1: tuple[float, float, float], p2: tuple[float, float, float], name: str) -> Any:
    pt1 = hsf.AddNewPointCoord(*p1)
    pt2 = hsf.AddNewPointCoord(*p2)
    hb.AppendHybridShape(pt1)
    hb.AppendHybridShape(pt2)
    part.UpdateObject(pt1)
    part.UpdateObject(pt2)
    ln = hsf.AddNewLinePtPt(part.CreateReferenceFromObject(pt1), part.CreateReferenceFromObject(pt2))
    ln.Name = name
    hb.AppendHybridShape(ln)
    part.UpdateObject(ln)
    return ln


def _arc_midpoint_xz(cx: float, cz: float, r: float, p1: tuple[float, float], p2: tuple[float, float]) -> tuple[float, float, float]:
    """Midpoint of short arc in XZ plane at Y=0."""
    a1 = math.atan2(p1[1] - cz, p1[0] - cx)
    a2 = math.atan2(p2[1] - cz, p2[0] - cx)
    # Pick shortest CCW/CW sweep
    da = (a2 - a1) % (2.0 * math.pi)
    if da > math.pi:
        da -= 2.0 * math.pi
    am = a1 + 0.5 * da
    return (cx + r * math.cos(am), 0.0, cz + r * math.sin(am))


def _arc_midpoint_yz(cy: float, cz: float, r: float, p1: tuple[float, float], p2: tuple[float, float]) -> tuple[float, float, float]:
    """Midpoint of short arc in YZ plane at X=0."""
    a1 = math.atan2(p1[0] - cy, p1[1] - cz)
    a2 = math.atan2(p2[0] - cy, p2[1] - cz)
    da = (a2 - a1) % (2.0 * math.pi)
    if da > math.pi:
        da -= 2.0 * math.pi
    am = a1 + 0.5 * da
    return (0.0, cy + r * math.sin(am), cz + r * math.cos(am))


def _pick_split_by_target_cog(
    doc: Any,
    part: Any,
    hsf: Any,
    hb: Any,
    elem: Any,
    cutter: Any,
    target_xyz: tuple[float, float, float],
    name: str,
) -> Any:
    """Split ``elem`` by ``cutter`` and choose the side whose 3D COG is closest to ``target_xyz``."""
    spa = doc.GetWorkbench("SPAWorkbench")
    vb = "Public Function sg_scog(m)\nDim c(2)\nm.GetCOG c\nsg_scog = c\nEnd Function\n"
    best_orient = 1
    best_dist = 1e18
    for orient in (-1, 1):
        sp = hsf.AddNewHybridSplit(
            part.CreateReferenceFromObject(elem),
            part.CreateReferenceFromObject(cutter),
            orient,
        )
        sp.Name = f"{name}_probe_{orient}"
        hb.AppendHybridShape(sp)
        try:
            part.UpdateObject(sp)
            m = spa.GetMeasurable(part.CreateReferenceFromObject(sp))
            area = float(m.Area) * 1e6
            if area > 1.0:
                cg = doc.Application.SystemService.Evaluate(vb, 0, "sg_scog", [m])
                d = math.sqrt(
                    (float(cg[0]) - target_xyz[0]) ** 2
                    + (float(cg[1]) - target_xyz[1]) ** 2
                    + (float(cg[2]) - target_xyz[2]) ** 2
                )
                print(f"  split {name} orient={orient}: A={area:.2f} mm2 COG={[round(float(cg[k]),2) for k in range(3)]} d={d:.2f}", flush=True)
                if d < best_dist:
                    best_dist = d
                    best_orient = orient
        except Exception:
            pass
        sel = doc.Selection
        sel.Clear()
        sel.Add(sp)
        sel.Delete()
    sp = hsf.AddNewHybridSplit(
        part.CreateReferenceFromObject(elem),
        part.CreateReferenceFromObject(cutter),
        best_orient,
    )
    sp.Name = name
    hb.AppendHybridShape(sp)
    part.UpdateObject(sp)
    return sp


def build_sunglasses(*, out_dir: Path | None = None, keep_open: bool = False) -> dict[str, Any]:
    from catia_mcp.server import CATIAMCPServer

    t0 = time.perf_counter()
    owns_tmp = out_dir is None
    work_dir = Path(out_dir).resolve() if out_dir else Path(tempfile.mkdtemp(prefix="catia_sunglasses_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    srv = CATIAMCPServer(profile="full")
    srv.connection.connect()
    app = srv.connection.app
    prev_alerts = getattr(app, "DisplayFileAlerts", True)
    try:
        app.DisplayFileAlerts = False
    except Exception:
        pass
    report: dict[str, Any] = {"work_dir": str(work_dir)}
    try:
        _close_all(app)
        doc = app.Documents.Add("Part")
        doc.Activate()
        part = doc.Part
        sf = part.ShapeFactory
        hsf = part.HybridShapeFactory
        hb = part.HybridBodies.Add()
        hb.Name = "GSD_Construction"
        hb_pts = part.HybridBodies.Add()
        hb_pts.Name = "GSD_Helper_Points"
        part.MainBody.Name = "P01_Frame"

        # ── 1. Mother swept surface (F01): S02 arc along S01 3-piece wire ──
        # S01 in world (X, 0, Z) per spec (Top: X=u, Y=0, Z=-v)
        a01_p1, a01_p2 = (0.0, 17.335008), (48.266, 9.358)
        a01_pm = _arc_midpoint_xz(0.001381, -132.665220, 150.000228, a01_p1, a01_p2)
        a01 = _gsd_arc_3pt(part, hsf, hb_pts, (a01_p1[0], 0.0, a01_p1[1]), a01_pm, (a01_p2[0], 0.0, a01_p2[1]), "path_a01")

        a02_p1, a02_p2 = (48.266, 9.358), (71.974, -22.331)
        a02_pm = _arc_midpoint_xz(37.003829, -23.780772, 35.000210, a02_p1, a02_p2)
        a02 = _gsd_arc_3pt(part, hsf, hb_pts, (a02_p1[0], 0.0, a02_p1[1]), a02_pm, (a02_p2[0], 0.0, a02_p2[1]), "path_a02")

        l01 = _gsd_line_3d(part, hsf, hb_pts, (71.974, 0.0, -22.331), (72.500, 0.0, -34.000), "path_l01")

        guide_join = hsf.AddNewJoin(part.CreateReferenceFromObject(a01), part.CreateReferenceFromObject(a02))
        guide_join.AddElement(part.CreateReferenceFromObject(l01))
        guide_join.Name = "guide_s01"
        hb.AppendHybridShape(guide_join)
        part.UpdateObject(guide_join)

        # S02 profile arc in world (0, Y, Z) per spec (Right: X=0, Y=v, Z=-u)
        a03_p1, a03_p2 = (0.0, 17.335008), (-50.0, 5.335008)
        a03_pm = _arc_midpoint_yz(-13.653178, -35.943418, 55.0, a03_p1, a03_p2)
        prof_s02 = _gsd_arc_3pt(part, hsf, hb_pts, (0.0, a03_p1[0], a03_p1[1]), a03_pm, (0.0, a03_p2[0], a03_p2[1]), "prof_s02")

        surf_mother = hsf.AddNewSweepExplicit(
            part.CreateReferenceFromObject(prof_s02),
            part.CreateReferenceFromObject(guide_join),
        )
        surf_mother.Name = "surf_mother_f01"
        hb.AppendHybridShape(surf_mother)
        part.UpdateObject(surf_mother)
        spa = doc.GetWorkbench("SPAWorkbench")
        mother_area = float(spa.GetMeasurable(part.CreateReferenceFromObject(surf_mother)).Area) * 1e6
        print(f"F01 surf_mother area: {mother_area:.2f} mm2 (spec 5350.96)", flush=True)

        # ── 2. Outer trim contour S03 (XY Z=0) extruded along Z ──
        n01_pts = _eval_bspline_open(N01_CTRL, N01_KNOTS, 24)
        n02_pts = _eval_bspline_open(N02_CTRL, N02_KNOTS, 16)
        s03_l02 = _gsd_line_3d(part, hsf, hb_pts, (0.0, -5.0, 0.0), (0.0, -24.0, 0.0), "s03_l02")
        s03_n01 = _gsd_spline_3d(part, hsf, hb_pts, [(x, y, 0.0) for x, y in n01_pts], "s03_n01")
        s03_l03 = _gsd_line_3d(part, hsf, hb_pts, (72.5, -19.0, 0.0), (72.5, -5.0, 0.0), "s03_l03")
        s03_n02 = _gsd_spline_3d(part, hsf, hb_pts, [(x, y, 0.0) for x, y in n02_pts], "s03_n02")
        wire_s03 = hsf.AddNewJoin(part.CreateReferenceFromObject(s03_l02), part.CreateReferenceFromObject(s03_n01))
        wire_s03.AddElement(part.CreateReferenceFromObject(s03_l03))
        wire_s03.AddElement(part.CreateReferenceFromObject(s03_n02))
        wire_s03.Name = "wire_s03"
        hb.AppendHybridShape(wire_s03)
        part.UpdateObject(wire_s03)

        dir_z = hsf.AddNewDirectionByCoord(0.0, 0.0, 1.0)
        cut_s03 = hsf.AddNewExtrude(part.CreateReferenceFromObject(wire_s03), 40.0, 40.0, dir_z)
        cut_s03.Name = "cut_s03"
        hb.AppendHybridShape(cut_s03)
        part.UpdateObject(cut_s03)

        surf_frame = _pick_split_by_target_cog(doc, part, hsf, hb, surf_mother, cut_s03, (36.0, -22.0, 8.4), "surf_frame_f02")

        # ── 3. Thicken right half-frame (F03: 2.2 + 2.2 = 4.4 mm) ──
        part.InWorkObject = part.MainBody
        sf.AddNewThickSurface(part.CreateReferenceFromObject(surf_frame), 0, 2.2, 2.2)
        part.Update()

        # ── 4. Right lens window curve N03 (periodic B-spline) ──
        n03_pts = _eval_bspline_periodic(N03_CTRL, N03_BREAK_KNOTS, 36)
        wire_n03 = _gsd_spline_3d(part, hsf, hb_pts, [(x, y, 0.0) for x, y in n03_pts], "wire_n03", closed=True)
        cut_n03 = hsf.AddNewExtrude(part.CreateReferenceFromObject(wire_n03), 40.0, 40.0, dir_z)
        cut_n03.Name = "cut_n03"
        hb.AppendHybridShape(cut_n03)
        part.UpdateObject(cut_n03)

        # Cut right lens window out of right half-frame (F04) via Split solid or Pocket on projected sketch
        sk_win = hb_pts.HybridSketches.Add(part.OriginElements.PlaneXY)
        sk_win.Name = "sk_window_n03"
        sk_win.SetAbsoluteAxisData([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0])
        fw = sk_win.OpenEdition()
        for i in range(len(n03_pts)):
            p0 = n03_pts[i]
            p1 = n03_pts[(i + 1) % len(n03_pts)]
            fw.CreateLine(p0[0], p0[1], p1[0], p1[1])
        sk_win.CloseEdition()
        part.UpdateObject(sk_win)
        part.InWorkObject = part.MainBody
        pkt_w = sf.AddNewPocket(sk_win, 40.0)
        pkt_w.SecondLimit.Dimension.Value = 40.0
        part.Update()

        # ── 5. Right lens (F06/F07: split surf_mother by cut_n03, thicken 1.0+1.0 = 2.0 mm) ──
        surf_lens_r = _pick_split_by_target_cog(doc, part, hsf, hb, surf_mother, cut_n03, (38.8, -22.3, 11.3), "surf_lens_r_f06")
        body_lens_r = part.Bodies.Add()
        body_lens_r.Name = "P02_Right_Lens"
        part.InWorkObject = body_lens_r
        sf.AddNewThickSurface(part.CreateReferenceFromObject(surf_lens_r), 0, 1.0, 1.0)
        part.Update()

        # ── 6. Right temple (F08-F11) ──
        # N04 in world (u, 0, -v)
        n04_pts = _eval_bspline_open(N04_CTRL, N04_KNOTS, 24)
        spl_n04 = _gsd_spline_3d(part, hsf, hb_pts, [(u, 0.0, -v) for u, v in n04_pts], "spl_n04")
        dir_y = hsf.AddNewDirectionByCoord(0.0, 1.0, 0.0)
        surf_temple = hsf.AddNewExtrude(part.CreateReferenceFromObject(spl_n04), 50.0, 50.0, dir_y)
        surf_temple.Name = "surf_temple_f08"
        hb.AppendHybridShape(surf_temple)
        part.UpdateObject(surf_temple)
        temple_surf_area = float(spa.GetMeasurable(part.CreateReferenceFromObject(surf_temple)).Area) * 1e6
        print(f"F08 surf_temple area: {temple_surf_area:.2f} mm2 (spec 14170.08)", flush=True)

        body_temple = part.Bodies.Add()
        body_temple.Name = "Temple_Slab"
        part.InWorkObject = body_temple
        sf.AddNewThickSurface(part.CreateReferenceFromObject(surf_temple), 0, 1.7, 1.7)
        part.Update()

        # S06 side profile on YZ plane (X=0, u=-Z, v=Y -> world (0, v, -u)) via Plane3Points
        n05_pts = _eval_bspline_open(N05_CTRL, N05_KNOTS, 40)
        body_tool = part.Bodies.Add()
        body_tool.Name = "Temple_Tool"
        pt_o = hsf.AddNewPointCoord(0.0, 0.0, 0.0)
        pt_u = hsf.AddNewPointCoord(0.0, 0.0, -10.0)
        pt_v = hsf.AddNewPointCoord(0.0, 10.0, 0.0)
        for p in (pt_o, pt_u, pt_v):
            hb_pts.AppendHybridShape(p)
            part.UpdateObject(p)
        pln_yz_spec = hsf.AddNewPlane3Points(
            part.CreateReferenceFromObject(pt_o),
            part.CreateReferenceFromObject(pt_u),
            part.CreateReferenceFromObject(pt_v),
        )
        hb_pts.AppendHybridShape(pln_yz_spec)
        part.UpdateObject(pln_yz_spec)
        sk_t = hb_pts.HybridSketches.Add(part.CreateReferenceFromObject(pln_yz_spec))
        sk_t.Name = "sk_temple_side"
        sk_t.SetAbsoluteAxisData([0.0, 0.0, 0.0, 0.0, 0.0, -1.0, 0.0, 1.0, 0.0])
        part.UpdateObject(sk_t)
        ft = sk_t.OpenEdition()
        ft.CreateLine(14.0, -5.0, 14.0, -19.0)
        for i in range(len(n05_pts) - 1):
            ft.CreateLine(n05_pts[i][0], n05_pts[i][1], n05_pts[i + 1][0], n05_pts[i + 1][1])
        sk_t.CloseEdition()
        part.UpdateObject(sk_t)
        part.InWorkObject = body_tool
        pad_t = sf.AddNewPad(sk_t, 120.0)
        part.Update()
        mt = _measure_body(doc, part, body_tool)
        if mt["cog_mm"][0] < 0.0:
            pad_t.DirectionOrientation = 0 if int(pad_t.DirectionOrientation) != 0 else 1
            part.Update()

        # Intersect Temple_Slab with Temple_Tool (F11)
        part.InWorkObject = body_temple
        sf.AddNewIntersect(body_tool)
        part.Update()

        # Add right temple to right half-frame (F12)
        part.InWorkObject = part.MainBody
        sf.AddNewAdd(body_temple)
        part.Update()

        # ── 7. Mirror frame (merge into P01_Frame) & mirror lens separately (P03_Left_Lens) ──
        part.InWorkObject = part.MainBody
        sf.AddNewMirror(part.CreateReferenceFromObject(part.OriginElements.PlaneYZ))
        part.Update()

        surf_lens_l = hsf.AddNewSymmetry(
            part.CreateReferenceFromObject(surf_lens_r),
            part.CreateReferenceFromObject(part.OriginElements.PlaneYZ),
        )
        surf_lens_l.Name = "surf_lens_l"
        hb.AppendHybridShape(surf_lens_l)
        part.UpdateObject(surf_lens_l)
        body_lens_l = part.Bodies.Add()
        body_lens_l.Name = "P03_Left_Lens"
        part.InWorkObject = body_lens_l
        sf.AddNewThickSurface(part.CreateReferenceFromObject(surf_lens_l), 0, 1.0, 1.0)
        part.Update()

        # Hide construction geosets cleanly
        sel = doc.Selection
        sel.Clear()
        sel.Add(hb)
        sel.Add(hb_pts)
        sel.VisProperties.SetShow(1)
        sel.Clear()

        part_path = work_dir / "Sport_Glasses_v0161.CATPart"
        if part_path.exists():
            part_path.unlink(missing_ok=True)
        doc.SaveAs(str(part_path))

        # Measure 3 solid bodies
        body_metrics: dict[str, Any] = {}
        total_vol = 0.0
        total_area = 0.0
        cg_sum = [0.0, 0.0, 0.0]
        for bname, bobj in [("P01_Frame", part.MainBody), ("P02_Right_Lens", body_lens_r), ("P03_Left_Lens", body_lens_l)]:
            bm = _measure_body(doc, part, bobj)
            tgt = SPEC_TARGETS["bodies"][bname]
            dv_pct = (bm["volume_mm3"] - tgt["vol"]) / tgt["vol"] * 100.0
            da_pct = (bm["area_mm2"] - tgt["area"]) / tgt["area"] * 100.0
            bm.update({"target_vol_mm3": tgt["vol"], "dv_pct": round(dv_pct, 5), "da_pct": round(da_pct, 5)})
            body_metrics[bname] = bm
            total_vol += bm["volume_mm3"]
            total_area += bm["area_mm2"]
            for i in range(3):
                cg_sum[i] += bm["volume_mm3"] * bm["cog_mm"][i]
            print(f"BODY {bname:16s}: V={bm['volume_mm3']:10.2f} (dV={dv_pct:+.4f}%) A={bm['area_mm2']:9.2f} COG={bm['cog_mm']}", flush=True)

        total_cog = [round(cg_sum[i] / total_vol, 4) for i in range(3)]
        tot_dv_pct = (total_vol - SPEC_TARGETS["total_vol_mm3"]) / SPEC_TARGETS["total_vol_mm3"] * 100.0
        tot_da_pct = (total_area - SPEC_TARGETS["total_area_mm2"]) / SPEC_TARGETS["total_area_mm2"] * 100.0
        report.update({
            "path": str(part_path),
            "body_count": 3,
            "bodies": body_metrics,
            "mother_surf_area_mm2": round(mother_area, 2),
            "temple_surf_area_mm2": round(temple_surf_area, 2),
            "total_vol_mm3": round(total_vol, 4),
            "target_vol_mm3": SPEC_TARGETS["total_vol_mm3"],
            "dv_pct": round(tot_dv_pct, 5),
            "total_area_mm2": round(total_area, 4),
            "da_pct": round(tot_da_pct, 5),
            "total_cog_mm": total_cog,
            "target_cog_mm": list(SPEC_TARGETS["total_cog_mm"]),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        })
        print(f"TOTAL: 3 bodies, V={total_vol:.2f} mm3 (dV={tot_dv_pct:+.4f}%), A={total_area:.2f} mm2 (dA={tot_da_pct:+.4f}%), COG={total_cog}, elapsed={report['elapsed_s']}s", flush=True)
        (work_dir / "sunglasses_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report
    finally:
        try:
            app.DisplayFileAlerts = prev_alerts
        except Exception:
            pass
        if not keep_open:
            _close_all(app)
            if owns_tmp:
                shutil.rmtree(work_dir, ignore_errors=True)
        report["catia_open_docs"] = int(app.Documents.Count)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Sport_Glasses_v0161 (v1.4, 3 bodies) natively in CATIA V5.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory (defaults to temp dir)")
    parser.add_argument("--keep-open", action="store_true", help="Leave .CATPart open after saving")
    args = parser.parse_args(argv)
    rep = build_sunglasses(out_dir=args.out_dir, keep_open=args.keep_open)
    print("CATIA_OPEN_DOCS:", rep.get("catia_open_docs"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
